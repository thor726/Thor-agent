"""Rolling-window fan-out: opt-in max_tasks_per_call queues past max_concurrent_children."""
import threading
import time
from types import SimpleNamespace

from tools.delegate_tool_tasks import _normalize_task_list
from tools.delegate_tool_waves import WaveGate


def _tasks(n):
    return [{"goal": f"task number {i} do the thing"} for i in range(n)]


def test_default_refuses_longer_than_concurrent():
    _, err = _normalize_task_list(None, None, _tasks(4), None, "leaf", 3)
    assert err and "at most 3" in err


def test_opt_in_accepts_longer_and_still_caps():
    ok, err = _normalize_task_list(None, None, _tasks(5), None, "leaf", 3, 5)
    assert err is None and len(ok) == 5
    _, err = _normalize_task_list(None, None, _tasks(6), None, "leaf", 3, 5)
    assert err and "at most 5" in err and "3 run at once" in err


def test_gate_only_when_queued():
    assert WaveGate.for_call(3, 3) is None
    assert WaveGate.for_call(4, 3) is not None


def test_window_bounds_concurrency_and_runs_all():
    gate = WaveGate(2)
    lock = threading.Lock()
    state = {"now": 0, "peak": 0, "done": []}

    def work(i):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
            state["done"].append(i)
        return {"task_index": i}

    threads = [threading.Thread(target=lambda i=i: gate.run(i, SimpleNamespace(), lambda: work(i)))
               for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert state["peak"] == 2
    assert sorted(state["done"]) == list(range(6))


def test_stopped_while_queued_never_starts():
    gate = WaveGate(1)
    release = threading.Event()
    ran = []
    first = threading.Thread(target=lambda: gate.run(0, SimpleNamespace(), lambda: release.wait(5) or {}))
    first.start()
    time.sleep(0.05)
    child = SimpleNamespace(_interrupt_requested=True)
    entry = gate.run(1, child, lambda: ran.append(1) or {})
    assert entry is None and ran == []
    release.set()
    first.join(5)
