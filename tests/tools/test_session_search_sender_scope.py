"""``group_sessions.recall_scope``: in a shared group chat, one member's recall never reaches another's sessions.

Thor's default is ``sender``; ``shared`` is the explicit opt-out. Direct
messages and local callers keep unscoped recall either way.
"""

import itertools
import json
import os

import pytest

from gateway.session_context import reset_session_vars, set_session_vars
from persistence.sqlite.state.session_db import SessionDB
from thor_constants import get_thor_home
from tools.session_search_tool import session_search

GROUP = {"chat_id": "-100777", "chat_type": "group"}
_config_stamp = itertools.count(1)


@pytest.fixture(autouse=True)
def _no_ambient_turn(monkeypatch):
    """No gateway turn bound unless a test binds one (a shell inside a turn exports its vars)."""
    for name in [n for n in os.environ if n.startswith("THOR_SESSION_")]:
        monkeypatch.delenv(name)
    reset_session_vars()
    yield
    reset_session_vars()


@pytest.fixture
def db(tmp_path):
    handle = SessionDB(tmp_path / "state.db")
    # Alice and Bob each have a per-user session in one Telegram group, plus DMs;
    # one group row has no sender.
    for sid, user, chat in (("alice_group", "111", GROUP), ("bob_group", "222", GROUP),
                            ("anon_group", None, GROUP),
                            ("alice_dm", "111", {"chat_id": "111", "chat_type": "dm"}),
                            ("bob_dm", "222", {"chat_id": "222", "chat_type": "dm"})):
        handle.create_session(sid, source="telegram", user_id=user, **chat)
        handle.append_message(sid, role="user", content=f"{sid} private budget figure")
        handle.append_message(sid, role="assistant", content=f"noted the budget for {sid}")
    handle.create_session("bob_now", source="telegram", user_id="222", **GROUP)  # Bob's live turn
    yield handle
    handle.close()


def _set_config(text: str) -> None:
    path = get_thor_home() / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    stamp = 1_700_000_000_000_000_000 + next(_config_stamp) * 1_000_000
    os.utime(path, ns=(stamp, stamp))  # config cache keys on the file signature


def _found(raw: str) -> set[str]:
    return {r["session_id"] for r in json.loads(raw).get("results", [])}


@pytest.mark.parametrize("config, expected", [
    ("", {"bob_group"}),  # Thor default `sender`: no opt-in needed
    ("group_sessions:\n  recall_scope: sender\n", {"bob_group"}),
    ("group_sessions:\n  recall_scope: shared\n",
     {"alice_group", "bob_group", "anon_group", "alice_dm", "bob_dm"}),  # explicit opt-out
])
def test_group_member_recall_is_limited_to_their_own_sessions(db, config, expected):
    _set_config(config)
    search = _found(session_search(query="budget", limit=10, db=db, current_session_id="bob_now"))
    browse = _found(session_search(limit=10, db=db, current_session_id="bob_now")) - {"bob_now"}
    read_alice = json.loads(session_search(session_id="alice_group", db=db, current_session_id="bob_now"))
    assert search == expected
    assert browse == expected
    assert (read_alice.get("success") is not False) == ("alice_group" in expected)
    if "alice_group" not in expected:  # out of scope reads as a miss, not a refusal
        assert "not found" in read_alice["error"]


def test_operator_listed_sender_also_recalls_their_own_dms_only(db):
    _set_config("group_sessions:\n  recall_scope: sender\n  recall_operators: ['telegram:222']\n")
    found = _found(session_search(query="budget", limit=10, db=db, current_session_id="bob_now"))
    assert found == {"bob_group", "bob_dm"}


def _bind_live_group_turn(actor: str) -> None:
    """The gateway context of a turn in the shared group, asked by *actor* (``""``: several senders joined it)."""
    set_session_vars(platform="telegram", chat_id="-100777", chat_type="group", actor_id=actor)


@pytest.mark.parametrize("actor, expected", [("222", {"bob_group"}), ("", set())])
def test_shared_thread_scopes_to_the_live_actor_not_the_session_owner(db, actor, expected):
    # One shared thread session, stored under Alice (its first sender, an operator); Bob asks now.
    db.create_session("thread_now", source="telegram", user_id="111", **GROUP)
    _set_config("group_sessions:\n  recall_operators: ['telegram:111']\n")
    _bind_live_group_turn(actor)
    assert _found(session_search(query="budget", limit=10, db=db, current_session_id="thread_now")) == expected


def test_caller_row_without_chat_type_keeps_the_live_group_scope(db):
    # A delegated subagent's (or legacy) session row carries no chat origin of its own.
    db.create_session("subagent_now", source="telegram")
    _set_config("")
    _bind_live_group_turn("222")
    assert _found(session_search(query="budget", limit=10, db=db, current_session_id="subagent_now")) == {"bob_group"}


@pytest.mark.parametrize("current", ["bob_dm", None])
def test_dm_and_local_callers_keep_unscoped_recall(db, current):
    _set_config("")
    found = _found(session_search(query="budget", limit=10, db=db, current_session_id=current))
    # The caller's own live session is hidden from discovery; everyone else is reachable.
    assert {"alice_group", "alice_dm", "bob_group"} <= found


def test_group_caller_cannot_bypass_scope_with_tool_arguments(db):
    _set_config("")
    alice_message_id = db.get_messages("alice_group")[0]["id"]
    for kwargs in ({"query": "budget", "profile": "other"},
                   {"session_id": "other/alice_group"},
                   {"session_id": "alice_group", "around_message_id": alice_message_id}):
        payload = json.loads(session_search(db=db, current_session_id="bob_now", **kwargs))
        assert payload.get("success") is False, kwargs
        assert "alice_group private" not in json.dumps(payload)


def test_title_match_outside_scope_does_not_leak(db):
    db.set_session_title("alice_group", "alice launch codename")
    _set_config("")
    payload = json.loads(session_search(query="alice launch codename", db=db, current_session_id="bob_now"))
    assert "alice_group" not in _found(json.dumps(payload))
    assert "private budget" not in json.dumps(payload)


@pytest.mark.parametrize("current, expected", [
    ("bob_now", {"bob_group"}),  # a group caller stays scoped to its own sessions
    (None, {"alice_group", "bob_group", "anon_group", "alice_dm", "bob_dm"}),  # CLI keeps today's recall
])
def test_unparseable_config_does_not_reopen_shared_group_recall(db, current, expected):
    _set_config("group_sessions:\n  recall_operators: [unterminated\n")
    assert _found(session_search(query="budget", limit=10, db=db, current_session_id=current)) == expected


def test_browse_hides_an_out_of_scope_compression_root_title(db):
    # Bob's live tip continues a compressed root nobody is stored as the sender of.
    db.create_session("anon_root", source="telegram", **GROUP)
    db.set_session_title("anon_root", "alice launch codename")
    db.end_session("anon_root", end_reason="compression")
    db.create_session("bob_tip", source="telegram", user_id="222", parent_session_id="anon_root", **GROUP)
    db.append_message("bob_tip", role="user", content="follow up")
    _set_config("")
    payload = json.loads(session_search(limit=10, db=db, current_session_id="bob_now"))
    titles = {r["session_id"]: r.get("title") for r in payload["results"]}
    assert "bob_tip" in titles and titles["bob_tip"] != "alice launch codename"
