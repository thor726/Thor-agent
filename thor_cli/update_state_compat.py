"""Read-only saved-state compatibility preflight for ``thor update``.

Compares every profile's ``state.db`` feature markers and writer stamp against a target build's
statically parsed ``STATE_FEATURES`` and ``SCHEMA_VERSION``, failing closed whenever the target
or a store cannot be verified. Never executes target code and never creates or mutates a store.
A profile entry linked to a folder that does not exist is skipped and named, never a blocker:
its state went unchecked, but a dead link must not strand the whole update.
"""

from __future__ import annotations

import ast
import os
import sqlite3
import stat
import subprocess
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from persistence.core.state_compat import (
    FEATURE_MARKER_PREFIX,
    REFUSAL_REASON,
    STATE_FEATURES,
    WRITER_KEY,
    CompatStatus,
    CompatVerdict,
    StateRelease,
    assess_state_compatibility,
    declared_features,
    parse_writer_record,
    release_for,
)

STATE_COMPAT_BLOCKED_EXIT = 4
STATE_COMPAT_UNVERIFIED_STOP = "state_compat_unverified"
DEFAULT_TIMEOUT_S = 5.0

_STATE_COMPAT_RELPATH = "persistence/core/state_compat.py"
_SCHEMA_RELPATH = "persistence/sqlite/state/common.py"
_REGULAR_GIT_MODES = frozenset({"100644", "100755"})
_SET_MUTATORS = frozenset({
    "add", "clear", "difference_update", "discard", "intersection_update",
    "pop", "remove", "symmetric_difference_update", "update",
})
_PRE_COMPAT_RELEASE = StateRelease("pre-state-compat", 0, frozenset())
_STATUS_RANK = {
    CompatStatus.COMPATIBLE: 0,
    CompatStatus.UNVERIFIED: 1,
    CompatStatus.INCOMPATIBLE_UPGRADE: 2,
    CompatStatus.INCOMPATIBLE_DOWNGRADE: 3,
}


@dataclass(frozen=True, slots=True)
class TargetReleaseRead:
    state: Literal["ok", "pre_state_compat", "error"]
    release: StateRelease | None = None
    error: str | None = None

    @property
    def version_label(self) -> str:
        if self.state == "ok" and self.release is not None:
            return self.release.version
        return "pre-state-compat" if self.state == "pre_state_compat" else "unverified"

    def to_dict(self) -> dict[str, Any]:
        if self.state == "ok" and self.release is not None:
            return {
                "state": "ok",
                "version": self.release.version,
                "schema_version": self.release.schema_version,
                "features": sorted(self.release.features),
                "error": None,
            }
        return {
            "state": self.state,
            "version": self.version_label,
            "schema_version": None,
            "features": [],
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class ProfileCompatReport:
    profile: str
    home: str
    db_path: str | None
    status: CompatStatus
    compatible: bool
    source_version: str
    target_version: str
    blocking_features: tuple[str, ...]
    declared_features: tuple[str, ...]
    schema_version: int | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "home": self.home,
            "db_path": self.db_path,
            "status": self.status.value,
            "compatible": self.compatible,
            "source_version": self.source_version,
            "target_version": self.target_version,
            "blocking_features": list(self.blocking_features),
            "declared_features": list(self.declared_features),
            "schema_version": self.schema_version,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class SkippedProfile:
    """A profile entry linked to a folder that does not exist: skipped, named, never blocking."""

    profile: str
    path: str
    target: str

    def to_dict(self) -> dict[str, Any]:
        return {"profile": self.profile, "path": self.path, "target": self.target}


@dataclass(frozen=True, slots=True)
class StateCompatReport:
    compatible: bool
    status: CompatStatus
    stop_class: str | None
    target: dict[str, Any]
    profiles: tuple[ProfileCompatReport, ...]
    skipped_profiles: tuple[SkippedProfile, ...]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": 1,
            "compatible": self.compatible,
            "status": self.status.value,
            "stop_class": self.stop_class,
            "target": dict(self.target),
            "profiles": [profile.to_dict() for profile in self.profiles],
            "skipped_profiles": [skipped.to_dict() for skipped in self.skipped_profiles],
            "reason": self.reason,
        }


def _iter_module_scope_nodes(stmts: list[ast.stmt]):
    stack: list[ast.AST] = list(stmts)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(node))


def _ambiguous_write_error(tree: ast.Module, name: str, label: str,
                           allowed_stores: set[int]) -> str | None:
    if any(isinstance(node, ast.Global) and name in node.names for node in ast.walk(tree)):
        return f"ambiguous global mutation of {name} in {label}"
    for node in _iter_module_scope_nodes(tree.body):
        if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, (ast.Store, ast.Del)):
            if id(node) not in allowed_stores:
                return f"ambiguous or non-literal write to {name} in {label}"
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == name
            and node.func.attr in _SET_MUTATORS
        ):
            return f"in-place mutation of {name} in {label}"
        elif isinstance(node, ast.ExceptHandler) and node.name == name:
            return f"ambiguous write to {name} in {label}"
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and any(
            (alias.asname or alias.name.split(".", 1)[0]) == name for alias in node.names
        ):
            return f"ambiguous import binding of {name} in {label}"
    return None


def _find_module_assignment(source: bytes, name: str,
                            label: str) -> tuple[ast.expr | None, str | None]:
    try:
        tree = ast.parse(source, filename=label)
    except (SyntaxError, ValueError, RecursionError) as exc:
        return None, f"could not parse {label}: {exc}"
    value: ast.expr | None = None
    allowed_stores: set[int] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            hits = [t for t in stmt.targets if isinstance(t, ast.Name) and t.id == name]
            if hits:
                allowed_stores.update(id(t) for t in hits)
                value = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) \
                and stmt.target.id == name:
            allowed_stores.add(id(stmt.target))
            if stmt.value is not None:
                value = stmt.value
    if err := _ambiguous_write_error(tree, name, label, allowed_stores):
        return None, err
    if value is None:
        return None, f"missing top-level {name} assignment in {label}"
    return value, None


def _extract_feature_set(node: ast.expr) -> tuple[frozenset[str] | None, str | None]:
    if isinstance(node, ast.Set):
        elts = node.elts
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("frozenset", "set")
        and not node.keywords
    ):
        if not node.args:
            return frozenset(), None
        if len(node.args) == 1 and isinstance(node.args[0], (ast.Set, ast.List, ast.Tuple)):
            elts = node.args[0].elts
        else:
            return None, f"STATE_FEATURES in {_STATE_COMPAT_RELPATH} must be a set or frozenset literal of strings"
    else:
        return None, f"STATE_FEATURES in {_STATE_COMPAT_RELPATH} must be a set or frozenset literal of strings"
    features: list[str] = []
    for elt in elts:
        if not (isinstance(elt, ast.Constant) and isinstance(elt.value, str)):
            return None, f"STATE_FEATURES in {_STATE_COMPAT_RELPATH} must contain only string literals"
        features.append(elt.value)
    return frozenset(features), None


def parse_target_release(
    compat_source: bytes | None,
    schema_source: bytes | None,
) -> tuple[StateRelease | None, str | None]:
    """Statically extract ``STATE_FEATURES`` and ``SCHEMA_VERSION`` from target source bytes."""
    if compat_source is None:
        return None, f"missing {_STATE_COMPAT_RELPATH}"
    if schema_source is None:
        return None, f"missing {_SCHEMA_RELPATH}"
    feat_node, err = _find_module_assignment(compat_source, "STATE_FEATURES", _STATE_COMPAT_RELPATH)
    if err is not None or feat_node is None:
        return None, err or f"missing STATE_FEATURES in {_STATE_COMPAT_RELPATH}"
    features, err = _extract_feature_set(feat_node)
    if err is not None or features is None:
        return None, err
    schema_node, err = _find_module_assignment(schema_source, "SCHEMA_VERSION", _SCHEMA_RELPATH)
    if err is not None or schema_node is None:
        return None, err or f"missing SCHEMA_VERSION in {_SCHEMA_RELPATH}"
    if not (isinstance(schema_node, ast.Constant) and type(schema_node.value) is int):
        return None, f"SCHEMA_VERSION in {_SCHEMA_RELPATH} must be a plain integer literal"
    return release_for(schema_node.value, features), None


def _parse_ls_tree_z(raw: bytes) -> tuple[dict[str, tuple[str, str]] | None, str | None]:
    entries: dict[str, tuple[str, str]] = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        meta, sep, path_bytes = record.partition(b"\t")
        parts = meta.split(b" ")
        if not sep or len(parts) != 3:
            return None, "malformed git ls-tree output"
        try:
            mode = parts[0].decode("ascii")
            obj_type = parts[1].decode("ascii")
            relpath = path_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            return None, f"unreadable git ls-tree entry: {exc}"
        entries[relpath] = (mode, obj_type)
    return entries, None


def _validate_git_blob_entry(
    entries: dict[str, tuple[str, str]],
    relpath: str,
    target_label: str,
) -> str | None:
    entry = entries.get(relpath)
    if entry is None:
        return f"missing {relpath} at {target_label}"
    mode, obj_type = entry
    if obj_type != "blob" or mode not in _REGULAR_GIT_MODES:
        return f"{relpath} at {target_label} is not a regular file (mode {mode}, type {obj_type})"
    return None


def read_target_release_from_git(git_cmd, root: Path, target_ref: str) -> TargetReleaseRead:
    """Inspect ``target_ref`` in ``root`` without checking it out or executing its code."""
    if not target_ref or target_ref.startswith("-") or any(ch in target_ref for ch in ("\n", "\r", "\0")):
        return TargetReleaseRead("error", error=f"invalid git target ref: {target_ref!r}")
    from thor_cli.update_cmd_commit import read_target_files
    from thor_cli.update_custody import run_git

    label = target_ref[:12]
    try:
        cp = run_git(
            git_cmd,
            ["ls-tree", "-z", "--full-tree", target_ref, "--", _STATE_COMPAT_RELPATH, _SCHEMA_RELPATH],
            cwd=str(root),
            capture_output=True,
            timeout=60,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        return TargetReleaseRead("error", error=f"git ls-tree failed for {label}: {exc}")
    if cp.returncode != 0:
        stderr = (cp.stderr or b"").decode("utf-8", errors="replace").strip() \
            if isinstance(cp.stderr, bytes) else str(cp.stderr or "").strip()
        detail = stderr.splitlines()[0] if stderr else f"exit {cp.returncode}"
        return TargetReleaseRead("error", error=f"git ls-tree failed for {label}: {detail}")
    raw_out = cp.stdout if isinstance(cp.stdout, bytes) else (cp.stdout or "").encode("utf-8")
    entries, err = _parse_ls_tree_z(raw_out)
    if err is not None or entries is None:
        return TargetReleaseRead("error", error=err)
    if _STATE_COMPAT_RELPATH not in entries:
        return TargetReleaseRead("pre_state_compat")
    for relpath in (_STATE_COMPAT_RELPATH, _SCHEMA_RELPATH):
        if invalid := _validate_git_blob_entry(entries, relpath, label):
            return TargetReleaseRead("error", error=invalid)
    try:
        files = read_target_files(git_cmd, Path(root), target_ref,
                                  (_STATE_COMPAT_RELPATH, _SCHEMA_RELPATH))
    except (subprocess.SubprocessError, OSError) as exc:
        return TargetReleaseRead("error", error=f"could not read target files at {label}: {exc}")
    compat_bytes = files.get(_STATE_COMPAT_RELPATH)
    schema_bytes = files.get(_SCHEMA_RELPATH)
    for relpath, content in ((_STATE_COMPAT_RELPATH, compat_bytes), (_SCHEMA_RELPATH, schema_bytes)):
        if content is None:
            return TargetReleaseRead(
                "error", error=f"could not read {relpath} at {label} (missing blob or git failure)")
    release, err = parse_target_release(compat_bytes, schema_bytes)
    if err is not None or release is None:
        return TargetReleaseRead("error", error=err)
    return TargetReleaseRead("ok", release=release)


def _read_tree_regular_file(
    root: Path,
    relpath: str,
) -> tuple[Literal["ok", "absent", "error"], bytes | None, str | None]:
    current = root
    st = None
    for part in Path(relpath).parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return "absent", None, None
        except OSError as exc:
            return "error", None, f"could not inspect {relpath}: {exc}"
        if stat.S_ISLNK(st.st_mode):
            return "error", None, f"refusing symlink in target tree: {current.relative_to(root).as_posix()}"
    if st is None or not stat.S_ISREG(st.st_mode):
        return "error", None, f"{relpath} in target tree is not a regular file"
    try:
        return "ok", current.read_bytes(), None
    except OSError as exc:
        return "error", None, f"could not read {relpath}: {exc}"


def read_target_release_from_tree(target_root: Path) -> TargetReleaseRead:
    """Inspect an extracted target directory tree, rejecting symlinks and non-regular files."""
    root = Path(target_root)
    try:
        is_dir = root.is_dir()
    except OSError as exc:
        return TargetReleaseRead("error", error=f"could not inspect target tree {root}: {exc}")
    if not is_dir:
        return TargetReleaseRead("error", error=f"target tree is not a directory: {root}")
    status, compat_bytes, err = _read_tree_regular_file(root, _STATE_COMPAT_RELPATH)
    if status == "error":
        return TargetReleaseRead("error", error=err)
    if status == "absent":
        return TargetReleaseRead("pre_state_compat")
    schema_status, schema_bytes, err = _read_tree_regular_file(root, _SCHEMA_RELPATH)
    if schema_status == "error":
        return TargetReleaseRead("error", error=err)
    if schema_status == "absent":
        return TargetReleaseRead(
            "error", error=f"missing {_SCHEMA_RELPATH} alongside {_STATE_COMPAT_RELPATH}")
    release, err = parse_target_release(compat_bytes, schema_bytes)
    if err is not None or release is None:
        return TargetReleaseRead("error", error=err)
    return TargetReleaseRead("ok", release=release)


def _scan_profile_homes(home: Path | None) -> tuple[list[tuple[str, Path]], list[SkippedProfile]]:
    """Every profile home on this install, strict: an unreadable profiles root raises (the caller
    fails closed) instead of reading as an empty inventory, while an entry linked to a folder
    that does not exist is skipped and returned by name. The invoking profile comes first."""
    from thor_cli.profiles import _PROFILE_ID_RE, _get_default_thor_home, _get_profiles_root
    from thor_cli.update_downgrade_guard import _named_profile
    from thor_constants import get_thor_home

    invoking = Path(home) if home is not None else Path(get_thor_home())
    candidates: list[tuple[str, Path]] = [(_named_profile(invoking) or "default", invoking)]
    skipped: list[SkippedProfile] = []
    default_home = _get_default_thor_home()
    if default_home.is_dir():
        candidates.append(("default", default_home))
    root = _get_profiles_root()
    if root.is_dir():
        for entry in sorted(root.iterdir()):
            if entry.name == "default" or not _PROFILE_ID_RE.match(entry.name):
                continue
            if entry.is_dir():
                candidates.append((entry.name, entry))
            elif entry.is_symlink():
                # is_dir() follows the link: a link whose folder is gone lands here. Name it and
                # skip it; anything else unreadable is left to fail the scan below.
                try:
                    target = os.readlink(entry)
                except OSError:
                    continue  # removed meanwhile: nothing left to name
                skipped.append(SkippedProfile(entry.name, str(entry), target))
            elif entry.exists():
                raise OSError(f"profile entry {entry} is not a directory")
    seen: set[Path] = set()
    profiles: list[tuple[str, Path]] = []
    for name, candidate in candidates:
        try:
            key = candidate.resolve()
        except OSError:
            key = candidate
        if key in seen:
            continue
        seen.add(key)
        profiles.append((name, candidate))
    return profiles, skipped


def warn_skipped_profiles(skipped: tuple[SkippedProfile, ...] | list[SkippedProfile],
                          file: Any = None) -> None:
    """Name each skipped dead profile link: its state went unchecked by the scan."""
    for entry in skipped:
        print(f"  ⚠ Skipped profile {entry.profile}: {entry.path} links to a folder that does "
              f"not exist ({entry.target}). Reconnect its drive, or remove the link.", file=file)


def warn_dangling_profiles(file: Any = None) -> None:
    """Name each profile entry linked to a missing folder, without running the full scan."""
    try:
        _profiles, skipped = _scan_profile_homes(None)
    except (OSError, RuntimeError):
        return  # a warning must never stop the update; the scan itself fails closed
    warn_skipped_profiles(skipped, file=file)


def _profile_report(
    *,
    label: str,
    home: Path,
    db: Path | None,
    status: CompatStatus,
    source_version: str,
    target_version: str,
    reason: str,
    blocking_features: tuple[str, ...] = (),
    declared: tuple[str, ...] = (),
    schema_version: int | None = None,
) -> ProfileCompatReport:
    return ProfileCompatReport(
        profile=label,
        home=str(home),
        db_path=str(db) if db is not None else None,
        status=status,
        compatible=status is CompatStatus.COMPATIBLE,
        source_version=source_version,
        target_version=target_version,
        blocking_features=blocking_features,
        declared_features=declared,
        schema_version=schema_version,
        reason=reason,
    )


def _from_verdict(
    *,
    label: str,
    home: Path,
    db: Path,
    verdict: CompatVerdict,
    declared: frozenset[str],
    schema_version: int | None,
) -> ProfileCompatReport:
    return _profile_report(
        label=label,
        home=home,
        db=db,
        status=verdict.status,
        source_version=verdict.source_version,
        target_version=verdict.target_version,
        blocking_features=verdict.blocking_features,
        declared=tuple(sorted(declared)),
        schema_version=schema_version,
        reason=verdict.reason,
    )


def _read_store_facts(db: Path, *, timeout_s: float) -> tuple[frozenset[str], int | None, Any]:
    """(declared marker features, stored schema version, raw writer stamp) read-only.

    Raises ``sqlite3.Error``/``OSError`` on a store that cannot be read as a Thor state store:
    a missing ``schema_version``/``state_meta`` table is corruption or a foreign file, never an
    empty store."""
    from persistence.sqlite.state.holders import read_only_db_uri

    with closing(sqlite3.connect(read_only_db_uri(db), uri=True, timeout=timeout_s)) as conn:
        conn.execute("PRAGMA query_only = ON")
        row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
        schema_version = row[0] if row is not None and type(row[0]) is int else None
        keys = [r[0] for r in conn.execute(
            "SELECT key FROM state_meta WHERE key LIKE ? ESCAPE '\\'",
            (FEATURE_MARKER_PREFIX.replace("_", "\\_") + "%",))]
        writer = conn.execute(
            "SELECT value FROM state_meta WHERE key = ? LIMIT 1", (WRITER_KEY,)).fetchone()
    return declared_features(keys), schema_version, writer[0] if writer is not None else None


def _evaluate_store_facts(
    *,
    label: str,
    home: Path,
    db: Path,
    declared: frozenset[str],
    schema_version: int | None,
    writer_raw: Any,
    target_read: TargetReleaseRead,
) -> ProfileCompatReport:
    declared_tuple = tuple(sorted(declared))
    target_version = target_read.version_label
    source = parse_writer_record(writer_raw, schema_version=schema_version)
    if source is None:
        return _profile_report(
            label=label, home=home, db=db, status=CompatStatus.UNVERIFIED,
            source_version="unreadable", target_version=target_version,
            declared=declared_tuple, schema_version=schema_version,
            reason=f"saved state could not be read: {WRITER_KEY}",
        )
    if target_read.state == "error":
        return _profile_report(
            label=label, home=home, db=db, status=CompatStatus.UNVERIFIED,
            source_version=source.version, target_version=target_version,
            declared=declared_tuple, schema_version=schema_version,
            reason=f"could not verify target compatibility: {target_read.error}",
        )
    if target_read.state == "pre_state_compat":
        if not declared:
            return _profile_report(
                label=label, home=home, db=db, status=CompatStatus.COMPATIBLE,
                source_version=source.version, target_version="pre-state-compat",
                declared=(), schema_version=schema_version,
                reason="no declared saved-state features require a state-compat build",
            )
        verdict = assess_state_compatibility(declared, source=source, target=_PRE_COMPAT_RELEASE)
        return _from_verdict(
            label=label, home=home, db=db, verdict=verdict,
            declared=declared, schema_version=schema_version,
        )
    assert target_read.release is not None
    verdict = assess_state_compatibility(declared, source=source, target=target_read.release)
    return _from_verdict(
        label=label, home=home, db=db, verdict=verdict,
        declared=declared, schema_version=schema_version,
    )


def _check_profile(
    label: str,
    home: Path,
    target_read: TargetReleaseRead,
    *,
    timeout_s: float,
) -> ProfileCompatReport:
    target_version = target_read.version_label
    db = home / "state.db"
    try:
        st = os.lstat(db)
    except FileNotFoundError:
        return _profile_report(
            label=label, home=home, db=db, status=CompatStatus.COMPATIBLE,
            source_version="absent", target_version=target_version,
            reason="no saved state database yet",
        )
    except OSError as exc:
        return _profile_report(
            label=label, home=home, db=db, status=CompatStatus.UNVERIFIED,
            source_version="unknown", target_version=target_version,
            reason=f"could not inspect state database: {exc}",
        )
    if stat.S_ISLNK(st.st_mode):
        return _profile_report(
            label=label, home=home, db=db, status=CompatStatus.UNVERIFIED,
            source_version="unknown", target_version=target_version,
            reason=f"refusing symlink state database: {db}",
        )
    if not stat.S_ISREG(st.st_mode):
        return _profile_report(
            label=label, home=home, db=db, status=CompatStatus.UNVERIFIED,
            source_version="unknown", target_version=target_version,
            reason=f"state database path is not a regular file: {db}",
        )
    try:
        declared, schema_version, writer_raw = _read_store_facts(db, timeout_s=timeout_s)
    except (sqlite3.Error, OSError) as exc:
        return _profile_report(
            label=label, home=home, db=db, status=CompatStatus.UNVERIFIED,
            source_version="unknown", target_version=target_version,
            reason=f"could not read saved state: {exc}",
        )
    return _evaluate_store_facts(
        label=label, home=home, db=db, declared=declared, schema_version=schema_version,
        writer_raw=writer_raw, target_read=target_read)


def _evaluate_profiles(
    target_read: TargetReleaseRead,
    *,
    home: Path | None,
    timeout_s: float,
) -> StateCompatReport:
    try:
        homes, skipped = _scan_profile_homes(home)
    except (OSError, RuntimeError) as exc:
        return StateCompatReport(
            compatible=False,
            status=CompatStatus.UNVERIFIED,
            stop_class=STATE_COMPAT_UNVERIFIED_STOP,
            target=target_read.to_dict(),
            profiles=(),
            skipped_profiles=(),
            reason=f"could not enumerate profiles: {exc}",
        )
    profiles = tuple(
        _check_profile(label, profile_home, target_read, timeout_s=timeout_s)
        for label, profile_home in homes
    )
    status = max((p.status for p in profiles), key=lambda s: _STATUS_RANK[s],
                 default=CompatStatus.COMPATIBLE)
    if target_read.state == "error" and status is CompatStatus.COMPATIBLE:
        status = CompatStatus.UNVERIFIED
    compatible = status is CompatStatus.COMPATIBLE
    if compatible:
        stop_class: str | None = None
        reason = f"all {len(profiles)} profile(s) compatible with {target_read.version_label}"
    else:
        stop_class = (
            REFUSAL_REASON
            if status in (CompatStatus.INCOMPATIBLE_DOWNGRADE, CompatStatus.INCOMPATIBLE_UPGRADE)
            else STATE_COMPAT_UNVERIFIED_STOP
        )
        blocked = [p.profile for p in profiles if not p.compatible]
        if blocked:
            reason = f"{len(blocked)} profile(s) blocked ({status.value}): {', '.join(blocked)}"
        else:
            reason = f"could not verify target saved-state compatibility: {target_read.error}"
    return StateCompatReport(
        compatible=compatible,
        status=status,
        stop_class=stop_class,
        target=target_read.to_dict(),
        profiles=profiles,
        skipped_profiles=tuple(skipped),
        reason=reason,
    )


def check_state_compat_for_running_build(
    *,
    home: Path | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> StateCompatReport:
    """Check every profile's saved state against the currently running build."""
    from persistence.sqlite.state.common import SCHEMA_VERSION

    if type(SCHEMA_VERSION) is not int:
        target = TargetReleaseRead(
            "error", error="running build reports no integer store schema version")
    else:
        target = TargetReleaseRead("ok", release=release_for(SCHEMA_VERSION, STATE_FEATURES))
    return _evaluate_profiles(target, home=home, timeout_s=timeout_s)


def check_state_compat_for_git_ref(
    git_cmd,
    root: Path,
    target_ref: str,
    *,
    home: Path | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> StateCompatReport:
    """Check every profile's saved state against ``target_ref`` in the git repository at ``root``."""
    return _evaluate_profiles(
        read_target_release_from_git(git_cmd, root, target_ref), home=home, timeout_s=timeout_s)


def check_state_compat_for_tree(
    target_root: Path,
    *,
    home: Path | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> StateCompatReport:
    """Check every profile's saved state against an extracted target directory tree."""
    return _evaluate_profiles(
        read_target_release_from_tree(target_root), home=home, timeout_s=timeout_s)


def state_compat_refusal(report: StateCompatReport, *,
                         target_label: str) -> tuple[str, str] | None:
    """Return ``(stop_class, message)`` when ``report`` blocks the update, or ``None``."""
    if report.compatible or report.stop_class is None:
        return None
    from thor_cli.update_downgrade_guard import _DOCS

    lines = [f"✗ Refusing to move this install to {target_label}: {report.reason}."]
    for profile in report.profiles:
        if profile.compatible:
            continue
        features = f" (blocking features: {', '.join(profile.blocking_features)})" \
            if profile.blocking_features else ""
        location = profile.db_path or profile.home
        lines.append(f"  profile {profile.profile} ({location}): {profile.status.value} — "
                     f"{profile.reason}{features}")
    target_error = report.target.get("error")
    if report.target.get("state") == "error" and target_error \
            and all(p.compatible for p in report.profiles):
        lines.append(f"  target: {target_error}")
    lines.append(f"  Guide: {_DOCS}")
    lines.append("  No change was made; the install is untouched.")
    return report.stop_class, "\n".join(lines)


def state_compat_refusal_for_git_ref(
    git_cmd,
    root: Path,
    target_ref: str,
    *,
    home: Path | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> tuple[str, str] | None:
    """Return ``(stop_class, message)`` when ``target_ref`` blocks the update, or ``None``.

    Dead profile links are named either way: skipped from the scan, they never block, but the
    user should know their state went unchecked."""
    report = check_state_compat_for_git_ref(git_cmd, root, target_ref, home=home,
                                            timeout_s=timeout_s)
    warn_skipped_profiles(report.skipped_profiles)
    return state_compat_refusal(report, target_label=target_ref[:12])


def run_check_state_compat(args: Any = None) -> None:
    """Print the running-build saved-state compatibility report as JSON; exit 4 when blocked."""
    import json
    import sys

    if args is not None and (getattr(args, "set_channel", None) is not None
                             or getattr(args, "install_id", False)):
        print("✗ --check-state-compat cannot be combined with --set-channel or --install-id.",
              file=sys.stderr)
        sys.exit(2)
    report = check_state_compat_for_running_build()
    print(json.dumps(report.to_dict(), indent=2))
    warn_skipped_profiles(report.skipped_profiles, file=sys.stderr)  # stdout stays valid JSON
    if not report.compatible:
        sys.exit(STATE_COMPAT_BLOCKED_EXIT)
