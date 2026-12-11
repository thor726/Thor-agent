"""The hosted member check ``admit(hosted=)`` runs inside its transaction.

Thor adaptation (sync 3a-4): the check reads the caller's ``state.db`` connection (owner stamp in ``state_meta``, the room row and, for a task guard, the driver task row) and answers False on any mismatch, including a store without the hosted tables. The gateway slice ports the hosted-room repositories that write those rows.
"""

from __future__ import annotations

import json

__all__ = ["OWNER_PREFIX", "member_authorized_locked"]

OWNER_PREFIX = "gateway.hosted.owner.v1:"


def _table_exists(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def member_authorized_locked(conn, guard, *, operation: str) -> bool:
    """The hosted member check on the caller's connection; False on any mismatch."""
    owned = conn.execute("SELECT value FROM state_meta WHERE key=?", (OWNER_PREFIX + guard.room_id,)).fetchone()
    if owned is None or owned[0] != guard.owner:
        return False
    if not _table_exists(conn, "hosted_rooms"):
        return False
    stored = conn.execute("SELECT * FROM hosted_rooms WHERE room_id=?", (guard.room_id,)).fetchone()
    if stored is None or stored["disbanded_at"] is not None:
        return False
    if (stored["authority_gateway_id"], stored["authority_epoch"]) != (guard.gateway_id, guard.authority_epoch):
        return False
    members = json.loads(stored["members_json"])
    if not any(m.get("member_id") == guard.member_id and m.get("profile") == guard.profile
               and (m.get("target") is None or (isinstance(m.get("target"), dict)
                    and m["target"].get("kind", "local") == "local")) for m in members):
        return False
    if not guard.home_current:
        return False
    if guard.task is not None:
        if not _table_exists(conn, "hosted_room_driver_tasks"):
            return False
        task = conn.execute("SELECT * FROM hosted_room_driver_tasks WHERE room_id=? AND task_id=?",
                            (guard.room_id, guard.task.task_id)).fetchone()
        if task is None:
            return False
        payload = json.loads(task["payload_json"]) if "payload_json" in task.keys() else {}
        return (task["execution_generation"] == guard.generation
                and payload.get("target_profile", guard.profile) == guard.profile
                and payload.get("target_member_id", guard.member_id) == guard.member_id
                and task["status"] in ({"running"} if operation in {"submit", "execute"} else {"running", "stopping"}))
    return True
