"""Shared harness for the provider-catalog E2E matrix.

The provider list is NEVER hardcoded: :func:`discover_catalog` runs the real plugin discovery
(``providers.list_providers()``) in a clean child interpreter, so a new plugin under
``plugins/model-providers/`` joins every matrix automatically. Each row is driven through the
real ``python -m thor_cli.main`` in a hermetic HOME against
:class:`tests.fakes.providers.catalog_fake.CatalogFake`, redirected the way the product documents
(``model.provider`` + ``model.base_url`` in config.yaml; ``/anthropic`` path for the Anthropic
Messages dialect). Every other provider's key is present as a decoy, and all non-loopback egress
goes through the fake's sentinel proxy, so a credential sent to the wrong host is observable.
Every hermetic home is seeded with the disk catalog caches (models.dev registry, Thor manifest,
ThorHub model list — see ``seed_catalog_caches``) and ThorHub's live refresh is pointed at the
row's own fake, so a turn never fetches a live catalog: the matrix runs fully offline.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import thor_yaml as yaml

from tests.e2e.core._pending_fixes import known_failure
from tests.e2e.core._pm_dependencies import select_test_dependencies
from tests.fakes.providers.catalog_fake import USAGE_IN, USAGE_OUT, CatalogFake, Recorded

REPO_ROOT = Path(__file__).resolve().parents[4]
# Fake model ids the loopback fake lists and answers for (CatalogFake default).
SEED_MODEL_IDS = ("catalog-model-a", "catalog-model-b")
# Hard bound per child. A row that talks to its vendor host instead of the fake ends on its own:
# the sentinel refuses the CONNECT at once and ``auto_recovery_cycles: 0`` (see ``write_home``)
# stops the retry ladder (xai: 7 refused CONNECTs, rc 2 after ~18 s). No earlier wall-clock
# "vendor CONNECT then silence" kill: healthy rows CONNECT their own vendor host during startup
# (deepinfra's catalog fetch) and then do seconds of CPU-bound init before the first inference,
# which a loaded CI runner stretches past any fixed grace (it killed a healthy deepinfra turn).
# 120 s, not 75: a healthy turn is mostly WAITING on its gateway subprocess to become ready
# (~1.5 s of the child's own CPU in 40 s of wall time), and on a loaded runner that wait
# stretches past 75 s — rc.10 (run 46863234956) killed 17 healthy turns at exactly 75.0 s,
# several with the turn's work already done (fake_inference=2, usage exact, final text printed),
# and the slowest healthy turn observed took 81 s. The bound still kills a runaway row: a
# vendor-CONNECT row dies in seconds via the sentinel, far below this bound.
TURN_TIMEOUT = 120.0
SHARDS = 3
FINAL = "CATALOG-TURN-COMPLETE"

# Wire dialect the fake must see for each transport the runtime can resolve. A transport missing
# here FAILS the matrix row (teach CatalogFake the dialect); it never becomes a skip.
DIALECT_OF_API_MODE = {"chat_completions": "chat", "anthropic_messages": "anthropic", "codex_responses": "responses"}
# Header that must carry the key, per dialect (Anthropic Messages = x-api-key; OpenAI wire = Bearer).
# Auth headers an inference request may carry its key in, per dialect. Anthropic-wire
# providers send exactly one credential: x-api-key for Console-style keys, Authorization:
# Bearer for MiniMax & co. (agent/anthropic_adapter.py ``_auth_style``) — so the anthropic
# dialect accepts either header; chat/responses use authorization.
AUTH_HEADERS_OF_DIALECT = {"chat": ("authorization",), "responses": ("authorization",),
                           "anthropic": ("x-api-key", "authorization")}


def carries_own_key(record: Recorded, own_key: str) -> bool:
    """True when the inference request authenticates with the row's own key. The
    no_foreign_key_on_wire cell separately proves no foreign key is anywhere, so accepting
    either anthropic header here cannot mask a leak."""
    headers = AUTH_HEADERS_OF_DIALECT.get(record.dialect, ("authorization",))
    return any(own_key in record.headers.get(h, "") for h in headers)
# Where the documented base-URL override points, per dialect (Anthropic needs a ``/anthropic``
# path: the product only trusts an Anthropic-protocol override that looks like one).
URL_SUFFIX_OF_DIALECT = {"chat": "/v1", "responses": "/v1", "anthropic": "/anthropic"}
# Inference endpoint appended to the configured base URL, per dialect (the Anthropic SDK appends
# ``/v1/messages`` to an unversioned base; the OpenAI SDK appends to a ``/v1`` base).
ENDPOINT_OF_DIALECT = {"chat": "/chat/completions", "responses": "/responses", "anthropic": "/v1/messages"}

# The ONLY reasons a discovered provider may leave the matrix: auth types whose transport cannot
# be pointed at a loopback HTTP fake by config/env alone, and named keyless providers.
UNREDIRECTABLE_AUTH = {
    "aws_sdk": "AWS SigV4 via boto3 default chain; no HTTP fake for bedrock-runtime in this lane",
    "vertex": "Google ADC/OAuth2 token minting is required before any request",
    "external_process": "speaks ACP to a local vendor CLI subprocess, not HTTP",
    "copilot": "the GitHub token exchange URL is hardcoded (api.github.com/copilot_internal/v2/token)",
    "oauth_device_code": "login + refresh covered by test_catalog_oauth.py",
    "oauth_external": "login + refresh covered by test_catalog_oauth.py (where redirectable)",
}
KEYLESS_PROVIDERS = {
    "custom": "user-defined endpoint keyed by config api_key; covered by test_chat_custom_endpoint.py",
}
# Hosts a hermetic run may reach without carrying any vendor credential.
CREDENTIAL_FREE_HOSTS = frozenset({"models.dev:443"})

_SECRET_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET", "_ACCESS_KEY", "_KEY")
_PASSTHROUGH = frozenset({"PATH", "LANG", "LANGUAGE", "USER", "LOGNAME", "SHELL", "TMPDIR", "TZ"})


class CatalogGap(AssertionError):
    """Raised ONLY by a gated final assertion, so ``known_failure(raises=CatalogGap)`` can never
    swallow a harness failure (timeout, boot crash, precondition assert)."""


def gate(ok: bool, message: str) -> None:
    if not ok:
        raise CatalogGap(message)


@dataclass(frozen=True)
class Known:
    """An open bug, gated on its OWN observed signature (a regex on the gated message)."""

    pattern: str
    reason: str
    cells: frozenset[str] = frozenset()


def known_gate(known: Known | None) -> contextlib.AbstractContextManager:
    return known_failure(known.pattern, known.reason, raises=CatalogGap) if known else contextlib.nullcontext()


@dataclass(frozen=True)
class Row:
    name: str
    api_mode: str
    auth_type: str
    key_env: str | None
    base_url: str
    aliases: tuple[str, ...]
    supports_model_listing: bool
    # The declared transport is mandated by the provider's OWN host (e.g. a Responses-native
    # endpoint); at a foreign base URL the product speaks plain chat completions instead.
    host_mandated: bool = False

    @property
    def dialect(self) -> str | None:
        return DIALECT_OF_API_MODE.get(self.api_mode)

    def skip_reason(self) -> str | None:
        if self.auth_type in UNREDIRECTABLE_AUTH:
            return f"{self.name}: {UNREDIRECTABLE_AUTH[self.auth_type]}"
        if self.name in KEYLESS_PROVIDERS:
            return f"{self.name}: {KEYLESS_PROVIDERS[self.name]}"
        return None

    @property
    def base_path(self) -> str:
        """Path of the base URL every file configures for this row on its loopback fake."""
        return f"/{self.name}{URL_SUFFIX_OF_DIALECT[self.dialect or 'chat']}"

    def routes(self) -> dict[str, str]:
        """Exact path -> dialect the fake answers for this row; everything else is a 404."""
        assert self.dialect, f"{self.name}: transport {self.api_mode!r} has no loopback dialect"
        p = self.base_path
        out = {p + ENDPOINT_OF_DIALECT[self.dialect]: self.dialect}
        if self.dialect == "responses" or self.host_mandated:
            out[p + ENDPOINT_OF_DIALECT["chat"]] = "chat"
        # Listing: ``/models`` under the configured base; under the Anthropic override also the
        # Anthropic API's own ``/v1/models`` (the SDK's versioned path).
        out[p + "/models"] = "listing"
        if self.dialect == "anthropic":
            out[p + "/v1/models"] = "listing"
        if self.name == "lmstudio":
            # LM Studio validates and lists through its NATIVE ``/api/v1/models`` at the server root.
            out[f"/{self.name}/api/v1/models"] = "listing"
        return out

    def listing_routes(self) -> set[str]:
        return {p for p, d in self.routes().items() if d == "listing"}

    def vendor_host(self) -> str:
        return f"{urlsplit(self.base_url).hostname}:443" if self.base_url.startswith("https://") else ""


_CATALOG: list[Row] | None = None

_DISCOVER = """
import json, providers
from thor_cli.providers import host_mandated_api_mode
out = []
for p in providers.list_providers():
    key = next((e for e in p.env_vars if not e.endswith("_BASE_URL")), None)
    out.append(dict(name=p.name, api_mode=p.api_mode, auth_type=p.auth_type, key_env=key,
                    base_url=p.base_url, aliases=list(p.aliases),
                    supports_model_listing=bool(p.supports_model_listing),
                    host_mandated=host_mandated_api_mode(p.base_url) is not None))
print("CATALOG=" + json.dumps(out))
"""


def discover_catalog() -> list[Row]:
    """Real plugin discovery in a clean child (no user plugins, no credentials)."""
    global _CATALOG
    if _CATALOG is None:
        with tempfile.TemporaryDirectory(prefix="catalog-discover-") as d:
            env = {k: v for k, v in os.environ.items() if k in _PASSTHROUGH}
            env.update(HOME=d, THOR_HOME=str(Path(d) / ".thor"), PYTHONPATH=str(REPO_ROOT))
            proc = subprocess.run([sys.executable, "-c", _DISCOVER], env=env, capture_output=True,
                                  text=True, timeout=120, cwd=str(REPO_ROOT), check=False)
        line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("CATALOG=")), None)
        assert line, f"provider discovery failed: {proc.stderr[-2000:]}"
        _CATALOG = sorted((Row(**{**r, "aliases": tuple(r["aliases"])}) for r in json.loads(line[8:])),
                          key=lambda r: r.name)
    return _CATALOG


def shard_of(name: str, shards: int = SHARDS) -> int:
    return int(hashlib.sha256(name.encode()).hexdigest()[:8], 16) % shards


def decoy_keys(catalog: list[Row]) -> dict[str, str]:
    """One distinct fake secret per credential env var any provider declares."""
    return {r.key_env: f"sk-cat-{r.key_env.lower()}" for r in catalog if r.key_env}


def hermetic_env(home: Path, extra: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if (k in _PASSTHROUGH or k.startswith("LC_")) and not k.endswith(_SECRET_SUFFIXES)}
    env.update({
        "HOME": str(home), "THOR_HOME": str(home / ".thor"), "PYTHONPATH": str(REPO_ROOT),
        "PYTHONUNBUFFERED": "1", "NO_COLOR": "1", "TERM": "dumb",
        # The child's HOME is tmp_path; this is the state-db guard's documented child escape hatch.
        "THOR_STATE_DB_GUARD_BYPASS": "1",
        # Like every gateway harness: opt out of lazy installs (PM downloads). It also stops the
        # boot step that spawns the default-plugin installer child, one of the two live
        # plugin-catalog fetch sources in a hermetic turn; the other (gateway-start left-core
        # recovery) is stopped by the boot-maintenance stamp — see ``seed_catalog_caches``.
        "THOR_DISABLE_LAZY_INSTALLS": "1",
    })
    env.update(extra)
    return env


def write_home(root: Path, model: dict[str, Any], extra_cfg: dict[str, Any] | None = None) -> Path:
    home = root / "home"
    (home / ".thor").mkdir(parents=True, exist_ok=True)
    cfg = {"model": {"default": "catalog-model-a", "context_length": 128000, **model},
           # auto_recovery_cycles: 0 — the documented post-exhaustion ladder (15/30/60/60/60 s) would
           # otherwise park a transport-failed turn for minutes; one bounded attempt is the contract here.
           "agent": {"api_max_retries": 1, "auto_recovery_cycles": 0}, "updates": {"check": False},
           **(extra_cfg or {})}
    (home / ".thor" / "config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    select_test_dependencies(home / ".thor", REPO_ROOT)
    seed_catalog_caches(home / ".thor", discover_catalog())
    return home


# --- offline catalog seeds ----------------------------------------------------------------------
#
# A hermetic turn must never fetch a live catalog. Five of them are fetched on a cold home and
# each has a disk cache the product serves fresh without touching the network, so the harness seeds
# all five into every hermetic home (fresh mtime, so no stale-while-revalidate refresh spawns):
#
# * models.dev registry (``~/.thor/models_dev_cache.json``) — the provider/model metadata the turn
#   resolves against. Built from DISCOVERY (never a hardcoded provider list): every discovered row
#   contributes its models.dev id with the fake model ids, shaped like the product's own
#   unknown-model fallback (``tool_call`` on, 128000-token context matching the harness config) and
#   with no cost data, so pricing stays "unknown" exactly as an unseeded turn reports it. Rows with
#   no models.dev id already miss the registry today and keep missing. The entry also declares
#   ``modalities.input`` text+image: the vision-capability probe
#   (``agent.image_routing._probe_models_dev``) reads that field, and a seeded entry WITHOUT it
#   resolves to "no vision" — which sends the vision auto-detect chain past the main provider to
#   the DeepInfra live catalog (``agent.auxiliary_client`` falls through openrouter/thor to
#   deepinfra; the openrouter row is the one that gets there, because for every other row the
#   openrouter aggregator resolves first from the pool). The fake answers every request
#   identically, so declaring the capability only keeps auto-detect on the fake; the turn sends no
#   images, so no vision call is ever attempted.
# * Thor's remote model-catalog manifest (``~/.thor/cache/model_catalog.json``) — copied from the
#   checkout's own ``website/static/api/model-catalog.json`` (the same file
#   ``thor_cli.model_catalog.seed_cache_from_checkout`` seeds after ``thor update``).
# * Thor's remote plugin catalog (``~/.thor/cache/plugin-catalog.json``) — copied from the
#   checkout's own ``website/static/api/plugin-catalog.json``. Note the seed alone does NOT stop
#   the boot-time live fetch: post-update maintenance drops this cache on first boot of a new
#   revision (``step_drop_live_plugin_catalog``), and the gateway-start left-core recovery then
#   re-fetches it live. That fetch is stopped by the boot-maintenance stamp in
#   ``stamp_boot_maintenance`` (the child skips maintenance, so the seed survives and serves the
#   recovery); ``THOR_DISABLE_LAZY_INSTALLS=1`` stops the second fetch source, the default-plugin
#   installer child the boot step spawns.
# * ThorHub live model list (``~/.thor/cache/thorhub_models.json``) — the ``fetched_at``/``models``
#   shape ``_read_thorhub_models_cache`` serves for 24 h, holding the fake model ids.
# * OpenRouter model metadata (``~/.thor/cache/openrouter_model_metadata.json``) — the list
#   ``agent.model_metadata.fetch_model_metadata`` serves from disk for 1 h. Seeded with the fake
#   model ids in the fetch's own entry shape (``context_length`` / ``max_completion_tokens`` /
#   ``name`` / ``pricing``); without it the openrouter row fetches ``openrouter.ai/api/v1/models``
#   live during the turn. Only the openrouter row consults this cache, but the seed is written for
#   every home like the others — it is keyed by model id, so other rows never read it.
#
# The copies are byte-equivalent to what the live fetches would return for this checkout, so the
# seeded values are what the product falls back to in-tree anyway when a fetch fails.
# One known hole the seeds do NOT close: the gateway's model-catalog refresh watcher force-refreshes
# the manifest 30 s after warmup (``gateway/run_watchers.py``), bypassing every cache. On a quiet
# runner it fires after these turns end (a turn is ~35-45 s from child start, the watcher ~60 s),
# so it cannot leak egress into a turn that finishes on time; on a loaded runner a turn runs past
# ~60 s and the watcher fires mid-turn — rc.10 showed exactly that (egress to the manifest hosts
# plus openrouter.ai on rows whose turn otherwise completed). That is a slowness failure first,
# not a seeding gap: keeping turns fast (bounded concurrency below) and bounded (TURN_TIMEOUT)
# is what keeps the watcher out of the turn.
#
# Seeding is behaviour-neutral by construction: every seeded value is what the corresponding live
# fetch would have to resolve to for the fake turn to work at all (the fake's own model ids, the
# checkout's own manifest), and a stale-cache refresh is never triggered because the seeds are fresh.
# The live ThorHub fetch itself is redirected, not seeded: ``THORHUB_BASE_URL`` (the documented env
# override) points at the row's own fake, so a blocking ``/v1/models`` refresh hits the loopback
# listing for the thor row and 404s — never the production portal — for every other row. Callers
# pass it in ``env_extra`` because the fake origin is only known per turn (see ``drive_turn``).

# The fake models declare vision (modalities.input text+image): without it the models.dev vision
# probe resolves "no vision" and the auto-detect chain falls through to the DeepInfra live catalog.
# The fake answers every request identically, so this only keeps auto-detect on the fake — the turn
# sends no images.
_SEED_MODEL_ENTRY: dict[str, Any] = {
    "limit": {"context": 128000}, "tool_call": True, "modalities": {"input": ["text", "image"]},
}


def _seeded_models_dev_registry(catalog: list[Row]) -> dict[str, Any]:
    """Minimal models.dev registry: each discovered row's models.dev id -> the fake models."""
    from agent.models_dev import models_dev_id_for

    registry: dict[str, Any] = {}
    for row in catalog:
        mdev_id = models_dev_id_for(row.name)
        if not mdev_id:
            continue
        entry = registry.setdefault(mdev_id, {"id": mdev_id, "models": {}})
        for mid in SEED_MODEL_IDS:
            entry["models"].setdefault(mid, {"id": mid, **_SEED_MODEL_ENTRY})
    return registry


def stamp_boot_maintenance(thor_home: Path) -> None:
    """Pre-stamp the boot-maintenance record for this checkout (``installs/<key>/bootstrap/
    default.json``), so the child's first boot sees its own revision as already bootstrapped and
    skips the maintenance steps. Without this, the ``drop_live_plugin_catalog`` step deletes the
    seeded plugin catalog on first boot and the gateway-start left-core recovery re-fetches it
    live — the one remaining egress in an otherwise fully seeded turn. The stamp is honest for a
    synthetic home: the steps it skips are no-ops here (config migration is below the support floor
    for the harness-written config, there is no state.db to guard, the install is a git checkout
    rather than a blessed root, and default-plugin install is already denied by
    ``THOR_DISABLE_LAZY_INSTALLS``). An empty ``results`` means nothing is owed, so no step is
    retried on later starts. When the checkout's HEAD cannot be resolved the stamp is skipped:
    the child then computes no identity either and skips maintenance on its own.
    """
    from pm.environments import install_key

    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), capture_output=True,
                              text=True, timeout=30, check=False)
        identity = proc.stdout.strip()
        if proc.returncode != 0 or len(identity) != 40 or not all(c in "0123456789abcdef" for c in identity):
            return
    except Exception:
        return
    record = thor_home / "installs" / install_key(REPO_ROOT) / "bootstrap" / "default.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({
        "schemaVersion": 1, "identity": identity,
        "bootstrappedAt": time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime()),
        "results": {}}, indent=2) + "\n", encoding="utf-8")


def seed_catalog_caches(thor_home: Path, catalog: list[Row]) -> None:
    """Seed the five disk catalog caches into a hermetic ``.thor`` home (see above)."""
    stamp_boot_maintenance(thor_home)
    registry = _seeded_models_dev_registry(catalog)
    assert registry, "seeded models.dev registry is empty: discovery found no models.dev ids"
    (thor_home / "models_dev_cache.json").write_text(json.dumps(registry), encoding="utf-8")
    manifest_src = REPO_ROOT / "website" / "static" / "api" / "model-catalog.json"
    manifest = json.loads(manifest_src.read_text(encoding="utf-8-sig"))
    assert isinstance(manifest, dict) and isinstance(manifest.get("providers"), dict), (
        f"checkout model catalog is not a valid manifest: {manifest_src}")
    cache_dir = thor_home / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "model_catalog.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    plugin_src = REPO_ROOT / "website" / "static" / "api" / "plugin-catalog.json"
    plugin = json.loads(plugin_src.read_text(encoding="utf-8-sig"))
    assert isinstance(plugin, dict) and isinstance(plugin.get("entries"), list), (
        f"checkout plugin catalog is not a valid catalog: {plugin_src}")
    (cache_dir / "plugin-catalog.json").write_text(
        json.dumps(plugin), encoding="utf-8")
    (cache_dir / "thorhub_models.json").write_text(
        json.dumps({"fetched_at": time.time(), "models": list(SEED_MODEL_IDS)}, indent=2),
        encoding="utf-8")
    (cache_dir / "openrouter_model_metadata.json").write_text(
        json.dumps({mid: {"context_length": 128000, "max_completion_tokens": 4096,
                          "name": mid, "pricing": {}} for mid in SEED_MODEL_IDS}, indent=2),
        encoding="utf-8")


def _descendant_pids(pid: int) -> list[int]:
    """Live descendant pids of ``pid`` (Linux /proc walk; [] elsewhere).

    Snapshot BEFORE killing ``pid``: once it dies its children are reparented
    and no longer findable through it. Pure observation — never kills anything.
    """
    if sys.platform == "win32":
        return []
    try:
        children: dict[int, list[int]] = {}
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                # ``pid (comm) state ppid ...`` — split after the closing paren,
                # because comm itself may contain spaces.
                ppid = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
            children.setdefault(ppid, []).append(int(entry.name))
    except OSError:
        return []
    out: list[int] = []
    stack = list(children.get(pid, ()))
    while stack:
        p = stack.pop()
        out.append(p)
        stack.extend(children.get(p, ()))
    return out


def _reap_pids(pids: list[int]) -> None:
    """SIGKILL each pid, best-effort: a pid that already exited is not an error.

    ``RuntimeError`` is the test live-system guard refusing a kill (a pid whose
    parent chain no longer reaches the test process); reaping is best-effort,
    so a refusal must never fail the harness — the orphan simply survives,
    exactly as it did before this helper existed.
    """
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError, RuntimeError):
            continue


def run_thor(home: Path, cwd: Path, env_extra: dict[str, str], *args: str,
               timeout: float = TURN_TIMEOUT) -> subprocess.CompletedProcess:
    """Run the real CLI; a child that outlives ``timeout`` is killed (rc -9, reason in stderr)."""
    with tempfile.TemporaryFile("w+", encoding="utf-8") as out, tempfile.TemporaryFile("w+", encoding="utf-8") as err:
        proc = subprocess.Popen([sys.executable, "-m", "thor_cli.main", *args], cwd=cwd,
                                env=hermetic_env(home, env_extra), stdout=out, stderr=err, text=True,
                                stdin=subprocess.DEVNULL)
        try:
            rc, why = proc.wait(timeout=timeout), ""
        except subprocess.TimeoutExpired:
            # Reap the tree BEFORE killing the child: a turn spawns a gateway
            # subprocess, and killing only the CLI child orphans it — the
            # orphan keeps burning CPU (observed ~10-20% each, alive 9+ min)
            # and starves the rows still running, so one timeout breeds the
            # next. Descendants must go first for a second reason: once the
            # child dies they are reparented to init, and the test
            # live-system guard then refuses the kill (their parent chain no
            # longer reaches the test process). Killing the backend first is
            # also the standard tree-kill order; the child follows at once.
            _reap_pids(_descendant_pids(proc.pid))
            proc.kill()
            proc.wait()
            rc, why = -9, f"\nTIMEOUT after {timeout}s"
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(proc.args, rc, out.read(), err.read() + why)


def session_usage(home: Path) -> dict[str, Any] | None:
    db = home / ".thor" / "state.db"
    if not db.exists():
        return None
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        con.row_factory = sqlite3.Row
        row = con.execute("SELECT input_tokens, output_tokens, estimated_cost_usd, cost_status "
                          "FROM sessions ORDER BY started_at DESC LIMIT 1").fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def credential_values(rec: Recorded, secrets: set[str]) -> dict[str, str]:
    """header -> the secret it carries, for every header carrying any known secret."""
    return {h: s for h, v in rec.headers.items() for s in secrets if s in v}


@dataclass
class TurnResult:
    row: Row
    rc: int
    stdout: str
    stderr: str
    requests: list[Recorded]
    egress: list[str]
    own_key: str
    secrets: set[str]
    usage: dict[str, Any] | None
    canary: str
    wall_s: float
    cells: dict[str, bool] = field(default_factory=dict)

    def signature(self) -> str:
        """Observed facts a KNOWN bug's pattern keys on (one line, first in every gated message)."""
        n = sum(1 for r in self.requests if r.method == "POST")
        return f"fake_inference={n} egress={self.egress}"

    def detail(self) -> str:
        reqs = [f"{r.method} {r.path} [{r.dialect}] creds={credential_values(r, self.secrets)}" for r in self.requests]
        return (f"rc={self.rc} wall={self.wall_s}s\n  usage={self.usage}\n"
                f"  requests={reqs}\n  stdout={self.stdout[-600:]!r}\n  stderr={self.stderr[-1200:]!r}")


def drive_turn(row: Row, root: Path, catalog: list[Row]) -> TurnResult:
    """One oneshot turn with one tool round trip for ``row`` against its own fake."""
    project = root / "project"
    project.mkdir(parents=True, exist_ok=True)
    canary = f"CANARY-{row.name}-{os.urandom(4).hex()}"
    (project / "canary.txt").write_text(canary + "\n", encoding="utf-8")
    keys = decoy_keys(catalog)
    # The ThorHub account check fires whenever a ThorHub key is present, sending it to the
    # (overridden) ThorHub base — for a non-thor row that key is foreign and trips
    # no_foreign_key_on_wire. The thor row keeps its own key; every other row omits it, so
    # the ThorHub refresh finds no key and raises before any HTTP (_live_thorhub_model_ids
    # never throws; the seeded cache serves the non-blocking read path instead).
    thor_key_env = next((r.key_env for r in catalog if r.name == "thor"), None)
    if thor_key_env and row.key_env != thor_key_env:
        keys = {k: v for k, v in keys.items() if k != thor_key_env}
    started = time.monotonic()
    with CatalogFake(tool_args={"path": str(project / "canary.txt")}, final_text=FINAL, routes=row.routes()) as fake:
        home = write_home(root, {"provider": row.name, "base_url": fake.origin + row.base_path})
        # ThorHub's live /v1/models refresh goes to this row's own fake (see the seed block above).
        proc = run_thor(home, project, {**keys, **fake.proxy_env(),
                                         "THORHUB_BASE_URL": fake.origin + "/thor/v1"},
                        "-z", "Read canary.txt and report.")
        requests = list(fake.requests)
        egress = fake.egress_hosts()
    return TurnResult(row=row, rc=proc.returncode, stdout=proc.stdout, stderr=proc.stderr, requests=requests,
                      egress=egress, own_key=keys[row.key_env or ""], secrets=set(keys.values()),
                      usage=session_usage(home), canary=canary, wall_s=round(time.monotonic() - started, 1))


def provider_hosts(catalog: list[Row]) -> set[str]:
    """``host:443`` of every provider's canonical HTTPS endpoint (the egress sentinel's CONNECT form)."""
    return {r.vendor_host() for r in catalog} - {""}


def evaluate(t: TurnResult, catalog: list[Row]) -> dict[str, bool]:
    """Every invariant of one row. Relationship checks only — never literals of today's output."""
    inference = [r for r in t.requests if r.method == "POST"]
    # A transport mandated by the provider's own host may fall back to chat at a foreign URL.
    expected = {t.row.dialect} | ({"chat"} if t.row.host_mandated else set())
    main = [r for r in inference if isinstance(r.body, dict) and r.body.get("tools")]
    answered = [r for r in main if r.dialect != "unknown"]
    foreign = t.secrets - {t.own_key}
    foreign_hosts = provider_hosts([r for r in catalog if r.name != t.row.name]) - provider_hosts([t.row])
    return {
        "turn_completed": t.rc == 0 and FINAL in t.stdout,
        # The fake answers ONLY the exact configured base path + dialect endpoint (else 404,
        # dialect "unknown"), so a mangled path under the right prefix is red here.
        "reached_own_endpoint": bool(inference) and all(r.dialect != "unknown" for r in inference),
        "dialect_matches_transport": bool(main) and all(r.dialect in expected for r in main),
        "tool_round_trip": any(t.canary in json.dumps(r.body) for r in main),
        "own_key_in_auth_header": bool(inference) and all(carries_own_key(r, t.own_key) for r in inference),
        "no_foreign_key_on_wire": not any(s in v for r in t.requests for v in r.headers.values() for s in foreign),
        # Egress sentinel: nothing may leave for ANOTHER provider's host (CONNECT target).
        "no_egress_to_foreign_provider_hosts": not [h for h in t.egress if h in foreign_hosts],
        # The session row charges exactly what the fake reported for every main-turn call it
        # answered (auxiliary title calls are not charged to the session row).
        "usage_matches_wire": bool(answered) and bool(t.usage)
        and t.usage["input_tokens"] == USAGE_IN * len(answered) and t.usage["output_tokens"] == USAGE_OUT * len(answered),
        # Unknown pricing (a model no catalog prices) must be explicit, never a silent $0 estimate.
        # (usage_matches_wire owns absence; this cell judges only a row that exists.)
        "cost_not_silent_zero": not t.usage or not (
            (t.usage.get("estimated_cost_usd") in (0, 0.0)) and t.usage.get("cost_status") not in (None, "unknown")),
    }


# --- matrix shards ------------------------------------------------------------------------------

# Open bugs per provider row: the listed cells may be red ONLY while the gated message carries the
# bug's own signature; any other red cell fails the row, and a fixed bug simply passes.
# (Was: xai #121347 — deleted: the fix landed (``test_xai_pool_honors_model_base_url_when_row_is_
# registry_host`` pins it) and the old signature no longer occurs — rc.10's xai row reached the
# fake (fake_inference=1, egress=[]) and a solo re-drive passes every cell, so the entry only
# ever mis-gated a slow row. When a fix has landed, delete its entry; do not keep it as a spare.)
MATRIX_KNOWN: dict[str, Known] = {}


def shard_rows(shard: int) -> list[Row]:
    return [r for r in discover_catalog() if shard_of(r.name) == shard]


def shard_params(shard: int) -> list:
    """Every discovered row of the shard; only explicit auth types / keyless names skip."""
    return [pytest.param(r, id=r.name, marks=[pytest.mark.skip(reason=r.skip_reason())] if r.skip_reason() else [])
            for r in shard_rows(shard)]


def drive_shard(shard: int, tmp_path_factory: pytest.TempPathFactory) -> dict[str, TurnResult]:
    """Every runnable row of the shard driven concurrently (own home, fake and process each)."""
    catalog = discover_catalog()
    runnable = [r for r in shard_rows(shard) if r.skip_reason() is None and r.dialect]
    roots = {r.name: Path(tmp_path_factory.mktemp(f"cat-{r.name}")) for r in runnable}
    # 4, not 8: each row is a process tree (CLI child + gateway subprocess) that mostly waits
    # on gateway readiness, so the trees contend for the runner rather than the CPU — 8 rows/file
    # x 3 files (the e2e job's THOR_TEST_WORKERS) starved healthy turns past the old 75 s bound
    # in rc.10. This bounds the trees the way tests.yml already bounds file workers; at 4 the
    # slowest file still fits the 900 s file timeout (~5 waves x ~60 s for a 19-row shard).
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="catalog") as pool:
        futs = {r.name: pool.submit(drive_turn, r, roots[r.name], catalog) for r in runnable}
        return {name: f.result() for name, f in futs.items()}


def check_row(row: Row, turns: dict[str, TurnResult]) -> None:
    assert row.dialect, (f"{row.name}: transport {row.api_mode!r} has no loopback dialect in CatalogFake — "
                         f"add it to DIALECT_OF_API_MODE (a provider may not leave the matrix as a skip)")
    t = turns[row.name]
    cells = evaluate(t, discover_catalog())
    failed = sorted(c for c, ok in cells.items() if not ok)
    known = MATRIX_KNOWN.get(row.name)
    unlisted = [c for c in failed if not known or c not in known.cells]
    assert not unlisted, f"{row.name} ({row.api_mode}/{row.auth_type}): cells red: {unlisted}\n{t.signature()}\n{t.detail()}"
    with known_gate(known):
        gate(not failed, f"{t.signature()}\n{row.name}: cells red: {failed}\n{t.detail()}")
