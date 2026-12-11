"""The hosted member check ``admit(hosted=)`` runs inside its transaction.

Thor adaptation (sync 3a-4): the canonical check lives with the hosted-room
repositories (``persistence.sqlite.gateway.hosted_rooms``); this module only
adds the admissions-side tolerance for a store without the hosted tables,
answering False there instead of raising.
"""

from __future__ import annotations

__all__ = ["OWNER_PREFIX", "member_authorized_locked"]

OWNER_PREFIX = "gateway.hosted.owner.v1:"


def _table_exists(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def member_authorized_locked(conn, guard, *, operation: str) -> bool:
    """The hosted member check on the caller's connection; False on any mismatch."""
    if not _table_exists(conn, "hosted_rooms"):
        return False
    if guard.task is not None and not _table_exists(conn, "hosted_room_driver_tasks"):
        return False
    # Lazy: the hosted adapter imports the admissions bound store.
    from ..gateway.hosted_rooms import _member_authorized_locked

    return _member_authorized_locked(conn, guard, operation=operation)
