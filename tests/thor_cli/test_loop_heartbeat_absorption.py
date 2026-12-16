"""``/loop`` absorbs ``/heartbeat`` (Fase 1 item 1): the ``--later --forever``
form, control words acting on a saved heartbeat, and the saved-heartbeat line."""

from unittest.mock import MagicMock

from thor_cli.heartbeat import HeartbeatManager
from thor_cli.loops import (
    LoopManager,
    dispatch_loop_command,
    heartbeat_control_output,
    parse_loop_args,
)


class _Loop:
    """LoopManager over an in-memory store (no SessionDB)."""

    def __init__(self):
        self._state = None
        self._mgr = LoopManager.__new__(LoopManager)
        self._mgr.session_id = "test"
        self._mgr._state = None
        self._mgr._save = lambda: self._mgr._state

    def __getattr__(self, name):
        return getattr(self._mgr, name)


def _heartbeat(prompt="Check CI", interval=600, status="active"):
    mgr = MagicMock(spec=HeartbeatManager)
    state = MagicMock()
    state.prompt = prompt
    state.interval_seconds = interval
    state.status = status
    state.created_at = 1000.0
    state.last_fired_at = 1000.0
    state.fire_count = 3
    mgr.has_heartbeat.return_value = True
    mgr.state = state
    mgr.pause.return_value = state
    mgr.resume.return_value = state
    mgr.clear.return_value = True
    return mgr


def test_parse_loop_args_forever_later_flags():
    parsed = parse_loop_args("10m check CI --later --forever")
    assert parsed["forever"] is True and parsed["later"] is True
    assert parsed["interval_seconds"] == 600 and parsed["prompt"] == "check CI"
    assert parse_loop_args("10m check CI")["forever"] is False


def test_set_forever_drops_max_ticks_and_later_defers_first_run():
    loop = _Loop()
    state = loop.set("check CI", interval_seconds=600, forever=True, later=True)
    assert state.max_ticks == 0
    assert state.next_due_at > state.created_at
    loop2 = _Loop()
    state2 = loop2.set("check CI", interval_seconds=600)
    assert state2.max_ticks > 0
    assert state2.next_due_at == state2.created_at


def test_loop_status_shows_saved_heartbeat_as_loop():
    loop = _Loop()
    out = dispatch_loop_command(loop, "status", heartbeat=_heartbeat())
    assert "Check CI" in out["output"] and "every 10m" in out["output"]


def test_loop_pause_acts_on_saved_heartbeat_when_no_loop():
    loop = _Loop()
    out = dispatch_loop_command(loop, "pause", heartbeat=_heartbeat())
    assert "paused" in out["output"].lower()
    assert out.get("heartbeat") == "pause"


def test_heartbeat_control_output_words():
    hb = _heartbeat()
    assert "paused" in heartbeat_control_output(hb, "pause").lower()
    assert "resumed" in heartbeat_control_output(hb, "resume").lower()
    assert "stopped" in heartbeat_control_output(hb, "stop").lower()


def test_loop_set_forever_reports_no_run_limit():
    loop = _Loop()
    out = dispatch_loop_command(loop, "10m check CI --later --forever")
    assert "No run limit" in out["output"]
    assert "in 10m" in out["output"]
