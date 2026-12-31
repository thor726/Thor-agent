"""The model reads saved memory with credentials masked; ordinary facts and the file stay as written.
A write whose approval gate cannot be loaded is refused, never waved through."""

import json
import sys
from types import SimpleNamespace

import pytest

from agent import redact
from agent.inline_tool_executors import _memory
from tools.memory_tool import memory_tool
from tools.memory_tool_store import MemoryStore, mask_credentials, mask_memory_reply

SECRET = "Zq9Xw7Lk2Vb8Nm4Rt6Yp"
FACTS = ("Build host: ssh://deployuser@build.example.com", "Call Ann on +14155551234",
         "Password: stored in the 1Password vault", "DB_PASSWORD=***")
HIDDEN = (f"Staging DB_PASSWORD={SECRET}, port 5432", f"Service https://user:{SECRET}@host.example.com/x",
          f"Header Authorization: Bearer {SECRET} for staging")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(redact, "_REDACT_ENABLED", True)
    monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: tmp_path)
    return MemoryStore()


def _ask(store, *operations):
    """One ``memory`` call as the model makes it, and the reply it reads."""
    agent = SimpleNamespace(_memory_store=store, _memory_manager=None)
    reply = _memory(agent, {"target": "memory", "operations": list(operations)}, None)
    assert SECRET not in reply
    return json.loads(reply)


def _shown(store):
    store.load_from_disk()
    return store.format_for_system_prompt("memory").splitlines()[3]


@pytest.mark.parametrize("write", [
    {"action": "add", "content": "should not be written"},
    {"operations": [{"action": "add", "content": "should not be written"}]},
], ids=["single", "batch"])
def test_memory_write_is_refused_when_the_gate_module_cannot_load(store, monkeypatch, caplog, write):
    import tools
    from thor_cli.observability import shared_metrics_loop

    # Both the package attribute and the sys.modules entry would satisfy the import.
    monkeypatch.delattr(tools, "write_approval", raising=False)
    monkeypatch.setitem(sys.modules, "tools.write_approval", None)
    recorded = []
    monkeypatch.setattr(shared_metrics_loop, "record_builtin_memory_call",
                        lambda *a, **kw: recorded.append(kw))
    result = json.loads(memory_tool(target="user", store=store, **write))

    assert recorded == [{"outcome": "rejected", "failure_class": "gate_refused"}]
    assert "tools.write_approval could not be loaded" in caplog.text
    assert result["success"] is False and "Nothing was saved" in result["error"]
    assert store.user_entries == []


@pytest.mark.parametrize("entry", [
    f"deploy key ghp_{SECRET}", f"Staging DB_PASSWORD={SECRET}, port 5432",
    f"Feed https://h.example.com/x?page=2&api_key={SECRET}"])
def test_a_saved_credential_never_reaches_the_model_and_stays_editable(store, tmp_path, entry):
    assert json.loads(memory_tool("add", "memory", entry, store=store))["success"]
    store.load_from_disk()
    shown = store.format_for_system_prompt("memory")
    assert SECRET not in shown and entry.split()[0] in shown
    assert SECRET in (tmp_path / "MEMORY.md").read_text(encoding="utf-8")
    # The model only knows the masked form, so that form selects the entry.
    reply = mask_memory_reply(memory_tool("remove", "memory", old_text=mask_credentials(entry), store=store))
    assert json.loads(reply)["success"] and SECRET not in reply


def test_ordinary_facts_are_saved_and_shown_unchanged(store):
    for fact in FACTS:
        assert json.loads(memory_tool("add", "memory", fact, store=store))["success"]
    store.load_from_disk()
    assert [mask_credentials(fact) for fact in FACTS] == list(FACTS)
    assert all(fact in store.format_for_system_prompt("memory") for fact in FACTS)


def test_the_masked_text_selects_its_own_entry_and_a_preview_is_masked_before_it_is_cut(store):
    real, copy = f"Service https://user:{SECRET}@host.example.com/x", "Backup: Service https://user:***@host.example.com/x"
    long = f"Service {'y' * 50} https://user:{SECRET}@host.example.com/x"
    for entry in (copy, real, long):
        assert json.loads(memory_tool("add", "memory", entry, store=store))["success"]
    assert SECRET[:6] not in memory_tool("remove", "memory", old_text="Service", store=store)
    assert json.loads(memory_tool("remove", "memory", old_text="Service https://user:***@host.example.com/x", store=store))["success"]
    assert store._entries_for("memory") == [copy, long]


def test_masking_follows_redact_secrets_setting(store, monkeypatch):
    assert _ask(store, {"action": "add", "content": HIDDEN[0]})["success"]
    assert SECRET not in _shown(store)
    monkeypatch.setattr(redact, "_REDACT_ENABLED", False)
    assert _shown(store) == HIDDEN[0]
    assert mask_credentials(HIDDEN[0]) == HIDDEN[0]


@pytest.mark.parametrize("setting", [
    "AUTH_PROVIDER=google-oauth2-corp-2025", "SECRET_BACKEND=vault", "PASSWORD_MIN_LENGTH=12",
    "CACHE_KEY=build-cache-v2-linux-x64", "AUTH_MODE=oauth2-device-Code", "PASSWORD_POLICY=strict",
    "TOKEN_URL=https://auth.example.com/oauth2/token"])
def test_a_setting_named_after_a_credential_stays_readable(setting):
    assert mask_credentials(f"Staging has {setting}, port 5432") == f"Staging has {setting}, port 5432"


@pytest.mark.parametrize("pair", [
    f"AUTH_PROVIDER=ghp_{SECRET}", f"API_KEY_PROD={SECRET}", f"DEPLOY_KEY={SECRET}", f"GITHUB_TOKEN_2={SECRET}",
    f"VAULT_SECRET_ID={SECRET}", f"DB_PASSWORD_PROD={SECRET}", f"COSMOS_PRIMARY_KEY={SECRET}", f"AUTH_HEADER={SECRET}"])
def test_a_credential_in_an_assignment_is_still_masked(pair):
    assert SECRET not in mask_credentials(pair)


@pytest.mark.parametrize("user", ["svc_build_2025", "john.smith123", "a1b2c3d4e5f6a7b8c9d0e1f2"])
def test_an_ssh_user_name_stays_readable_and_a_token_in_its_place_does_not(user):
    note = f"Deploy with ssh://{user}@build.example.com and ssh://ghp_{SECRET}@git.example.com"
    shown = mask_credentials(note)
    assert f"ssh://{user}@build.example.com" in shown and SECRET not in shown
    assert SECRET not in mask_credentials(f"ssh://{user}:{SECRET}@build.example.com")


@pytest.mark.parametrize("pair,value", [
    ('DB_PASSWORD="correct horse battery"', "correct horse battery"),
    ("DB_PASSWORD='correct horse battery'", "correct horse battery"),
    ("DB_PASSWORD = correct-horse-battery-9", "correct-horse-battery-9"),
    ('API_TOKEN = "correct horse battery"', "correct horse battery")])
def test_a_quoted_or_spaced_credential_assignment_is_masked(store, pair, value):
    entry = f"Staging uses {pair}, port 5432"
    assert store.add("memory", entry)["success"]
    shown = _shown(store)
    assert value not in shown and shown.endswith(", port 5432")


@pytest.mark.parametrize("note", [
    "password = see the vault", "token = one word per line", "PASSWORD = see the vault", "TOKEN = one word per line",
    "DB_PASSWORD = ${DB_PASSWORD}", "API_KEY = process.env.STAGING_API_KEY", "PASSWORD_MIN_LENGTH = 12",
    'AUTH_PROVIDER="Google Workspace SSO"', "AUTH_PROVIDER = google-oauth2-corp-2025",
    "CACHE_KEY = build-cache-v2-linux-x64", "AUTH_SERVICE = KeycloakProd01",
    'PASSWORD_HINT = "ask the platform team"', 'PASS = "all 962 tests green"', 'if DB_PASSWORD == "correct horse"',
    'Bob said "correct horse battery staple" is a joke'])
def test_prose_and_settings_around_an_equals_sign_stay_readable(note):
    assert mask_credentials(note) == note
