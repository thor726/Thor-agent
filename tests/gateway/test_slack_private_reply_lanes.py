"""Private-reply lanes: a Slack slash answer reaches only its asker, across
queueing, restart, and the late results of work it left behind."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.platforms.event import MessageEvent, MessageType
from gateway.session import SessionSource
from gateway.session_private_reply import (
    asked_privately, bind_later_lane, bind_private_asker, mark_private,
    mark_private_result, private_asker, send_result_notice,
)
from plugins.platforms.slack.adapter import SlackAdapter


def _adapter():
    a = SlackAdapter(PlatformConfig(enabled=True, token="xoxb-test"))
    a._app = MagicMock()
    a._app.client = AsyncMock()
    a._app.client.chat_postMessage = AsyncMock(return_value={"ok": True, "ts": "1.2"})
    a._app.client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
    a._app.client.files_upload_v2 = AsyncMock(return_value={"ok": True})
    a._app.client.conversations_open = AsyncMock(
        return_value={"ok": True, "channel": {"id": "D_ASKER"}})
    a._bot_user_id = "U_BOT"
    a._running = True
    return a


def _source(user_id="U_ASKER", chat_id="C_CHAN"):
    return SessionSource(platform=Platform.SLACK, chat_id=chat_id, chat_type="group",
                         user_id=user_id)


def _event(text="do the thing", user_id="U_ASKER", **kwargs):
    return MessageEvent(text=text, source=_source(user_id), **kwargs)


def _slash(command="/queue", text="do the thing", user_id="U_ASKER"):
    return {"command": command, "text": text, "user_id": user_id,
            "channel_id": "C_CHAN", "response_url": "https://hooks.slack.com/commands/T/1/secret"}


# -- admission mark + legacy verdicts ---------------------------------------

def test_admission_marks_private_without_storing_the_url():
    adapter = _adapter()
    event = _event(raw_message=_slash())
    envelope = {}
    assert mark_private(event, envelope, adapter) is True
    assert envelope == {"private_reply": True}
    assert "secret" not in json.dumps(envelope)


def test_thor_question_is_public_at_admission_and_as_legacy_row():
    adapter = _adapter()
    event = _event(text="what is up?", raw_message=_slash("/thor", "what is up?"))
    assert mark_private(event, {}, adapter) is False
    legacy = _event(text="what is up?")  # no mark, no message id, no raw
    assert asked_privately(adapter, legacy) is False
    assert adapter.queued_text_is_private("/thor what is up?") is False


def test_legacy_command_and_scaffold_rows_stay_private():
    adapter = _adapter()
    assert asked_privately(adapter, _event(text="/status")) is True
    assert asked_privately(adapter, _event(text="[skill scaffold] do it")) is True
    # A legacy /queue row carried its question; the old version answered it
    # in the channel, so it still reads as that public question.
    assert adapter.queued_text_is_private("/queue do it") is False
    assert adapter.queued_text_is_private("do it") is False


# -- restart: ephemeral to the asker, never the channel ---------------------

@pytest.mark.asyncio
async def test_queued_private_row_after_restart_answers_ephemerally():
    adapter = _adapter()
    event = _event()
    event._private_reply = True  # restored from the envelope; no raw, no response_url
    with adapter.claim_admission_turn(event, None):
        result = await adapter.send("C_CHAN", "private answer")
    assert result.success
    adapter._app.client.chat_postEphemeral.assert_awaited_once()
    kwargs = adapter._app.client.chat_postEphemeral.await_args.kwargs
    assert kwargs["channel"] == "C_CHAN" and kwargs["user"] == "U_ASKER"
    adapter._app.client.chat_postMessage.assert_not_awaited()


@pytest.mark.asyncio
async def test_private_turn_crash_does_not_announce_to_channel():
    adapter = _adapter()
    event = _event()
    event._private_reply = True
    await adapter._notify_turn_error(event, RuntimeError("boom"))
    # The failure notice went to the asker's DM, not the channel.
    adapter._app.client.chat_postMessage.assert_awaited()
    assert adapter._app.client.chat_postMessage.await_args.kwargs["channel"] == "D_ASKER"


@pytest.mark.asyncio
async def test_no_lane_means_no_run_and_nothing_sent():
    adapter = _adapter()
    event = _event(user_id=None)
    event._private_reply = True
    assert adapter.private_reply_lane(event) is None
    with bind_later_lane(adapter, event) as may_run:
        assert may_run is False
    with adapter.claim_admission_turn(event, None):
        result = await adapter.send("C_CHAN", "must not leak")
    assert result.success is False
    adapter._app.client.chat_postMessage.assert_not_awaited()
    adapter._app.client.chat_postEphemeral.assert_not_awaited()
    # An adapter with no private lane at all fails closed the same way.
    with bind_later_lane(SimpleNamespace(), _event()) as may_run:
        assert may_run is True  # public row: nothing to protect
    private = _event()
    private._private_reply = True
    with bind_later_lane(SimpleNamespace(), private) as may_run:
        assert may_run is False


# -- audiences never share a turn -------------------------------------------

@pytest.mark.parametrize("private_first", [True, False])
def test_private_and_public_legacy_rows_never_share_a_turn(private_first):
    from gateway.platforms.base import merge_pending_message_event
    adapter = _adapter()
    private = _event(text="/status")
    public = _event(text="hello everyone", message_id="171.1")
    first, second = (private, public) if private_first else (public, private)
    pending = {"sk": first}
    merge_pending_message_event(pending, "sk", second, merge_text=True, adapter=adapter)
    assert pending["sk"] is first
    assert pending["sk"].text == first.text  # nothing folded in
    assert pending["sk"]._audience_next is second
    assert adapter._can_merge_text_debounce_events(private, public) is False


def test_notification_batch_keys_split_audiences():
    from gateway.run_notifications import GatewayNotificationsMixin as M
    base = {"session_key": "sk", "platform": "slack", "chat_type": "group",
            "chat_id": "C_CHAN", "thread_id": "", "user_id": "U_ASKER"}
    private = {**base, "private_to": "U_ASKER"}
    assert "private_to" in M._COMPLETION_BATCH_KEY_FIELDS
    assert "private_to" in M._ASYNC_GROUP_KEY_FIELDS
    assert (M._event_route_key(base, M._COMPLETION_BATCH_KEY_FIELDS)
            != M._event_route_key(private, M._COMPLETION_BATCH_KEY_FIELDS))


# -- files, stream, task card, clarify ---------------------------------------

@pytest.mark.asyncio
async def test_private_file_goes_to_asker_dm_and_no_channel_surfaces(tmp_path):
    adapter = _adapter()
    event = _event()
    event._private_reply = True
    note = tmp_path / "note.txt"
    note.write_text("secret")
    with adapter.claim_admission_turn(event, None):
        assert adapter.supports_draft_streaming() is False
        assert adapter.native_task_card_destination_supported("C_CHAN") is False
        draft = await adapter.send_draft("C_CHAN", 1, "streaming")
        assert draft.success is False
        sent = await adapter.send_document("C_CHAN", str(note))
        assert sent.success
        clarify = await adapter.send_clarify(
            "C_CHAN", "which one?", ["a", "b"], "cid1", "sk")
        assert clarify.success
    upload = adapter._app.client.files_upload_v2.await_args
    assert upload.kwargs["channel"] == "D_ASKER"
    # Clarify rode the ephemeral lane as text; no channel buttons, no post.
    adapter._app.client.chat_postEphemeral.assert_awaited()
    adapter._app.client.chat_postMessage.assert_not_awaited()


# -- late work: background process + subagent --------------------------------

def test_background_work_names_its_asker_at_launch():
    from tools.process_registry import _CHECKPOINT_FIELDS, ProcessRegistry
    from tools.terminal_tool_background import _stamp_gateway_routing
    proc = SimpleNamespace()
    env = {"THOR_SESSION_PLATFORM": "slack", "THOR_SESSION_CHAT_ID": "C_CHAN",
           "THOR_SESSION_USER_ID": "U_ASKER"}
    with bind_private_asker("U_ASKER"):
        _stamp_gateway_routing(proc, lambda k, d="": env.get(k, d))
    assert proc.watcher_private_to == "U_ASKER"
    assert "watcher_private_to" in _CHECKPOINT_FIELDS  # survives restart
    # The same launch from a public turn names nobody.
    proc2 = SimpleNamespace()
    _stamp_gateway_routing(proc2, lambda k, d="": env.get(k, d))
    assert proc2.watcher_private_to == ""


def test_subagent_completion_carries_private_to():
    from tools.async_delegation import _capture_routing_origin, completion_event
    with bind_private_asker("U_ASKER"):
        origin = _capture_routing_origin()
    assert origin.get("private_to") == "U_ASKER"
    record = {"delegation_id": "d1", "session_key": "sk", **origin}
    evt, _result, _silent = completion_event(record, {"summary": "done"}, "completed")
    assert evt["private_to"] == "U_ASKER"


@pytest.mark.asyncio
async def test_late_result_after_restart_goes_to_dm_public_next_stays_public():
    from gateway.run_notifications import _watch_notification_metadata
    adapter = _adapter()
    evt = {"type": "completion", "session_key": "agent:main:slack:group:C_CHAN",
           "parent_session_id": "s1", "private_to": "U_ASKER"}
    metadata = _watch_notification_metadata(evt, _source())
    assert metadata["private_to"] == "U_ASKER"
    # The restored result turn answers in the asker's DM.
    event = mark_private_result(_event(text="[result]", internal=True), "U_ASKER")
    with adapter.claim_admission_turn(event, None):
        assert private_asker() is None  # claim binds the lane; ingress binds the asker
        result = await adapter.send("C_CHAN", "late answer")
    assert result.success
    assert adapter._app.client.chat_postMessage.await_args.kwargs["channel"] == "D_ASKER"
    adapter._app.client.chat_postEphemeral.assert_not_awaited()
    # No mark sticks to the session: the next public message posts publicly.
    adapter._app.client.chat_postMessage.reset_mock()
    await adapter.send("C_CHAN", "public answer")
    assert adapter._app.client.chat_postMessage.await_args.kwargs["channel"] == "C_CHAN"


@pytest.mark.asyncio
async def test_watcher_notice_without_turn_follows_audience():
    adapter = _adapter()
    event = mark_private_result(_event(internal=True), "U_ASKER")
    await send_result_notice(adapter, event, "process finished")
    assert adapter._app.client.chat_postMessage.await_args.kwargs["channel"] == "D_ASKER"
    # A public notice still goes to the channel.
    adapter._app.client.chat_postMessage.reset_mock()
    await send_result_notice(adapter, _event(internal=True), "process finished")
    assert adapter._app.client.chat_postMessage.await_args.kwargs["channel"] == "C_CHAN"
