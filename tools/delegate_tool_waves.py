"""Rolling-window slot gate for one ``delegate_task`` call listing more tasks than
``delegation.max_concurrent_children`` (opt-in via ``delegation.max_tasks_per_call``).

Every child is built up front, but a child only starts once the call has a free slot, so at most
``max_concurrent_children`` of the call's children run at once across every completion unit the
call was split into (units run on their own executors, so the bound lives here, not in an
executor). A free slot goes to the lowest index among the children already waiting for one;
launch order is therefore not guaranteed to be list order, only result order is (each unit sorts
its entries by task index). A child stopped while it waits never starts.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

_POLL_S = 0.5  # re-check a waiting child's own stop and the parent's at least this often


def _stop_requested(agent: Any) -> bool:
    return agent is not None and getattr(agent, "_interrupt_requested", False) is True


class WaveGate:
    """Slots shared by every unit of one call. ``run`` returns the child's entry, or None when the
    child was stopped while queued and never started (the caller releases it and reports why)."""

    def __init__(self, limit: int) -> None:
        self.limit = max(1, limit)
        self._cond = threading.Condition()
        self._waiting: set[int] = set()
        self._running = 0

    @classmethod
    def for_call(cls, n_children: int, max_children: int) -> Optional[WaveGate]:
        """A gate only when the call lists more children than slots; else None, and the call runs
        exactly as before."""
        return cls(max_children) if n_children > max_children else None

    def _acquire(self, i: int, child: Any, parent: Any) -> bool:
        with self._cond:
            self._waiting.add(i)
            try:
                while True:
                    if _stop_requested(child) or _stop_requested(parent):
                        return False
                    if self._running < self.limit and i == min(self._waiting):
                        self._running += 1
                        return True
                    self._cond.wait(_POLL_S)
            finally:
                self._waiting.discard(i)
                self._cond.notify_all()

    def run(self, i: int, child: Any, fn: Callable[[], dict], parent: Any = None) -> Optional[dict]:
        if not self._acquire(i, child, parent):
            return None
        try:
            return fn()
        finally:
            with self._cond:
                self._running -= 1
                self._cond.notify_all()
