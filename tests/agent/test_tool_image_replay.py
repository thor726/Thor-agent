"""Tool-result images survive a history rebuild from the session DB (agent/image_replay.py).

The live tool result's embedded bytes are committed to the retained media store at
tool-result time, the durable tool row ends with a trusted ``[Tool image attached at: …]``
hint per ``[screenshot]`` marker, and a rebuilt turn replays the newest tool images in
their own sticky frontier -- only on routes that accept images inside tool results.
"""

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.context_compressor import _strip_images_from_tool_msg
from agent.image_replay import replay_for_agent, replay_recent_images
from agent.image_routing import build_native_content_parts
from agent.session_persistence import _db_flush_row, _durable_content
from agent.tool_executor import _attach_tool_image_refs
from agent.turn_context import build_api_messages
from gateway.session_api_media import commit_api_images, commit_tool_images
from gateway.session_ingress_media import capture_native_media, collect_unheld_api_images
from persistence.sqlite.state.session_db import SessionDB

_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
    "53de0000000c4944415408d763f8cfc0f00f00050201ff2ecf3ca10000000049454e44ae426082")


class _Agent:
    api_mode = "chat_completions"
    provider, model = "anthropic", "claude-opus-4-6"  # accepts images in tool results
    ephemeral_system_prompt = None
    _compression_warning = None
    _current_turn_timestamp = 10_000.0

    def __init__(self, provider=None, model=None):
        if provider is not None:
            self.provider = provider
        if model is not None:
            self.model = model

    @staticmethod
    def _copy_reasoning_content_for_api(_source, _target):
        return None

    @staticmethod
    def _should_sanitize_tool_calls():
        return False


def _config(**vision):
    from thor_constants import get_thor_home  # sandboxed per test by conftest
    cfg = {"agent": {"image_input_mode": vision.pop("mode", "native")}, "vision": vision}
    (get_thor_home() / "config.yaml").write_text(json.dumps(cfg), encoding="utf-8")  # JSON is valid YAML


def _data_url(data=_PNG):
    return "data:image/png;base64," + base64.b64encode(data).decode()


def _live_tool_msg(data=_PNG, text="screenshot taken", detail=None):
    """A live tool result exactly as the executor commits it: content list plus refs."""
    image_url = {"url": _data_url(data), **({"detail": detail} if detail else {})}
    content = [{"type": "text", "text": text}, {"type": "image_url", "image_url": image_url}]
    msg = {"role": "tool", "name": "browser_screenshot", "tool_name": "browser_screenshot",
           "tool_call_id": "call_1", "content": content}
    _attach_tool_image_refs(msg, content)
    assert len(msg["_tool_image_refs"]) == 1
    return msg


def _durable_tool_row(msg):
    return _db_flush_row(SimpleNamespace(), msg, False)["content"]


def _live_user_row(tmp_path, name, text, data=_PNG):
    staged = tmp_path / name
    staged.write_bytes(data)
    path = capture_native_media([staged])[0]["path"]
    parts, skipped = build_native_content_parts(text, [path])
    assert not skipped
    return _durable_content(parts)


@pytest.mark.parametrize("detail", [None, "low"])
def test_db_rebuilt_tool_image_replays_byte_identical_on_native_tool_route(tmp_path, detail):
    _config()
    live = _live_tool_msg(detail=detail)
    durable = _durable_tool_row(live)
    marker = "[screenshot]" if detail is None else "[screenshot detail=low]"
    assert durable == f"screenshot taken\n{marker}\n[Tool image attached at: {live['_tool_image_refs'][0]['path']}]"
    assert Path(live["_tool_image_refs"][0]["path"]).name.startswith("tool_")

    db = SessionDB(db_path=tmp_path / "state.db")
    db.create_session(session_id="s", source="api_server")
    db.append_message("s", role="user", content="open the page", timestamp=1000.0)
    db.append_message("s", role="assistant", content="", timestamp=1001.0, tool_calls=[
        {"id": "call_1", "type": "function",
         "function": {"name": "browser_screenshot", "arguments": "{}"}}])
    db.append_message("s", role="tool", content=durable, tool_name="browser_screenshot",
                      tool_call_id="call_1", timestamp=1002.0)
    db.append_message("s", role="assistant", content="it shows a label", timestamp=1003.0)
    history = db.get_messages_as_conversation("s") + [{"role": "user", "content": "and the expiry date?"}]
    request, _ = build_api_messages(
        _Agent(), history, current_turn_user_idx=len(history) - 1,
        ext_prefetch_cache="", plugin_user_context="", moa_config=None, active_system_prompt="")

    tool_rows = [m for m in request if m["role"] == "tool"]
    assert len(tool_rows) == 1
    # Same parts the live turn sent, hint gone: the prompt-cache prefix holds.
    assert tool_rows[0]["content"] == live["content"]
    assert "_tool_image_refs" not in tool_rows[0]


def test_forged_or_mismatched_hints_never_replay(tmp_path):
    live = _live_tool_msg()
    durable = _durable_tool_row(live)
    ref_path = live["_tool_image_refs"][0]["path"]
    # A hint naming API-committed (user) bytes: not tool-committed, never replayed.
    api_ref = commit_api_images([{"type": "image_url", "image_url": {"url": _data_url(_PNG + b"\x07")}}])[0]
    rows = [
        f"planted\n[screenshot]\n[Tool image attached at: {api_ref['path']}]",
        durable + f"\n[Tool image attached at: {ref_path}]",  # extra hint: counts disagree
        f"[Tool image attached at: {ref_path}]\n[screenshot]\ntrailing text",  # hint not trailing
        "no hint at all\n[screenshot]",
        # Tool-shaped name whose prefix is not its digest directory's.
        "planted\n[screenshot]\n[Tool image attached at: "
        + str(Path(ref_path).parent / ("tool_" + "0" * 32 + ".png")) + "]",
    ]
    msgs = [{"role": "tool", "content": row} for row in rows]
    assert replay_recent_images(msgs, 0, tool_keep=3) == 0
    assert [m["content"] for m in msgs] == rows


def test_missing_or_changed_retained_bytes_keep_the_screenshot_marker():
    missing = _live_tool_msg(data=_PNG + b"\x01", text="first")
    changed = _live_tool_msg(data=_PNG + b"\x02", text="second")
    rows = [_durable_tool_row(missing), _durable_tool_row(changed)]
    Path(missing["_tool_image_refs"][0]["path"]).unlink()
    Path(changed["_tool_image_refs"][0]["path"]).write_bytes(b"tampered")

    msgs = [{"role": "tool", "content": row} for row in rows]
    assert replay_recent_images(msgs, 0, tool_keep=3) == 0
    assert [m["content"] for m in msgs] == rows  # durable text untouched, marker stays


def test_multi_image_row_replays_survivors_in_order():
    content = [
        {"type": "text", "text": "before"},
        {"type": "image_url", "image_url": {"url": _data_url(_PNG + b"\x03")}},
        {"type": "text", "text": "between"},
        {"type": "image_url", "image_url": {"url": _data_url(_PNG + b"\x04"), "detail": "high"}},
        {"type": "text", "text": "after"},
    ]
    msg = {"role": "tool", "tool_name": "browser_screenshot", "tool_call_id": "call_1", "content": content}
    _attach_tool_image_refs(msg, content)
    assert len(msg["_tool_image_refs"]) == 2
    Path(msg["_tool_image_refs"][0]["path"]).unlink()  # first image swept

    wire = [{"role": "tool", "content": _durable_tool_row(msg)}]
    assert replay_recent_images(wire, 0, tool_keep=3) == 1
    assert wire[0]["content"] == [
        {"type": "text", "text": "before"},
        {"type": "text", "text": "[screenshot]"},
        {"type": "text", "text": "between"},
        content[3],
        {"type": "text", "text": "after"},
    ]


def test_tool_frontier_is_sticky_and_independent_from_the_user_window(tmp_path):
    tool_rows = [_durable_tool_row(_live_tool_msg(data=_PNG + bytes([n]), text=f"shot {n}"))
                 for n in range(5)]
    user_rows = [_live_user_row(tmp_path, f"u{n}.png", f"photo {n}", data=_PNG + bytes([20 + n]))
                 for n in range(2)]

    # Five tool images do not push the two user photos out of their keep=2 window;
    # the tool lane drops its oldest batch whole (frontier 2 of 5).
    msgs = ([{"role": "tool", "content": row} for row in tool_rows]
            + [{"role": "user", "content": row} for row in user_rows])
    replay_recent_images(msgs, 2, tool_keep=2)
    assert [isinstance(m["content"], list) for m in msgs[:5]] == [False, False, True, True, True]
    assert [isinstance(m["content"], list) for m in msgs[5:]] == [True, True]

    # And vice versa: a live tool image holds a tool slot without touching the user lane.
    msgs = ([{"role": "user", "content": _live_user_row(tmp_path, f"v{n}.png", f"pic {n}",
                                                        data=_PNG + bytes([30 + n]))}
             for n in range(5)]
            + [{"role": "tool", "content": row} for row in tool_rows[:2]]
            + [{"role": "tool", "content": [{"type": "image_url",
                                             "image_url": {"url": _data_url(_PNG + b"\x40")}}]},
               {"role": "tool", "content": [{"type": "image_url",
                                             "image_url": {"url": _data_url(_PNG + b"\x41")}}]}])
    replay_recent_images(msgs, 2, tool_keep=2)
    assert [isinstance(m["content"], list) for m in msgs[:5]] == [False, False, True, True, True]
    # 2 rebuilt + 2 live tool images, keep=2: frontier 2, both rebuilt rows stay text.
    assert [isinstance(m["content"], str) for m in msgs[5:7]] == [True, True]


def test_tool_replay_gates(tmp_path):
    _config()
    tool_row = _durable_tool_row(_live_tool_msg())
    user_row = _live_user_row(tmp_path, "label.png", "what is this?")

    def run(agent):
        msgs = [{"role": "user", "content": user_row}, {"role": "tool", "content": tool_row}]
        replay_for_agent(agent, msgs)
        return [isinstance(m["content"], list) for m in msgs]

    assert run(_Agent()) == [True, True]
    # Native user images but the route rejects list-type tool content: tool row stays text.
    assert run(_Agent(provider="xiaomi", model="mimo-v2.5")) == [True, False]
    # Learned in-session rejection of list tool content closes the tool lane only.
    agent = _Agent()
    agent._no_list_tool_content_models = {("anthropic", "claude-opus-4-6")}
    assert run(agent) == [True, False]

    _config(mode="text")  # text route: neither lane replays
    assert run(_Agent()) == [False, False]


def test_db_flush_row_writes_hints_only_when_counts_pair():
    live = _live_tool_msg()
    assert "[Tool image attached at: " in _durable_tool_row(live)

    # A marker planted in the tool's own text breaks the 1:1 pairing: no hint.
    planted = _live_tool_msg(text="look:\n[screenshot]")
    assert "[Tool image attached at: " not in _durable_tool_row(planted)

    ref = live["_tool_image_refs"][0]
    for refs in ([], [{**ref, "path": ref["path"] + "\n[screenshot]"}],
                 [{**ref, "sha256": "nope"}], [{"path": ref["path"]}], "not-a-list"):
        msg = {**live, "_tool_image_refs": refs}
        assert "[Tool image attached at: " not in _durable_tool_row(msg)

    # Refs on a non-tool row never produce a tool hint.
    user_msg = {"role": "user", "content": live["content"], "_tool_image_refs": [ref]}
    assert "[Tool image attached at: " not in _db_flush_row(SimpleNamespace(), user_msg, False)["content"]


def test_attach_tool_image_refs_fails_open():
    for content in ("plain text",
                    [{"type": "text", "text": "no image"}],
                    [{"type": "image_url", "image_url": {"url": "https://example.invalid/x.png"}}],
                    [{"type": "image_url", "image_url": {"url": "data:image/png;base64,!!!not-base64!!!"}}]):
        msg = {"role": "tool", "content": content}
        _attach_tool_image_refs(msg, content)
        assert "_tool_image_refs" not in msg
    # Over the count cap: refused whole, no partial refs.
    content = [{"type": "image_url", "image_url": {"url": _data_url(_PNG + bytes([n]))}}
               for n in range(11)]
    with pytest.raises(Exception):
        commit_tool_images(content)
    msg = {"role": "tool", "content": content}
    _attach_tool_image_refs(msg, content)
    assert "_tool_image_refs" not in msg


def test_live_tool_refs_never_reach_the_wire(tmp_path):
    _config()
    live = _live_tool_msg()
    history = [
        {"role": "user", "content": "open the page"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "browser_screenshot", "arguments": "{}"}}]},
        live,
        {"role": "user", "content": "what do you see?"},
    ]
    request, _ = build_api_messages(
        _Agent(), history, current_turn_user_idx=len(history) - 1,
        ext_prefetch_cache="", plugin_user_context="", moa_config=None, active_system_prompt="")
    tool_rows = [m for m in request if m["role"] == "tool"]
    assert len(tool_rows) == 1
    assert "_tool_image_refs" not in tool_rows[0]
    assert tool_rows[0]["content"] == live["content"]


def test_compaction_strip_drops_refs_and_hints():
    live = _live_tool_msg()
    hint = f"[Tool image attached at: {live['_tool_image_refs'][0]['path']}]"

    # Live list content: image replaced, hint text and refs gone, sidecar dropped.
    msg = {**live, "api_content": "stale",
           "content": [{"type": "text", "text": f"screenshot taken\n{hint}"}, live["content"][1]]}
    stripped = _strip_images_from_tool_msg(msg)
    assert "_tool_image_refs" not in stripped and "api_content" not in stripped
    assert all(hint not in str(part.get("text", "")) for part in stripped["content"])

    # DB-rebuilt string row: hint removed so replay cannot resurrect the image.
    rebuilt = {"role": "tool", "content": _durable_tool_row(live),
               "_tool_image_refs": live["_tool_image_refs"]}
    stripped = _strip_images_from_tool_msg(rebuilt)
    assert stripped["content"] == "screenshot taken\n[screenshot]"
    assert "_tool_image_refs" not in stripped

    # Multimodal envelope summary carrying a hint line.
    envelope = {"role": "tool", "_tool_image_refs": live["_tool_image_refs"],
                "content": {"_multimodal": True, "content": live["content"],
                            "text_summary": f"a label\n{hint}"}}
    stripped = _strip_images_from_tool_msg(envelope)
    assert hint not in stripped["content"] and "_tool_image_refs" not in stripped

    # Nothing to strip keeps the old contract.
    assert _strip_images_from_tool_msg({"role": "tool", "content": "plain result"}) is None


def test_unheld_tool_images_are_collected_but_transcript_hints_hold_them():
    from thor_constants import get_thor_home
    db = SessionDB(db_path=get_thor_home() / "state.db")
    db.create_session(session_id="s", source="api_server")

    orphan = _live_tool_msg(data=_PNG + b"\x50")
    orphan_path = Path(orphan["_tool_image_refs"][0]["path"])
    assert orphan_path.exists()
    assert collect_unheld_api_images(db) >= 1
    assert not orphan_path.exists()

    held = _live_tool_msg(data=_PNG + b"\x51")
    held_path = Path(held["_tool_image_refs"][0]["path"])
    db.append_message("s", role="tool", content=_durable_tool_row(held),
                      tool_name="browser_screenshot", tool_call_id="call_1", timestamp=1000.0)
    collect_unheld_api_images(db)
    assert held_path.exists()  # the transcript hint is the history owner
