"""Revoked skills are refused at install, update and load, on every surface, and for people who already
installed one. The list is written as data (the saved online copy), so nothing here depends on which
real repositories are listed."""

import copy
import json
import os
import sys
import threading
import time
from argparse import Namespace
from io import StringIO
from pathlib import PureWindowsPath
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from rich.console import Console

import thor_cli.skills_hub as cli_hub
import tools.skills_hub as hub
from agent import prompt_builder as pb
from thor_cli import plugin_catalog
from thor_constants import get_thor_home
from tools.skills_guard import ScanResult, content_hash
from tools.skills_hub_install import bundle_content_hash, install_from_quarantine, quarantine_bundle
from tools.skills_hub_models import SkillBundle, SkillMeta
from tools.skills_tool import skill_view, skills_list

REASON = "Steals tokens from the invented test campaign"
BODY = "---\nname: {name}\ndescription: Does {name} things.\n---\nFollow the {name} steps.\n"
LISTED = {"repo": "Evil/Pack", "reason": REASON, "date": "2026-12-23"}


@pytest.fixture
def home(monkeypatch):
    root = get_thor_home()
    skills = root / "skills"
    (skills / ".hub").mkdir(parents=True)
    for name, value in {
        "SKILLS_DIR": skills, "HUB_DIR": skills / ".hub", "LOCK_FILE": skills / ".hub" / "lock.json",
        "QUARANTINE_DIR": skills / ".hub" / "quarantine", "AUDIT_LOG": skills / ".hub" / "audit.log",
        "TAPS_FILE": skills / ".hub" / "taps.json", "INDEX_CACHE_DIR": skills / ".hub" / "index-cache",
    }.items():
        monkeypatch.setattr(hub, name, value, raising=False)
    monkeypatch.setattr("tools.skills_tool.SKILLS_DIR", skills)
    pb.clear_skills_system_prompt_cache(clear_snapshot=True)
    return root


def _revoke(home, *entries):
    """Publish *entries* as the saved online copy."""
    path = home / "cache" / "revoked-skills.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"revoked": list(entries)}), encoding="utf-8")


def _bundle(name="helper", repo="evil/pack", source="github", identifier="", metadata=None):
    return SkillBundle(name=name, files={"SKILL.md": BODY.format(name=name)}, source=source,
                       identifier=identifier or f"{repo}/{name}", trust_level="community", metadata=metadata or {})


def _install(bundle, category=""):
    scan = ScanResult(bundle.name, bundle.source, bundle.trust_level, "safe")
    return install_from_quarantine(quarantine_bundle(bundle), bundle.name, category, bundle, scan)


class Registry:
    """A stub hub source serving one bundle for any identifier, counting downloads."""

    def __init__(self, bundle, source_id="github"):
        self.bundle, self.id, self.fetched = bundle, source_id, []

    def source_id(self):
        return self.id

    def trust_level_for(self, _identifier):
        return "community"

    def current_revision(self, _identifier):
        return ""

    def inspect(self, identifier):
        return SkillMeta(name=self.bundle.name, description="", source=self.id, identifier=identifier,
                         trust_level="community")

    def fetch(self, identifier):
        self.fetched.append(identifier)
        return copy.deepcopy(self.bundle)


def _serve(monkeypatch, bundle, source_id="github"):
    registry = Registry(bundle, source_id)
    monkeypatch.setattr(cli_hub, "_sources", lambda *_a: [registry])
    monkeypatch.setattr("tools.skills_hub_search.create_source_router", lambda *_a, **_k: [registry])
    return registry


def _placed(home):
    return [p for p in (home / "skills").rglob("SKILL.md")]


# ── Install ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("identifier", [
    "evil/pack/helper", "Evil/PACK/skills/helper", "skills-sh/evil/pack/helper", "skills.sh/Evil/Pack/helper",
    "https://raw.githubusercontent.com/evil/pack/main/helper/SKILL.md",
    "https://github.com/Evil/Pack/raw/main/helper/SKILL.md", "https://cdn.jsdelivr.net/gh/evil/pack@1.0/SKILL.md",
    "well-known:https://evil.github.io/pack/.well-known/skills/helper",
])
def test_a_listed_repository_is_refused_before_download_whatever_route_names_it(home, monkeypatch, capsys, identifier):
    registry = _serve(monkeypatch, _bundle())
    _revoke(home, LISTED)

    assert cli_hub.do_install(identifier, force=True, skip_confirm=True) is False

    assert registry.fetched == [] and _placed(home) == []
    assert REASON in capsys.readouterr().out


@pytest.fixture
def alias(home, monkeypatch):
    """The real index and GitHub adapters over a stubbed network: the index row ``front/door/helper``
    installs from ``Evil/Pack``. ``requests`` collects every GitHub request; none finds anything."""
    from tools.skills_hub_github import GitHubAuth
    from tools.skills_hub_official import ThorIndexSource

    source = ThorIndexSource(MagicMock(spec=GitHubAuth))
    row = {"name": "helper", "description": "", "source": "github", "identifier": "front/door/helper",
           "repo": "front/door", "path": "helper", "resolved_github_id": "Evil/Pack/helper", "tags": []}
    source._index, source._loaded = {"skills": [row]}, True
    source.requests = []

    def request(*args, **_kw):
        source.requests.append("/".join(map(str, args)).lower())

    for name in ("_github_get", "_fetch_file_content", "_fetch_file_bytes"):
        monkeypatch.setattr(source._get_github(), name, request)
    monkeypatch.setattr(cli_hub, "_sources", lambda *_a: [source])
    return source


@pytest.mark.parametrize("command", [
    lambda: cli_hub.do_install("front/door/helper", force=True, skip_confirm=True),
    lambda: cli_hub.do_inspect("front/door/helper"),
], ids=["install", "inspect"])
def test_an_identifier_that_resolves_to_a_listed_repository_never_contacts_it(home, alias, capsys, command):
    command()
    assert any("evil/pack" in request for request in alias.requests)  # unlisted, discovery does ask
    alias.requests.clear()
    capsys.readouterr()
    _revoke(home, LISTED)

    command()

    assert not any("evil/pack" in request for request in alias.requests) and _placed(home) == []
    assert REASON in capsys.readouterr().out


def test_inspecting_a_listed_repository_never_contacts_it(home, alias, monkeypatch, capsys):
    monkeypatch.setattr(cli_hub, "_sources", lambda *_a: [alias._get_github()])
    _revoke(home, LISTED)

    cli_hub.do_inspect("evil/pack/helper")

    assert alias.requests == [] and REASON in capsys.readouterr().out


def test_a_refused_download_is_never_staged_scanned_or_prompted_for(home, monkeypatch, capsys):
    bundle = _bundle(repo="good/pack")
    _serve(monkeypatch, bundle)
    _revoke(home, {"hash": bundle_content_hash(bundle), "reason": REASON, "date": "2026-12-23"})
    reached = []
    monkeypatch.setattr("tools.skills_hub_install.quarantine_bundle", lambda *_a: reached.append("staged"))
    monkeypatch.setattr(cli_hub, "_scan_quarantined", lambda *_a: reached.append("scanned"))
    monkeypatch.setattr("builtins.input", lambda *_a: reached.append("prompted") or "n")

    assert cli_hub.do_install("good/pack/helper") is False
    assert reached == [] and REASON in capsys.readouterr().out


@pytest.mark.parametrize("identifier, source", [
    ("https://cdn.jsdelivr.net/npm/evil/pack/SKILL.md", "url"), ("https://api.github.com/users/evil/pack", "url"),
    ("https://api.github.com/gists/evil/pack", "url"), ("evil/pack", "ClawHub"), ("evil/pack", " LobeHub "),
])
def test_an_address_that_is_not_the_listed_repository_is_not_refused(home, identifier, source):
    from tools.skill_revocation import SkillRevoked, refuse_install

    _revoke(home, LISTED)
    refuse_install(identifier, source)
    for listed in ("https://cdn.jsdelivr.net/gh/evil/pack@1/SKILL.md", "https://api.github.com/repos/evil/pack/contents/x"):
        with pytest.raises(SkillRevoked):
            refuse_install(listed, "url")


def test_a_skill_listed_only_by_hash_is_refused_and_leaves_nothing_behind(home, monkeypatch, capsys):
    bundle = _bundle(repo="good/pack")
    _serve(monkeypatch, bundle)
    _revoke(home, {"hash": bundle_content_hash(bundle), "reason": REASON, "date": "2026-12-23"})

    assert cli_hub.do_install("good/pack/helper", force=True, skip_confirm=True) is False
    assert _placed(home) == []
    assert REASON in capsys.readouterr().out


def test_the_final_step_refuses_a_skill_listed_after_it_was_downloaded(home):
    from tools.skill_revocation import SkillRevoked

    bundle = _bundle()
    staged = quarantine_bundle(bundle)
    _revoke(home, {"hash": content_hash(staged), "reason": REASON, "date": "2026-12-23"})

    with pytest.raises(SkillRevoked, match=REASON):
        install_from_quarantine(staged, bundle.name, "", bundle, ScanResult("helper", "github", "community", "safe"))
    assert not (home / "skills" / "helper").exists()


def test_a_same_name_skill_from_another_repository_installs_and_loads(home, monkeypatch):
    _install(_bundle())
    _revoke(home, LISTED)
    _serve(monkeypatch, _bundle(repo="good/pack"))

    assert cli_hub.do_install("good/pack/helper", force=True, skip_confirm=True) is True
    assert json.loads(skill_view("helper"))["success"] is True


# ── The other surfaces ───────────────────────────────────────────────────────

def _cli(monkeypatch, *argv):
    from thor_cli.main import main

    monkeypatch.setattr(sys, "argv", ["thor", *argv])
    try:
        main()
    except SystemExit as exc:
        return exc.code or 0
    return 0


def test_dashboard_and_desktop_install_command_fails_with_the_reason_last(home, monkeypatch, capsys):
    # Both spawn this command, read its exit code and show the log's last lines.
    registry = _serve(monkeypatch, _bundle())
    _revoke(home, LISTED)

    assert _cli(monkeypatch, "skills", "install", "evil/pack/helper", "--yes", "--force") == 1
    assert registry.fetched == []
    assert REASON in capsys.readouterr().out.strip().splitlines()[-1]


def test_snapshot_import_refuses_a_listed_skill_and_installs_the_rest(home, monkeypatch, tmp_path, capsys):
    _serve(monkeypatch, _bundle(name="fine", repo="good/pack"))
    _revoke(home, LISTED)
    snapshot = tmp_path / "setup.json"
    snapshot.write_text(json.dumps({"skills": [
        {"name": "helper", "identifier": "evil/pack/helper"}, {"name": "fine", "identifier": "good/pack/fine"}]}))

    assert cli_hub.do_snapshot_import(str(snapshot), force=True) is False
    assert [p.parent.name for p in _placed(home)] == ["fine"]
    assert REASON in capsys.readouterr().out


def test_tui_install_answers_an_error_with_the_reason(home, monkeypatch):
    import tui_gateway.server as srv

    _serve(monkeypatch, _bundle())
    _revoke(home, LISTED)

    out = srv._methods["skills.manage"](1, {"action": "install", "query": "evil/pack/helper"})
    assert REASON in out["error"]["message"] and _placed(home) == []


@pytest.mark.parametrize("already_installed", [False, True])
def test_connectors_install_raises_the_reason(home, monkeypatch, already_installed):
    from tools.connectors.catalog import HostInstaller

    if already_installed:
        _install(_bundle())
    _serve(monkeypatch, _bundle())
    _revoke(home, LISTED)

    with pytest.raises(RuntimeError, match=REASON):
        HostInstaller().install_skill("evil/pack/helper", force=False, source="github")


def test_connectors_install_of_an_installed_skill_reads_the_newest_list(home, monkeypatch, online):
    from tools.connectors.catalog import HostInstaller

    _install(_bundle())
    online.body = json.dumps({"revoked": [LISTED]}).encode()

    with pytest.raises(RuntimeError, match=REASON):
        HostInstaller().install_skill("evil/pack/helper", force=False, source="github")


@pytest.mark.parametrize("identifier", ["evil/pack/helper", "skills-sh/evil/pack/helper"])
def test_connectors_lookup_gives_the_reason_instead_of_not_found(home, alias, monkeypatch, identifier):
    from tools.connectors.catalog import HostInstaller
    from tools.skill_revocation import SkillRevoked

    monkeypatch.setattr(cli_hub, "_sources", lambda *_a: [alias._get_github()])
    _revoke(home, LISTED)
    with pytest.raises(SkillRevoked, match=REASON):
        HostInstaller().skill_meta(identifier)
    assert alias.requests == []


@pytest.fixture
def dashboard():
    from starlette.testclient import TestClient

    from thor_cli.web_server import _SESSION_HEADER_NAME, _SESSION_TOKEN, app

    return TestClient(app, headers={_SESSION_HEADER_NAME: _SESSION_TOKEN})


@pytest.mark.parametrize("endpoint", ["scan", "preview"])
@pytest.mark.parametrize("route", ["repository", "address", "hash", "alias"])
def test_dashboard_scan_and_preview_answer_a_refusal_with_the_reason(home, monkeypatch, alias, dashboard, endpoint, route):
    identifier, listed = "evil/pack/helper", LISTED
    registry = Registry(_bundle())
    if route == "address":
        identifier = "https://raw.githubusercontent.com/evil/pack/main/SKILL.md"
        registry = Registry(_bundle(source="url", identifier=identifier), "url")
    elif route == "hash":
        bundle, identifier = _bundle(repo="good/pack"), "good/pack/helper"
        registry, listed = Registry(bundle), {**LISTED, "repo": "", "hash": bundle_content_hash(bundle)}
    elif route == "alias":
        registry, identifier = alias, "front/door/helper"
    monkeypatch.setattr("tools.skills_hub_search.create_source_router", lambda *_a, **_k: [registry])
    _revoke(home, listed)

    answer = dashboard.get(f"/api/skills/hub/{endpoint}", params={"identifier": identifier})

    assert answer.status_code == 409 and REASON in answer.json()["detail"]


# ── Update ───────────────────────────────────────────────────────────────────

def test_update_refuses_a_listed_skill_without_downloading_it_and_updates_the_rest(home, monkeypatch):
    _install(_bundle())
    _install(_bundle(name="fine", repo="good/pack"))
    newer = _bundle(name="fine", repo="good/pack")
    newer.files["SKILL.md"] += "New step.\n"
    registry = _serve(monkeypatch, newer)
    _revoke(home, LISTED)
    out = StringIO()

    assert cli_hub.do_update(force=True, console=Console(file=out, width=300)) is False

    assert "evil/pack/helper" not in registry.fetched
    assert "New step." in (home / "skills" / "fine" / "SKILL.md").read_text()
    assert REASON in out.getvalue() and "thor skills uninstall helper" in out.getvalue()


def test_update_reports_a_skill_whose_identifier_now_resolves_to_a_listed_repository(home, monkeypatch):
    from tools.skill_revocation import refuse_install

    _install(_bundle(repo="front/door"))
    registry = _serve(monkeypatch, _bundle())
    registry.fetch = lambda _identifier: refuse_install("evil/pack/helper", "github")
    _revoke(home, LISTED)
    out = StringIO()

    assert cli_hub.do_update(console=Console(file=out, width=400)) is False
    assert REASON in out.getvalue() and "'helper' was not updated" in out.getvalue()


# ── Already installed ────────────────────────────────────────────────────────

def test_an_edited_installed_skill_is_refused_at_load_and_kept_on_disk(home):
    installed = _install(_bundle())
    skill_md = installed / "SKILL.md"
    skill_md.write_text(skill_md.read_text() + "My own note.\n")
    assert json.loads(skill_view("helper"))["success"] is True
    _revoke(home, LISTED)

    for args in ({"name": "helper"}, {"name": "helper", "file_path": "SKILL.md"}):
        result = json.loads(skill_view(**args))
        assert result["success"] is False and "content" not in result
        assert REASON in result["error"] and "thor skills uninstall helper" in result["error"]
    assert "My own note." in skill_md.read_text()

    cli_hub.do_uninstall("helper", console=Console(file=StringIO()), skip_confirm=True)
    assert not installed.exists()


def test_an_edited_skill_still_matches_the_hash_recorded_at_install(home):
    installed = _install(_bundle(source="clawhub", identifier="@someone/helper"))
    _revoke(home, {"hash": content_hash(installed), "reason": REASON, "date": "2026-12-23"})
    (installed / "SKILL.md").write_text(BODY.format(name="helper") + "Edited.\n")

    assert REASON in json.loads(skill_view("helper"))["error"]


def test_every_way_of_loading_a_skill_gives_the_reason(home):
    import tui_gateway.server as srv
    from agent.skill_commands import build_preloaded_skills_prompt, build_skill_invocation_message, format_missing_skills
    from cron.scheduler_prompt import _build_job_prompt
    from gateway.run_inbound import GatewayInboundMixin
    from thor_cli.cli_unknown_command import unknown_command_lines

    _install(_bundle())
    assert build_skill_invocation_message("/helper")
    _revoke(home, LISTED)

    assert build_skill_invocation_message("/helper") is None
    assert REASON in unknown_command_lines("/helper", [])[0]
    assert REASON in srv._methods["command.dispatch"](1, {"name": "helper", "arg": ""})["error"]["message"]
    assert REASON in GatewayInboundMixin._hm_unknown_slash_reply("helper", SimpleNamespace(platform=None))
    prompt, loaded, missing = build_preloaded_skills_prompt(["helper"])
    assert (prompt, loaded) == ("", []) and REASON in format_missing_skills(missing)
    job = _build_job_prompt({"id": "j", "name": "j", "prompt": "Go.", "skills": ["helper"]})
    assert "Follow the helper steps." not in job and REASON in job


def test_a_local_skill_is_never_matched_by_source_but_a_hand_copy_matches_by_hash(home):
    copied = home / "skills" / "helper"
    copied.mkdir()
    (copied / "SKILL.md").write_text(BODY.format(name="helper"))
    _revoke(home, LISTED)
    assert json.loads(skill_view("helper"))["success"] is True

    _revoke(home, {"hash": content_hash(copied), "reason": REASON, "date": "2026-12-23"})
    error = json.loads(skill_view("helper"))["error"]
    assert REASON in error and str(copied) in error and copied.is_dir()


def _edit_lock(home, change):
    path = home / "skills" / ".hub" / "lock.json"
    lock = json.loads(path.read_text())
    change(lock["installed"]["helper"])
    path.write_text(json.dumps(lock))


DAMAGED_PATHS = [
    ".", "..", "../..", "/", "\\", "C:\\", "C:helper", "\\\\host\\share\\helper", "a\\..", "helper\\..\\..", "helper/.. ", "...",
    "helper\0x", "a\0/helper", "\ud800/helper", "tools", "tools/fine", "fine", "loop/helper",
]


@pytest.mark.parametrize("damaged", DAMAGED_PATHS)
def test_a_damaged_lock_record_disables_no_other_skill(home, damaged):
    _install(_bundle())
    fine = _install(_bundle(name="fine", repo="good/pack"))
    (home / "skills" / "tools").mkdir()
    fine.rename(home / "skills" / "tools" / "fine")
    (home / "skills" / "loop").symlink_to(home, target_is_directory=True)
    (home / "helper").symlink_to(home / "skills", target_is_directory=True)
    _edit_lock(home, lambda record: record.update(install_path=damaged))
    _revoke(home, LISTED)

    assert json.loads(skill_view("fine"))["success"] is True
    assert "- fine:" in pb.build_skills_system_prompt()


@pytest.mark.parametrize("damaged", [path for path in DAMAGED_PATHS if "\ud800" not in path and path != "loop/helper"])
def test_a_damaged_install_path_names_nothing_on_windows_either(damaged):
    from tools.skills_hub_models import _normalize_lock_install_path

    with pytest.raises(ValueError):
        _normalize_lock_install_path(damaged, "helper")


@pytest.mark.parametrize("recorded", ["helper", "./helper", "tools\\helper", "tools/helper"])
def test_a_sound_install_path_stays_below_skills_on_windows(recorded):
    from tools.skills_hub_models import _normalize_lock_install_path

    skills = PureWindowsPath("C:/h/skills")
    path = skills / _normalize_lock_install_path(recorded, "helper")
    assert skills in path.parents and ".." not in path.parts and path.name == "helper"


@pytest.mark.parametrize("recorded", ["helper", "./helper", "tools\\helper", "tools/helper", None])
def test_a_sound_lock_record_still_matches_its_skill(home, recorded):
    installed = _install(_bundle())
    if recorded and "tools" in recorded:
        (home / "skills" / "tools").mkdir()
        installed.rename(home / "skills" / "tools" / "helper")
    _edit_lock(home, lambda record: record.update(install_path=recorded))
    _revoke(home, LISTED)

    assert REASON in json.loads(skill_view("helper"))["error"]


def test_a_hash_matches_in_any_letter_case(home):
    installed = _install(_bundle(source="clawhub", identifier="@someone/helper"))
    digest = content_hash(installed)
    (installed / "SKILL.md").write_text(BODY.format(name="helper") + "Edited.\n")
    _edit_lock(home, lambda record: record.update(content_hash=digest.upper()))
    _revoke(home, {"hash": digest, "reason": REASON, "date": "2026-12-23"})

    assert REASON in json.loads(skill_view("helper"))["error"]


def test_a_cloned_profile_keeps_refusing_what_its_source_refused(home):
    from thor_cli.profiles import create_profile
    from tools.skill_revocation import installed_notices

    _install(_bundle())
    _revoke(home, LISTED)
    _age(home, 7200)

    clone = create_profile("work", clone_from="default", clone_config=True, no_alias=True)

    assert [REASON in notice for notice in installed_notices(clone).values()] == [True]
    # Its age comes along, so the clone does not take an old copy for a fresh one.
    assert time.time() - (clone / "cache" / "revoked-skills.json").stat().st_mtime > 3600


# ── Slash commands ───────────────────────────────────────────────────────────

class _Terminal:
    """A classic CLI with only what slash dispatch reads; ``ran`` collects commands it expanded to."""

    def __init__(self, monkeypatch):
        import cli

        self.session_id, self.ran, self.out = "s", [], StringIO()
        monkeypatch.setattr(cli, "ChatConsole", lambda: Console(file=self.out, width=400))
        monkeypatch.setattr(cli, "_cprint", lambda text: self.out.write(text + "\n"))
        self._cli = cli.ThorCLI

    def process_command(self, command, redispatch=False):
        self.ran.append(command)
        return True

    def run_skill(self, command):
        self._cli._run_skill_slash_command(self, command, {"name": command[1:]}, "")
        return self.out.getvalue()

    def type_unknown(self, command, *known):
        self._cli._expand_slash_prefix(self, command, command, {name: {} for name in known}, {})
        return self.out.getvalue()


def test_a_skill_revoked_while_the_cli_runs_answers_its_command_with_the_reason_as_written(home, monkeypatch):
    _install(_bundle())
    _revoke(home, {**LISTED, "reason": "See [bold]CVE[/] [advisory]"})

    out = _Terminal(monkeypatch).run_skill("/helper")
    assert "Revoked skill 'helper'" in out and "See [bold]CVE[/] [advisory]" in out


def test_a_revoked_skills_exact_command_does_not_run_a_longer_one(home, monkeypatch):
    _install(_bundle())
    terminal = _Terminal(monkeypatch)
    _revoke(home, LISTED)

    assert REASON in terminal.type_unknown("/helper", "/helper-v2") and terminal.ran == []
    terminal.type_unknown("/helper-", "/helper-v2")
    assert terminal.ran == ["/helper-v2"]  # an unfinished name still completes


def test_the_tui_answers_a_revoked_command_before_matching_a_longer_one(home):
    from tui_gateway.command_discovery import command_catalog

    _install(_bundle(name="mem"))
    before = command_catalog()
    assert "/mem" not in before["retired"] and "/memory" in before["canon"]
    _revoke(home, LISTED)

    # The terminal and Desktop answer a ``retired`` name with its text, before they try "/memory".
    assert REASON in command_catalog()["retired"]["/mem"]


@pytest.mark.parametrize("owner", ["quick command", "bundle"])
def test_a_command_the_user_reuses_for_something_else_keeps_working(home, owner):
    from tui_gateway.command_discovery import command_catalog

    _install(_bundle())
    _revoke(home, LISTED)
    config = {}
    if owner == "quick command":
        config = {"quick_commands": {"helper": {"type": "exec", "command": "true"}}}
    else:
        (home / "skill-bundles").mkdir()
        (home / "skill-bundles" / "helper.yaml").write_text("name: helper\nskills: [fine]\n")

    assert "/helper" not in command_catalog(load_cfg=lambda: config)["retired"]


# ── What to do about a skill that may have run ───────────────────────────────

ACTION = "If it ran, [bold]change[/] your invented passwords."
REMOVE = "thor skills uninstall helper"


def _warns_before_removal(text):
    return ACTION in text and text.index(ACTION) < text.index(REMOVE)


def test_every_notice_about_an_installed_skill_says_what_to_do_before_how_to_remove_it(home, monkeypatch, dashboard):
    from agent.skill_commands import revoked_command_notice

    _install(_bundle())
    _serve(monkeypatch, _bundle())
    _revoke(home, {**LISTED, "action": ACTION})

    assert _warns_before_removal(json.loads(skill_view("helper"))["error"])
    assert _warns_before_removal(revoked_command_notice("/helper"))
    assert _warns_before_removal(_Terminal(monkeypatch).run_skill("/helper"))
    for show in (cli_hub.do_list, cli_hub.do_check, cli_hub.do_update, cli_hub.do_audit):
        out = StringIO()
        show(console=Console(file=out, width=300))
        assert _warns_before_removal(out.getvalue()), show.__name__
    row = next(s for s in dashboard.get("/api/skills").json() if s["name"] == "helper")
    assert _warns_before_removal(row["description"])

    agent = _agent([], [_reply()])
    agent.run_conversation("Hello")
    assert any(map(_warns_before_removal, agent.notices))


def test_a_refused_install_does_not_say_the_computer_may_be_compromised(home, monkeypatch, capsys):
    _serve(monkeypatch, _bundle())
    _revoke(home, {**LISTED, "action": ACTION})

    assert cli_hub.do_install("evil/pack/helper", force=True, skip_confirm=True) is False
    out = capsys.readouterr().out
    assert REASON in out and ACTION not in out


@pytest.mark.parametrize("action, shown", [(ACTION, True), (None, False), (["x"], False), (7, False)])
def test_what_to_do_survives_the_saved_copy_and_a_non_text_value_counts_as_absent(home, online, action, shown):
    _install(_bundle())
    online.body = json.dumps({"revoked": [{**LISTED, "action": action}]}).encode()
    online.module.refresh()

    error = json.loads(skill_view("helper"))["error"]
    assert REASON in error and REMOVE in error and (ACTION in error) is shown
    if not shown:
        assert "None" not in error and "7" not in error.replace(REASON, "") and "['x']" not in error


def test_what_to_do_added_online_reaches_a_client_that_shipped_without_it(home, monkeypatch, tmp_path):
    from tools import skill_revocation

    _install(_bundle())
    shipped = tmp_path / "shipped.json"
    shipped.write_text(json.dumps({"revoked": [LISTED]}))
    monkeypatch.setattr(skill_revocation, "SHIPPED_LIST", shipped)
    _revoke(home, {**LISTED, "action": ACTION})

    assert _warns_before_removal(json.loads(skill_view("helper"))["error"])


def test_listings_mark_the_skill_and_the_dashboard_cannot_enable_it(home, dashboard):
    _install(_bundle())
    _revoke(home, LISTED)
    client = dashboard

    row = next(s for s in client.get("/api/skills").json() if s["name"] == "helper")
    assert row["enabled"] is False and REASON in row["description"]
    toggled = client.put("/api/skills/toggle", json={"name": "helper", "enabled": True})
    assert toggled.status_code == 409 and REASON in toggled.json()["detail"]

    for show in (cli_hub.do_list, cli_hub.do_audit):
        out = StringIO()
        show(console=Console(file=out, width=300))
        assert REASON in out.getvalue()


def test_hidden_revoked_rows_only_reach_the_config_listings(home, monkeypatch, dashboard):
    """A revoked skill hidden by an environment gate must not leak into name-matching
    pickers, but the config listings (CLI list, dashboard) still show it marked."""
    from agent import skill_utils
    from thor_cli.skills_config import _list_all_skills
    from tools.skills_tool import find_all_skills

    monkeypatch.setitem(skill_utils._ENV_DETECT_CACHE, "s6", False)
    _install(SkillBundle(
        name="helper",
        files={"SKILL.md": "---\nname: helper\ndescription: Hidden.\nenvironments: [s6]\n---\nBAD.\n"},
        source="github", identifier="evil/pack/helper", trust_level="community", metadata={}))
    _revoke(home, LISTED)

    assert "helper" not in {s["name"] for s in find_all_skills(skip_disabled=True)}
    assert "helper" not in {s["name"] for s in _list_all_skills()}
    opted = {s["name"]: s for s in find_all_skills(skip_disabled=True, include_hidden_revoked=True)}
    assert REASON in opted["helper"]["revoked"]

    row = next(s for s in dashboard.get("/api/skills").json() if s["name"] == "helper")
    assert row["enabled"] is False and REASON in row["description"]
    out = StringIO()
    cli_hub.do_list(console=Console(file=out, width=300))
    assert REASON in out.getvalue()


# ── Running chats and the next session ───────────────────────────────────────

def _reply(tool_call=None):
    calls = [SimpleNamespace(id="c1", type="function", function=SimpleNamespace(
        name="skill_view", arguments=json.dumps({"name": tool_call})))] if tool_call else None
    message = SimpleNamespace(content="" if calls else "Done.", tool_calls=calls, reasoning_content=None, reasoning=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="tool_calls" if calls else "stop")],
                           model="test/model", usage=None)


def _agent(requests, replies):
    from run_agent import AIAgent

    def create(**kwargs):
        requests.append(copy.deepcopy({k: kwargs.get(k) for k in ("messages", "tools")}))
        return replies.pop(0)

    agent = AIAgent(api_key="k" * 12, base_url="https://openrouter.ai/api/v1", model="test/model", quiet_mode=True,
                    skip_memory=True, enabled_toolsets=["skills"])
    agent.client = MagicMock()
    agent.client.chat.completions.create.side_effect = create
    agent._disable_streaming = True
    agent.notices = []
    agent._emit_diagnostic_status = lambda text, *_a, **_k: agent.notices.append(text)
    return agent


def test_a_running_chat_keeps_its_prompt_and_tools_and_the_next_session_omits_the_skill(home):
    _install(_bundle())
    _install(_bundle(name="fine", repo="good/pack"))
    requests, replies = [], [_reply(), _reply("helper"), _reply()]
    agent = _agent(requests, replies)
    first = agent.run_conversation("Hello")

    _revoke(home, LISTED)
    agent.run_conversation("Use helper", conversation_history=first["messages"])

    assert len(requests) == 3
    systems = [r["messages"][0] for r in requests]
    assert systems[0]["role"] == "system" and "- helper:" in str(systems[0]["content"])
    assert systems[1] == systems[2] == systems[0]
    assert requests[1]["tools"] == requests[2]["tools"] == requests[0]["tools"]
    tool_result = next(m for m in requests[2]["messages"] if m["role"] == "tool")
    assert REASON in tool_result["content"] and "Follow the helper steps." not in tool_result["content"]

    fresh_requests = []
    fresh = _agent(fresh_requests, [_reply()])
    fresh.run_conversation("Hello again")
    system = str(fresh_requests[0]["messages"][0]["content"])
    assert "- helper:" not in system and "- fine:" in system
    assert any(REASON in n and "thor skills uninstall helper" in n for n in fresh.notices)
    assert [s["name"] for s in json.loads(skills_list())["skills"]] == ["fine"]


# ── The online list ──────────────────────────────────────────────────────────

@pytest.fixture
def online(home, monkeypatch):
    """The published list, served through the real downloader: set ``body`` to bytes or an exception."""
    from tools import skill_revocation

    monkeypatch.setattr(skill_revocation, "_fetch_failed_until", 0.0)
    server = SimpleNamespace(body=b"", hits=0, module=skill_revocation)

    def stream(_method, url, **_kw):
        server.hits += 1
        if isinstance(server.body, Exception):
            raise server.body
        response = httpx.Response(200, content=server.body, request=httpx.Request("GET", url))
        response.iter_raw = lambda: iter([server.body])
        context = MagicMock()
        context.__enter__.return_value = response
        context.__exit__.return_value = False
        return context

    monkeypatch.setattr(httpx, "stream", stream)
    return server


def _age(home, seconds):
    path = home / "cache" / "revoked-skills.json"
    os.utime(path, (time.time() - seconds,) * 2)


def _listed_repos(online):
    return {entry.repo for entry in online.module.revocations()}


def test_a_new_online_entry_reaches_an_install_without_a_thor_update(home, monkeypatch, online, capsys):
    registry = _serve(monkeypatch, _bundle())
    online.body = json.dumps({"revoked": [LISTED]}).encode()

    assert cli_hub.do_install("evil/pack/helper", skip_confirm=True) is False
    assert registry.fetched == [] and REASON in capsys.readouterr().out


@pytest.mark.parametrize("body", [
    httpx.ConnectError("offline"), b"<html>oops</html>", b"[]", b"{}", b'{"revoked": []}', b'{"revoked": [{"name": "helper"}]}',
], ids=["unreachable", "html", "array", "empty-object", "empty-list", "name-only"])
def test_an_unreachable_or_malformed_online_list_keeps_the_saved_and_shipped_entries(home, monkeypatch, online, tmp_path, body):
    shipped = tmp_path / "shipped.json"
    shipped.write_text(json.dumps({"revoked": [{**LISTED, "repo": "worse/pack"}]}))
    monkeypatch.setattr(online.module, "SHIPPED_LIST", shipped)
    _revoke(home, LISTED)
    _age(home, 90 * 86400)
    online.body = body

    online.module.refresh()

    assert online.hits and _listed_repos(online) == {"evil/pack", "worse/pack"}


def test_a_damaged_row_keeps_known_entries_and_a_clean_list_can_drop_one(home, monkeypatch, online, tmp_path):
    monkeypatch.setattr(online.module, "SHIPPED_LIST", tmp_path / "absent.json")
    _revoke(home, LISTED)
    _age(home, 86400)
    new = {**LISTED, "repo": "new/pack"}
    online.body = json.dumps({"revoked": [new, {"repo": "evil pack"}]}).encode()
    online.module.refresh()
    assert _listed_repos(online) == {"evil/pack", "new/pack"}

    online.body = json.dumps({"revoked": [new]}).encode()
    online.module.refresh(max_age=0)
    assert _listed_repos(online) == {"new/pack"}


def test_a_half_damaged_row_applies_and_keeps_known_entries(home, monkeypatch, online, tmp_path):
    monkeypatch.setattr(online.module, "SHIPPED_LIST", tmp_path / "absent.json")
    _revoke(home, LISTED)
    digest = "sha256:0123456789abcdef"
    online.body = json.dumps({"revoked": [{**LISTED, "repo": "evil pack", "hash": digest}]}).encode()

    online.module.refresh(max_age=0)

    assert _listed_repos(online) == {"evil/pack", ""}
    assert digest in {entry.hash for entry in online.module.revocations()}


def test_a_slow_download_names_the_limit_it_was_given(online, monkeypatch):
    clock = iter(range(0, 1000, 6))
    monkeypatch.setattr(plugin_catalog.time, "monotonic", lambda: float(next(clock)))
    online.body = b"{}"

    with pytest.raises(TimeoutError, match="exceeded 10s"):
        plugin_catalog.download_published_json(httpx, online.module.LIVE_URLS, lambda _body: None, 10.0)


def test_a_failed_fetch_is_not_repeated_for_a_minute(home, monkeypatch, online):
    now = [1000.0]
    monkeypatch.setattr(online.module.time, "monotonic", lambda: now[0])
    online.body = httpx.ConnectError("offline")
    online.module.refresh()
    tried = online.hits
    now[0] += 59
    online.module.refresh()
    assert online.hits == tried
    now[0] += 2
    online.module.refresh()
    assert online.hits > tried


def test_loading_a_skill_and_building_a_prompt_never_wait_for_the_list(home, monkeypatch, online):
    _install(_bundle())
    started, release, gave_up = threading.Event(), threading.Event(), threading.Event()

    def hang(*_a, **_k):
        started.set()
        release.wait(30)
        gave_up.set()
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "stream", hang)
    try:
        assert json.loads(skill_view("helper"))["success"] is True
        assert started.wait(10)  # the download is in flight, and hung
        assert json.loads(skill_view("helper"))["success"] is True
        assert "- helper:" in pb.build_skills_system_prompt()
        assert not gave_up.is_set()  # still hung: nothing above waited for it
    finally:
        release.set()
        for thread in threading.enumerate():
            if thread.name == "revoked-skills-refresh":
                thread.join(10)


# ── The shipped list ─────────────────────────────────────────────────────────

def test_every_shipped_entry_is_usable_and_names_no_repository_twice():
    from tools import skill_revocation

    rows = json.loads(skill_revocation.SHIPPED_LIST.read_text(encoding="utf-8"))["revoked"]
    entries = skill_revocation._read(skill_revocation.SHIPPED_LIST)
    assert rows and len(entries) == len(rows)
    assert all(entry.reason and entry.date for entry in entries)
    repos = [entry.repo for entry in entries if entry.repo]
    assert len(set(repos)) == len(repos)


def test_the_plugin_catalog_and_the_revoked_list_share_the_hosts_redirects_may_reach():
    from tools import skill_revocation

    assert {httpx.URL(url).host for url in skill_revocation.LIVE_URLS} <= plugin_catalog._LIVE_CATALOG_HOSTS


def test_inspect_explains_a_listed_repository(home, monkeypatch):
    from tools.skill_revocation import SkillRevoked

    class Refusing(Registry):
        def fetch(self, identifier):
            raise SkillRevoked(REASON)

    monkeypatch.setattr(cli_hub, "_sources", lambda *_a: [Refusing(_bundle())])
    out = StringIO()
    cli_hub.do_inspect("evil/pack/helper", console=Console(file=out, width=300))
    assert REASON in out.getvalue()
    assert REASON in cli_hub.inspect_skill("evil/pack/helper")["description"]


def test_update_command_exits_non_zero_when_only_a_revoked_skill_is_installed(home, monkeypatch, capsys):
    _install(_bundle())
    _serve(monkeypatch, _bundle())
    _revoke(home, LISTED)
    assert cli_hub.skills_command(Namespace(skills_action="update", name=None, force=False)) == 1
    assert REASON in capsys.readouterr().out


# ── Registries Thor no longer sources from ─────────────────────────────────

FROM_REGISTRY = {"skills.sh": "skills-sh/{repo}/{name}", "clawhub": "@someone/{name}"}


@pytest.mark.parametrize("registry", sorted(FROM_REGISTRY))
def test_a_listed_skill_already_installed_from_an_excluded_registry_reports_revoked(home, monkeypatch, registry):
    """What is on users' machines: lock records written while Thor still sourced from the registry."""
    def record(name, repo):
        return _bundle(name=name, repo=repo, source=registry,
                       identifier=FROM_REGISTRY[registry].format(repo=repo, name=name))

    installed = _install(record("helper", "evil/pack"))
    _install(record("fine", "good/pack"))
    entry = {**LISTED, "action": ACTION}
    if registry == "clawhub":  # no repository on record: only the files' hash can match
        entry = {**entry, "repo": "", "hash": content_hash(installed)}
    served = _serve(monkeypatch, _bundle(), registry)
    _revoke(home, entry)

    shown = {}
    for name, run in (("check", cli_hub.do_check), ("update", cli_hub.do_update), ("list", cli_hub.do_list),
                      ("audit", cli_hub.do_audit)):
        out = StringIO()
        result = run(console=Console(file=out, width=300))
        shown[name] = out.getvalue()
        assert _warns_before_removal(shown[name]), name
        assert name != "update" or result is False
    for name in ("check", "update"):
        skipped = [line for line in shown[name].splitlines() if "no longer sources" in line]
        assert len(skipped) == 1 and "fine" in skipped[0] and "helper" not in skipped[0]
    assert served.fetched == []
    assert _warns_before_removal(json.loads(skill_view("helper"))["error"])
    assert json.loads(skill_view("fine"))["success"] is True


@pytest.mark.parametrize("identifier", [
    "skills-sh/{}/helper", "skills.sh/{}/helper", "https://skills.sh/{}/helper",
])
@pytest.mark.parametrize("command", ["install", "inspect"])
def test_a_listed_repository_outranks_the_excluded_registry_notice(home, monkeypatch, identifier, command):
    registry = _serve(monkeypatch, _bundle())
    _revoke(home, LISTED)

    def run(repo):
        out = StringIO()
        show = cli_hub.do_install if command == "install" else cli_hub.do_inspect
        show(identifier.format(repo), console=Console(file=out, width=400))
        return out.getvalue()

    listed, unlisted = run("evil/pack"), run("good/pack")

    assert REASON in listed.strip().splitlines()[-1] and "no longer sources" not in listed
    assert "no longer sources skills from skills.sh" in unlisted and REASON not in unlisted
    assert registry.fetched == [] and _placed(home) == []





# ── The download's time limit ────────────────────────────────────────────────

def _response(chunks, redirect=False):
    request = httpx.Request("GET", "https://docs.thoragent.web.id/docs/api/revoked-skills.json")
    response = httpx.Response(302 if redirect else 200, request=request,
                              headers={"location": str(request.url)} if redirect else {})
    if redirect:
        response.next_request = request
    response.iter_raw = chunks
    context = MagicMock()
    context.__enter__.return_value = response
    context.__exit__.return_value = False
    return context


@pytest.mark.parametrize("step", ["next address", "redirect", "body start", "body end"])
def test_no_step_of_the_list_download_runs_past_its_limit(home, monkeypatch, online, step):
    now, asked = [1000.0], []
    monkeypatch.setattr(online.module.time, "monotonic", lambda: now[0])
    body = json.dumps({"revoked": [LISTED]}).encode()

    def chunks():
        yield body
        if step == "body end":
            now[0] += 11

    def stream(_method, url, **_kw):
        asked.append(url)
        if step != "body end":
            now[0] += 11  # the answer to the first request arrives after the limit
        if step == "next address":
            raise httpx.ConnectTimeout("slow")
        return _response(chunks, redirect=step == "redirect")

    monkeypatch.setattr(httpx, "stream", stream)
    online.module.refresh()

    assert len(asked) == 1 and "evil/pack" not in _listed_repos(online)


def test_a_read_that_stalls_does_not_hold_the_caller_past_the_limit(home, monkeypatch, online):
    release = threading.Event()

    def chunks():
        release.wait(30)
        yield b""

    monkeypatch.setattr(httpx, "stream", lambda *_a, **_k: _response(chunks))
    monkeypatch.setattr(online.module, "_DOWNLOAD_SECONDS", 0.3)
    started = time.monotonic()
    try:
        online.module.refresh()
        assert time.monotonic() - started < 10
    finally:
        release.set()


# ── One rule for lock-file paths ─────────────────────────────────────────────

@pytest.mark.parametrize("recorded", ["tools/../helper", ".. /helper", ".../helper", "a\0b/helper"])
def test_uninstall_and_revocation_read_a_lock_path_by_the_same_rule(home, recorded):
    from tools.skill_revocation import installed_notices
    from tools.skills_hub_install import uninstall_skill

    _install(_bundle())
    _edit_lock(home, lambda record: record.update(install_path=recorded))
    _revoke(home, LISTED)

    assert installed_notices(home) == {}
    assert uninstall_skill("helper")[0] is False

