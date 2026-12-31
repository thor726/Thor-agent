"""The model reads saved memory with credentials masked; ordinary facts and the file stay as written.
A write whose approval gate cannot be loaded is refused, never waved through."""

import json
import sys
from types import SimpleNamespace

import pytest

from agent import redact
from agent.inline_tool_executors import _memory
from tools.memory_tool import apply_memory_pending, memory_tool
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
    assert _ask(store, {"action": "patch", "old_text": shown, "content": "Staging uses SSO"})["success"]


@pytest.mark.parametrize("note", [
    "password = see the vault", "token = one word per line", "PASSWORD = see the vault", "TOKEN = one word per line",
    "DB_PASSWORD = ${DB_PASSWORD}", "API_KEY = process.env.STAGING_API_KEY", "PASSWORD_MIN_LENGTH = 12",
    'AUTH_PROVIDER="Google Workspace SSO"', "AUTH_PROVIDER = google-oauth2-corp-2025",
    "CACHE_KEY = build-cache-v2-linux-x64", "AUTH_SERVICE = KeycloakProd01",
    'PASSWORD_HINT = "ask the platform team"', 'PASS = "all 962 tests green"', 'if DB_PASSWORD == "correct horse"',
    'Bob said "correct horse battery staple" is a joke'])
def test_prose_and_settings_around_an_equals_sign_stay_readable(note):
    assert mask_credentials(note) == note


@pytest.mark.parametrize("entry", HIDDEN)
@pytest.mark.parametrize("route", ["add", "one batch", "remove then add"])
def test_text_copied_from_the_prompt_is_not_saved_with_its_mask(store, tmp_path, entry, route):
    assert _ask(store, {"action": "add", "content": entry})["success"]
    masked = _shown(store)
    assert _ask(store, {"action": "add", "content": "Likes tea"})["success"]
    remove, add = {"action": "remove", "old_text": masked}, {"action": "add", "content": f"{masked} (moved)"}
    if route == "remove then add":
        assert _ask(store, remove)["success"]
    reply = _ask(store, *([remove, add] if route == "one batch" else [add]))
    assert not reply["success"] and "real value" in reply["error"]
    saved = (tmp_path / "MEMORY.md").read_text(encoding="utf-8")
    assert saved == ("Likes tea" if route == "remove then add" else f"{entry}\n§\nLikes tea")


def test_a_patch_never_writes_a_mask_and_a_hidden_span_is_not_advised_to_be_added_again(store, tmp_path):
    entry = HIDDEN[0]
    assert _ask(store, {"action": "add", "content": entry})["success"]
    reply = _ask(store, {"action": "patch", "old_text": "port 5432", "content": "DB_PASSWORD=«redacted-secret», port 5432"})
    assert not reply["success"]
    reply = _ask(store, {"action": "patch", "old_text": "=«redacted-secret», port 5432", "content": ", port 5433"})
    assert not reply["success"] and "add it again" not in reply["error"]
    assert (tmp_path / "MEMORY.md").read_text(encoding="utf-8") == entry
    assert _ask(store, {"action": "patch", "old_text": "port 5432", "content": "port 5433"})["success"]
    assert (tmp_path / "MEMORY.md").read_text(encoding="utf-8") == entry.replace("5432", "5433")


def test_a_mask_the_user_wrote_is_an_ordinary_fact_beside_a_real_credential(store):
    assert _ask(store, {"action": "add", "content": HIDDEN[1]})["success"]
    assert _ask(store, {"action": "add", "content": FACTS[0]})["success"]
    assert _ask(store, {"action": "patch", "old_text": "Build host", "content": "CI host"})["success"]
    assert store._entries_for("memory") == [HIDDEN[1], FACTS[0].replace("Build", "CI")]


@pytest.mark.parametrize("entry", HIDDEN)
@pytest.mark.parametrize("batch", [False, True])
def test_quoting_the_whole_masked_entry_replaces_it(store, entry, batch):
    assert _ask(store, {"action": "add", "content": entry})["success"]
    masked = _shown(store)
    patch = {"action": "patch", "old_text": masked, "content": "Staging uses SSO"}
    refused = _ask(store, {**patch, "content": f"{masked}, moved"})
    assert not refused["success"] and store._entries_for("memory") == [entry]
    prompt = store.format_for_system_prompt("memory")
    reply = _ask(store, *([patch, {"action": "add", "content": "Likes tea"}][:1 + batch]))
    assert reply["success"] and store._entries_for("memory") == ["Staging uses SSO", "Likes tea"][:1 + batch]
    # The prompt keeps its bytes for the whole chat (frozen snapshot).
    assert store.format_for_system_prompt("memory") == prompt


def test_a_masked_form_two_entries_share_replaces_neither(store):
    entries = [f"Staging DB_PASSWORD={SECRET}{n}, port 5432" for n in "12"]
    for entry in entries:
        assert _ask(store, {"action": "add", "content": entry})["success"]
    assert not _ask(store, {"action": "patch", "old_text": _shown(store), "content": "Staging uses SSO"})["success"]
    assert store._entries_for("memory") == entries


@pytest.mark.parametrize("action", ["patch", "remove"])
def test_literal_and_generated_masks_share_one_selector(store, tmp_path, action):
    literal = "Service https://user:***@host.example.com/x"
    entries = [literal, HIDDEN[1]]
    path = tmp_path / "MEMORY.md"
    path.write_text("\n§\n".join(entries), encoding="utf-8")
    assert mask_credentials(entries[1]) == literal
    store.load_from_disk()
    op = {"action": action, "old_text": literal}
    if action == "patch":
        op["content"] = "Service uses SSO"
    assert not _ask(store, op)["success"]
    assert path.read_text(encoding="utf-8") == "\n§\n".join(entries)


def test_a_staged_replacement_by_masked_form_applies_to_the_reviewed_entry(store):
    assert _ask(store, {"action": "add", "content": HIDDEN[0]})["success"]
    op = {"action": "patch", "old_text": _shown(store), "content": "Staging uses SSO", "matched_entry": HIDDEN[0]}
    # The pending review shows the user the text that will be saved, unmasked.
    from thor_cli.write_approval_commands import _matched_entries
    assert HIDDEN[0] in _matched_entries({"action": "batch", "operations": [op]})[0]
    assert apply_memory_pending({"action": "batch", "target": "memory", "operations": [op]}, store)["success"]
    assert store._entries_for("memory") == ["Staging uses SSO"]


@pytest.mark.parametrize("masked", [False, True])
def test_full_remove_and_add_after_lowering_the_limit(store, tmp_path, monkeypatch, masked):
    monkeypatch.setattr(redact, "_REDACT_ENABLED", masked)
    entry = HIDDEN[0]
    assert store.add("memory", entry)["success"]
    store.memory_char_limit = 24
    shown = _shown(store)
    assert (shown != entry) == masked
    add = {"action": "add", "content": "Staging uses SSO"}
    assert not _ask(store, {"action": "remove", "old_text": "Staging"}, add)["success"]
    reply = store.apply_batch("memory", [{"action": "remove", "old_text": shown}, add])
    assert reply["success"]
    assert store._entries_for("memory") == [add["content"]]
    assert (tmp_path / reply["drift_backup"]).read_text(encoding="utf-8") == entry


@pytest.mark.parametrize("route", ["patch", "remove-add", "add-remove"])
def test_rewording_a_service_note_does_not_save_the_placeholder(store, tmp_path, route):
    entry = HIDDEN[1]
    assert store.add("memory", entry)["success"]
    shown = _shown(store)
    assert "***" in shown
    content = "Service host.example.com, user user, password ***"
    remove = {"action": "remove", "old_text": shown}
    add = {"action": "add", "content": content}
    ops = {"patch": [{**remove, **add, "action": "patch"}],
           "remove-add": [remove, add], "add-remove": [add, remove]}
    assert not _ask(store, *ops[route])["success"]
    assert (tmp_path / "MEMORY.md").read_text(encoding="utf-8") == entry


@pytest.mark.parametrize("old,new", [("Service", "***Production*** Service"),
                                     ("host.example.com/x", "host.example.com/x (***new***)")])
@pytest.mark.parametrize("batch", [False, True])
def test_stars_beside_a_password_that_survives_are_ordinary_text(store, old, new, batch):
    entry = HIDDEN[1]
    assert store.add("memory", entry)["success"]
    more = [{"action": "add", "content": "Titles use ***bold italic*** text"}] if batch else []
    assert _ask(store, {"action": "patch", "old_text": old, "content": new}, *more)["success"]
    assert store._entries_for("memory") == [entry.replace(old, new), *(op["content"] for op in more)]


def test_a_dropped_password_is_not_taken_for_a_word_that_stays(store):
    entry = "Staging db postgres://pgadmin:pgadmin@db.example.com/main"
    assert store.add("memory", entry)["success"]
    assert mask_credentials(entry) != entry
    reply = _ask(store, {"action": "patch", "old_text": mask_credentials(entry), "content": "DB login pgadmin / ***"})
    assert not reply["success"] and store._entries_for("memory") == [entry]


LOGIN = f"https://user:{SECRET}@host.example/x"


@pytest.mark.parametrize("entry,new", [
    (f"Service {LOGIN} (***old***)", "Service host.example/x, password ***"),
    (f"Rated *** hotel, login {LOGIN}", "Rated *** hotel, password ***"),
    (f"Staging DB_PASSWORD={SECRET}, port 5432", "Staging password ***"),
    (f"Service {LOGIN}", "Service uses ***SSO***")])
@pytest.mark.parametrize("route", ["patch", "remove and add"])
def test_a_dropped_credential_leaves_no_new_mask_behind(store, entry, new, route):
    for content in (entry, "Likes tea"):
        assert store.add("memory", content)["success"]
    shown = mask_credentials(entry)
    operations = [{"action": "patch", "old_text": shown, "content": new}] if route == "patch" else [
        {"action": "remove", "old_text": shown}, {"action": "add", "content": new}]
    assert not _ask(store, *operations)["success"] and store._entries_for("memory") == [entry, "Likes tea"]


def test_stars_the_note_already_had_stay_when_its_credential_is_dropped(store):
    entry = f"Service {LOGIN} (***old***)"
    assert store.add("memory", entry)["success"]
    patch = {"action": "patch", "old_text": mask_credentials(entry), "content": "Service uses SSO (***old***)"}
    assert _ask(store, patch)["success"]
    assert store._entries_for("memory") == ["Service uses SSO (***old***)"]


def _look_alikes(store, tmp_path, count, *others):
    """*count* saved credentials with the same wording, and the one text the model sees for all of them."""
    entries = [f"Deploy key ghp_{SECRET}{n}" for n in range(count)]
    (tmp_path / "MEMORY.md").write_text("\n§\n".join([*entries, *others]), encoding="utf-8")
    masked = _shown(store)
    assert {mask_credentials(entry) for entry in entries} == {masked}
    return entries, {"action": "remove", "old_text": masked}


@pytest.mark.parametrize("others", [(), ("Likes tea",), ("Likes tea", "literal copy")])
def test_as_many_removes_as_look_alikes_delete_exactly_those(store, tmp_path, others):
    _, remove = _look_alikes(store, tmp_path, 2)
    kept = [f"{remove['old_text']} (note)" if other == "literal copy" else other for other in others]
    _look_alikes(store, tmp_path, 2, *kept)
    reply = _ask(store, remove, remove)
    assert reply["success"] and store._entries_for("memory") == kept
    assert (tmp_path / "MEMORY.md").read_text(encoding="utf-8") == "\n§\n".join(kept)


@pytest.mark.parametrize("saved,sent", [(2, 1), (2, 3), (3, 2), (1, 2)])
def test_any_other_number_of_removes_changes_nothing_and_says_how_many_look_the_same(store, tmp_path, saved, sent):
    _, remove = _look_alikes(store, tmp_path, saved)
    # The longer note contains the same text: a spare remove must not fall through to it.
    _look_alikes(store, tmp_path, saved, f"{remove['old_text']} (note)", "Likes tea")
    before = (tmp_path / "MEMORY.md").read_bytes()
    reply = _ask(store, *[remove] * sent)
    assert not reply["success"] and (tmp_path / "MEMORY.md").read_bytes() == before
    assert f"{saved} saved entr" in reply["error"] and f"exactly {saved} identical" in reply["error"]
    assert "memory file" in reply["error"] and "more specific" not in reply["error"]


@pytest.mark.parametrize("action", ["remove", "patch"])
def test_one_edit_of_a_shared_masked_form_is_refused_with_the_way_out(store, tmp_path, action):
    entries, remove = _look_alikes(store, tmp_path, 2)
    op = {**remove, "action": action, **({"content": "Uses SSO"} if action == "patch" else {})}
    for reply in (_ask(store, op), json.loads(memory_tool(**op, store=store))):
        assert not reply["success"] and "exactly 2 identical" in reply["error"]
    assert store._entries_for("memory") == entries
    # The real text still selects its own entry.
    assert json.loads(memory_tool("remove", old_text=entries[1], store=store))["success"]
    assert store._entries_for("memory") == entries[:1]


@pytest.mark.parametrize("alone", [False, True])
def test_a_staged_delete_of_look_alikes_removes_only_the_reviewed_ones(store, tmp_path, monkeypatch, alone):
    from tools import write_approval as wa
    monkeypatch.setattr("tools.skill_provenance.is_unattended_review", lambda: True)
    staged = []
    monkeypatch.setattr(wa, "stage_write", lambda kind, payload, **kw: staged.append(payload) or {"id": "1"})
    entries, remove = _look_alikes(store, tmp_path, 2)
    assert not _ask(store, remove)["success"] and not staged
    assert _ask(store, remove, remove)["staged"] and store._entries_for("memory") == entries
    assert [op["matched_entry"] for op in staged[0]["operations"]] == entries
    later = [] if alone else [f"Deploy key ghp_{SECRET}9"]
    (tmp_path / "MEMORY.md").write_text("\n§\n".join([*later, *entries]), encoding="utf-8")
    assert apply_memory_pending(staged[0], store)["success"]
    assert store._entries_for("memory") == later
