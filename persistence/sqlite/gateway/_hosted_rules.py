"""Hosted-room rules the Thor gateway keeps private or inline, named for the repositories.

``normalize_task_payload`` and ``room_grant_scope_key`` are the gateway's own
``_task_payload`` / ``_room_grant_scope_key`` bodies under the contract's names;
``context_from_payload`` / ``retry_fields`` are the settings-record projections
``gateway.hosted_room_context`` applies inline; ``check_member_edit`` is the
roster-edit refusal rule, raising the contract's membership errors.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from itertools import chain
from typing import Any

from gateway.hosted_room_context import _EMPTY_CONTEXT
from gateway.hosted_room_driver import _task_payload as normalize_task_payload
from gateway.hosted_rooms import _room_grant_scope_key as room_grant_scope_key
from persistence.gateway.hosted_rooms import (
    RoomMembershipIdentityError,
    RoomMembershipLeadError,
    RoomMembershipPeerError,
)

__all__ = [
    "check_member_edit",
    "context_from_payload",
    "normalize_task_payload",
    "retry_fields",
    "room_grant_scope_key",
]


def context_from_payload(payload: Mapping[str, Any] | None) -> dict[str, str]:
    """The settings record of a stored settings payload; None (a room with no settings event) is the empty one."""
    if payload is None:
        return dict(_EMPTY_CONTEXT)
    return {key: str(payload.get(key) or default) for key, default in _EMPTY_CONTEXT.items()}


def retry_fields(context: Mapping[str, str], original: Mapping[str, Any]) -> dict[str, str]:
    """``context`` in the schema of ``original``, the first event of a retried save: one saved before routing
    existed has only purpose and notes, so a field still at its default is left out rather than read as a
    different save."""
    return {key: value for key, value in context.items() if key in original or value != _EMPTY_CONTEXT[key]}


def _kept_seat_gains_local_target(old: Mapping[str, Any], member: Mapping[str, Any]) -> bool:
    """An older seat stored without a target may only gain its own local target, never a peer's."""
    return old.get("target") in (None, {}) and {**old, "target": {"kind": "local", "profile": old["profile"]}} == member


def check_member_edit(members: list[dict[str, Any]], previous: list[dict[str, Any]],
                      former_rosters: Iterable[list[dict[str, Any]]], context: Mapping[str, str]) -> None:
    """Refuse a roster edit that changes a kept seat, adds or drops a peer seat, gives a former
    member's handle or id to a different Bot, or removes the lead. ``former_rosters`` is each
    earlier ``room.members_changed`` event's ``previous_members``."""
    proposed = {member["member_id"].casefold(): member for member in members}
    retained = {member["member_id"].casefold(): member for member in previous}
    for member_id, member in proposed.items():
        old = retained.get(member_id)
        if old == member:
            continue
        if (member.get("target") or {}).get("kind") == "peer" and (
                old is None or (old.get("target") or {}).get("kind") != "peer"):
            raise RoomMembershipPeerError("Adding a Bot from another gateway is only available when creating a room.")
        if old is not None and not _kept_seat_gains_local_target(old, member):
            raise RoomMembershipIdentityError("Existing member identities must be kept unchanged.")
    if any((member.get("target") or {}).get("kind") == "peer" and member_id not in proposed
           for member_id, member in retained.items()):
        raise RoomMembershipPeerError("A Bot from another gateway cannot be removed from this room yet.")
    added = {key: member for key, member in proposed.items() if key not in retained}
    added_handles = {member["handle"].casefold(): member["member_id"] for member in added.values()}
    for old in chain(previous, *former_rosters) if added else ():
        owner = added_handles.get(old["handle"].casefold())
        if owner is not None and owner != old["member_id"]:
            raise RoomMembershipIdentityError("A former member's handle cannot be reused for a different Bot.")
        if (member := added.get(old["member_id"].casefold())) is not None and (
                old["member_id"] != member["member_id"] or old["profile"] != member["profile"]
                or (old.get("target") and old["target"] != member.get("target")) or old["handle"] != member["handle"]):
            raise RoomMembershipIdentityError("A former member's identity cannot be reused for a different Bot.")
    if context["routing"] == "lead" and context["lead_member_id"] not in {member["member_id"] for member in members}:
        raise RoomMembershipLeadError("Change the room's lead before removing it.")
