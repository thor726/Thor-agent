"""Behavior contract for the hosted-room repositories (3a-4)."""

from __future__ import annotations

import pytest

from persistence.gateway.hosted_rooms import (
    HostedRoomAttachmentRepository,
    HostedRoomDriverRepository,
    HostedRoomPeerRepository,
    HostedRoomPolicyRepository,
    HostedRoomReplicaRepository,
    HostedRoomRepository,
    HostedTaskIdentity,
)
from persistence_assembly import open_persistence, profile_scope


@pytest.fixture()
def handle(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    h = open_persistence(profile_scope(home=home), eager=True)
    yield h
    h.close()


def test_hosted_room_lifecycle(handle):
    rooms = handle.hosted_rooms
    assert isinstance(rooms, HostedRoomRepository)
    assert isinstance(handle.hosted_room_peers, HostedRoomPeerRepository)
    assert isinstance(handle.hosted_room_replicas, HostedRoomReplicaRepository)
    assert isinstance(handle.hosted_room_driver, HostedRoomDriverRepository)
    assert isinstance(handle.hosted_room_policy, HostedRoomPolicyRepository)
    assert isinstance(handle.hosted_room_attachments, HostedRoomAttachmentRepository)
    room = rooms.create_room(
        placement="shared", room_id="room-1", name="Release room",
        members=[{"profile": "ops", "handle": "ops"}],
        authority_gateway_id="gateway-a", now=10.0)
    assert room["room_id"] == "room-1"
    assert rooms.probe_hosted_room(placement="shared", room_id="room-1") is True
    state = rooms.room_state(placement="shared", room_id="room-1")
    assert state["name"] == "Release room"
    assert [r["room_id"] for r in rooms.list_rooms(placement="shared")] == ["room-1"]
    # create_room writes no event (same as the live gateway store); the
    # rename appends the first one.
    events = rooms.read_events(placement="shared", room_id="room-1")
    assert events["events"] == [] and events["latest_seq"] == 0, events
    renamed = rooms.rename_room(placement="shared", room_id="room-1",
                                event_id="evt-rename", name="Renamed", now=11.0)
    assert renamed["name"] == "Renamed"
    events = rooms.read_events(placement="shared", room_id="room-1")
    assert [e["kind"] for e in events["events"]] == ["room.renamed"], events
    assert events["latest_seq"] == 1, events


def test_hosted_driver_lease_and_task(handle):
    rooms = handle.hosted_rooms
    rooms.create_room(placement="shared", room_id="room-1", name="R",
                      members=[{"profile": "ops", "handle": "ops"}],
                      authority_gateway_id="gateway-a", now=10.0)
    driver = handle.hosted_room_driver
    lease = driver.acquire_lease(placement="shared", room_id="room-1",
                                 gateway_id="gateway-a", authority_epoch=1,
                                 process_generation="gen-1", ttl_seconds=60, now=11.0)
    assert lease.room_id == "room-1"
    identity = HostedTaskIdentity(room_id="room-1", task_id="task-1",
                                  thread_id="thread-1", turn_id="turn-1")
    task = driver.admit_task(identity, placement="shared", payload={
        "target_profile": "ops", "prompt": "hello", "source_event_seq": 1}, now=12.0)
    assert task["identity"] == identity
    assert task["status"] == "queued"
    assert driver.get_task(identity, placement="shared")["status"] == task["status"]
    assert len(driver.list_tasks(placement="shared", room_id="room-1")) == 1
    release = driver.release_lease(lease, placement="shared", now=13.0)
    assert release is not None
