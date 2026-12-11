"""What a backend presents to the assembly.

A backend is assembled over the stores it serves and opens one store handle per profile through ``PersistenceBackend.open(scope)``. The handle carries the backend's declared capabilities, the awaitable view ``aio``, the health probe, and one named repository attribute per capability the Thor store implements so far; no verb takes a scope. The admin doors answer the physical admin capability, or ``AdminUnsupported`` on a backend without it.

Thor divergence (sync 3a-2, updated 3a-4): upstream declares one typed repository protocol per domain (sessions, messages, lineage, search, usage, authority, gateway, workers, housekeeping). Thor's live store is still ``SessionDB`` over the ``thor_state_*`` split; typed per-domain protocols land in slice 3a-4, replacing the dict-shape surface domain by domain (sessions, messages, lineage, search, usage, state_meta, profile_identity, maintenance, workers, admissions, bindings, runtime and coordination have landed). ``SessionDictRepository`` remains declared for the handle's forwarding surface during the migration window. ``session_db`` is the documented escape hatch to the bound ``SessionDB`` for the same window, not part of the long-term contract.
"""

from __future__ import annotations

from concurrent.futures import Executor
from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable

from .admin import AdminUnsupported, ProfileRepairAdmin, StoreAdmin
from .aio import AwaitableStore
from .capabilities import PersistenceCapabilities
from .context import ProfileScope
from .health import StorageHealth
from ..authority.admissions import AdmissionRepository
from ..authority.bindings import SessionBindingRepository
from ..authority.coordination import CoordinationRepository
from ..gateway.hosted_rooms import (
    HostedRoomAttachmentRepository,
    HostedRoomDriverRepository,
    HostedRoomPeerRepository,
    HostedRoomPolicyRepository,
    HostedRoomReplicaRepository,
    HostedRoomRepository,
)
from ..gateway.routing import RoutingRepository
from ..authority.runtime import SessionRuntimeRepository
from ..conversation.messages import MessageRepository
from ..conversation.lineage import LineageRepository
from ..conversation.search import SessionSearch
from ..conversation.sessions import SessionRepository
from ..conversation.usage import UsageAnalytics, UsageRepository
from ..housekeeping.maintenance import SessionMaintenance
from ..housekeeping.profile_identity import ProfileIdentityRepository
from ..housekeeping.state_meta import StateMetaRepository
from ..workers.executions import WorkerExecutionRepository

__all__ = ["PersistenceBackend", "PersistenceStore", "SessionDictRepository"]


@runtime_checkable
class SessionDictRepository(Protocol):
    """The dict-shape session surface: rows are plain dicts, exactly as ``SessionDB`` returns them today.

    Only the verbs named here are contract; the assembly's adapter forwards the rest of ``SessionDB``'s public surface during the migration window (slices 3a-3/3a-4), but callers should treat unnamed verbs as uncontracted.
    """

    def create_session(self, session_id: str, source: str, **kwargs: Any) -> str:
        """Create a session row and return its id."""
        ...

    def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
        """One session row as a dict, or ``None`` when absent."""
        ...

    def list_sessions_rich(self, **kwargs: Any) -> list[dict[str, Any]]:
        """Session rows as dicts, richest listing first."""
        ...

    def search_sessions(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        """Sessions matching ``query``, as dicts."""
        ...

    def end_session(self, session_id: str, end_reason: str) -> None:
        """Mark a session ended with ``end_reason``."""
        ...

    def delete_session(self, session_id: str) -> bool:
        """Delete a session and its messages; whether a row went."""
        ...


@runtime_checkable
class PersistenceStore(Protocol):
    """One store handle bound to one profile: its repositories as named attributes beside these facts."""

    scope: ProfileScope
    read_only: bool
    capabilities: PersistenceCapabilities
    aio: AwaitableStore
    health: StorageHealth
    sessions: SessionRepository
    messages: MessageRepository
    lineage: LineageRepository
    state_meta: StateMetaRepository
    profile_identity: ProfileIdentityRepository
    maintenance: SessionMaintenance
    worker_executions: WorkerExecutionRepository
    admissions: AdmissionRepository
    bindings: SessionBindingRepository
    coordination: CoordinationRepository
    routing: RoutingRepository
    hosted_rooms: HostedRoomRepository
    hosted_room_peers: HostedRoomPeerRepository
    hosted_room_replicas: HostedRoomReplicaRepository
    hosted_room_driver: HostedRoomDriverRepository
    hosted_room_policy: HostedRoomPolicyRepository
    hosted_room_attachments: HostedRoomAttachmentRepository
    runtime: SessionRuntimeRepository
    search: SessionSearch
    usage: UsageRepository
    usage_analytics: UsageAnalytics
    session_db: Any
    executor: Executor

    def ready(self) -> None:
        """Open the store now, raising its typed error here instead of on first verb."""
        ...

    def serves_same_store(self, other: PersistenceStore) -> bool:
        """Whether ``other`` serves the same store as this handle, the same generation of it included: a write through either is read through the other. False for another profile's store, and once the store was replaced under one of the two handles (the older one stays on the generation it held)."""
        ...

    def close(self) -> None:
        """Release this handle's reference once; further use raises."""
        ...


@runtime_checkable
class PersistenceBackend(Protocol):
    """One assembled backend over the stores it serves."""

    capabilities: PersistenceCapabilities

    def open(self, scope: ProfileScope) -> PersistenceStore:
        """The store handle bound to ``scope``; opening touches no store, and every repository of the handle acts on that profile only."""
        ...

    def open_store_admin(self, target: ProfileScope | Path, *, read_only: bool = True) -> StoreAdmin | AdminUnsupported:
        """A ``StoreAdmin`` bound to ``target`` when the backend declares ``physical_admin``, else ``AdminUnsupported``."""
        ...

    def open_profile_repair(self, scope: ProfileScope, *, read_only: bool) -> ProfileRepairAdmin | AdminUnsupported:
        """A ``ProfileRepairAdmin`` bound to ``scope`` when the backend declares ``physical_admin``, else ``AdminUnsupported``."""
        ...

    def close(self) -> None:
        """Release everything the backend holds and refuse further use."""
        ...
