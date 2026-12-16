"""The one door from application code to persistence.

``profile_scope`` resolves the profile a caller works on; ``open_persistence(scope)`` returns a handle on that profile's process-shared store; ``open_persistence_reader`` returns an owned read-only handle over one target that never creates, migrates or repairs a store. A handle's repositories act on its profile only and no verb takes a scope. Opening a handle reads no configuration and touches no file: the provider is read and the backend assembled on the handle's first use. Every handle releases its reference on ``close``; the last release of a profile's shared store releases it. ``storage_health``, ``store_exists`` and ``store_location`` answer for a profile without opening its store; ``live_stores`` lends a handle on every store the process holds open. ``open_store_admin`` and ``open_profile_repair`` open the physical admin capability, or answer ``AdminUnsupported`` on a backend without it. Only this module names a backend package: callers branch on ``capabilities``, never on a provider name.

Thor adaptation (sync 3a-2): the backend assembled here is the existing ``thor_state_registry``/``SessionDB`` store, not a replacement holder/writer — a bound handle holds exactly one registry reference, so registry refcounting, generation retirement and teardown barriers keep owning the physical lifecycle. The repository surface is the dict-shape adapter (``persistence.core.backend.SessionDictRepository`` plus, during the migration window, forwarding of ``SessionDB``'s other public verbs with their dict returns unchanged), so slice 3a-3 can migrate the 51 direct-construction sites without changing callers; typed per-domain repositories replace it in 3a-4. ``capabilities`` and ``health`` are readable without binding (they create nothing). The physical-admin doors answer ``AdminUnsupported``: Thor's admin operations still live in the ``thor_state_*``/CLI split and are not yet behind the ``StoreAdmin`` protocol, so ``physical_admin`` is honestly False.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from urllib.parse import quote

from persistence.core.admin import PHYSICAL_ADMIN, AdminUnsupported, ProfileRepairAdmin, StoreAdmin
from persistence.core.aio import AwaitableStore
from persistence.core.capabilities import PersistenceCapabilities
from persistence.core.context import ProfileScope
from persistence.core.health import StorageHealth, StorageProbe, StorageState

__all__ = [
    "Persistence",
    "close_all_stores",
    "close_stores_under",
    "live_stores",
    "open_persistence",
    "open_persistence_reader",
    "open_profile_repair",
    "open_store_admin",
    "profile_scope",
    "repository_for",
    "storage_health",
    "store_exists",
    "store_home_key",
    "store_location",
    "store_owner_name",
    "transcript_write_patience_s",
]

_KNOWN_PROVIDERS = ("sqlite",)

# Declared honestly for the registry/SessionDB backend: cross-process WAL
# store whose committed writes survive close/reopen. The typed-contract
# floors (claims, fences, admissions, physical admin)
# are not declared until the repository/admin slices implement them.
_CAPABILITIES = PersistenceCapabilities(
    full_text_search=True,
    substring_search=True,
    transactional_claims=True,
    cross_process=True,
    remote=False,
    reopen_durability=True,
    authority_fences=True,
    durable_admissions=True,
    receipted_writes=True,
    physical_admin=False,
)

# Handle attributes that bind the store (everything else public forwards to
# the bound store's dict-shape surface during the migration window).
_DECLARED = frozenset({"admissions", "aio", "bindings", "coordination", "hosted_room_attachments", "hosted_room_driver", "hosted_room_peers",
    "hosted_room_policy", "hosted_room_replicas", "hosted_rooms", "routing", "runtime", "executor", "lineage", "maintenance", "messages", "worker_executions", "ready", "search", "session_db", "sessions", "profile_identity", "state_meta", "usage", "usage_analytics"})


_REPOSITORY_ADAPTERS = {
    "sessions": ("persistence.sqlite.conversation.sessions", "SQLiteSessionRepository"),
    "messages": ("persistence.sqlite.conversation.messages", "SQLiteMessageRepository"),
    "lineage": ("persistence.sqlite.conversation.lineage", "SQLiteLineageRepository"),
    "search": ("persistence.sqlite.conversation.search", "SQLiteSessionSearch"),
    "usage": ("persistence.sqlite.conversation.usage", "SQLiteUsageRepository"),
    "usage_analytics": ("persistence.sqlite.conversation.usage_analytics", "SQLiteUsageAnalytics"),
    "state_meta": ("persistence.sqlite.housekeeping.state_meta", "SQLiteStateMetaRepository"),
    "maintenance": ("persistence.sqlite.housekeeping.maintenance", "SQLiteSessionMaintenance"),
    "profile_identity": ("persistence.sqlite.housekeeping.profile_identity", "SQLiteProfileIdentityRepository"),
}


def repository_for(store: Any, domain: str) -> Any:
    """The typed ``domain`` repository for a handle or an injected raw store.

    Live callers that already hold a ``Persistence`` handle use its declared
    repository; callers injected with the raw store (tests, holder-owned
    surfaces) get the same typed repository bound to that store, so neither
    needs the ``session_db`` escape hatch to reach a typed verb. The raw
    store itself is never returned."""
    if isinstance(store, Persistence):
        if domain not in _REPOSITORY_ADAPTERS:
            raise ValueError(f"unknown persistence domain {domain!r}")
        return getattr(store, domain)
    module_name, class_name = _REPOSITORY_ADAPTERS[domain]
    import importlib

    adapter = getattr(importlib.import_module(module_name), class_name)
    try:
        return adapter(lambda: store, store_path=getattr(store, "db_path", None))
    except TypeError:
        return adapter(lambda: store)


def transcript_write_patience_s() -> float:
    """The store's own transcript-writer lock patience, in seconds: the longest legitimate server-side answer time for a persisted write.

    Application code issuing a request whose server-side handling includes such a write must derive its reply deadline from this value, never hardcode one, or the client deadline can silently fall below the store's own budget and book a successful commit as failed."""
    from persistence.sqlite.state.session_db import SessionDB

    return SessionDB._TRANSCRIPT_WRITE_PATIENCE_S


class _DictShapeRepository:
    """The dict-shape adapter over a bound store: public ``SessionDB`` verbs, dict returns unchanged.

    Lookup binds the store and refuses after its handle closed, so a repository taken before ``close`` cannot outlive it.
    """

    def __init__(self, store: _ThorStore) -> None:
        self._store = store

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._store._require_db(), name)


class _RegistryStorageHealth:
    """``StorageHealth`` over the registry latch and a read-only file probe, bound to one ``state.db``.

    Neither method opens the store through the registry, creates, migrates or repairs it: the latch reads the live generations' corruption flag, the probe is one ``mode=ro`` read.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    def storage_state(self) -> StorageState:
        from persistence.sqlite.state import registry

        try:
            resolved = self._path.resolve()
        except OSError:
            resolved = self._path
        for db in registry.live_shared_session_dbs():
            db_path = getattr(db, "db_path", None)
            if db_path is not None and Path(db_path).resolve() == resolved and getattr(db, "_db_corrupt", False):
                return StorageState.CORRUPT
        return StorageState.OK

    def probe(self) -> StorageProbe:
        if self.storage_state() is StorageState.CORRUPT:
            return StorageProbe(status="degraded", detail="corrupt")
        if not self._path.exists():
            return StorageProbe(status="ok", detail="not initialized")
        try:
            if self._path.stat().st_size == 0:
                return StorageProbe(status="degraded", detail="corrupt")
            conn = sqlite3.connect(f"file:{quote(str(self._path))}?mode=ro", uri=True, timeout=1.0)
            try:
                conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
            finally:
                conn.close()
        except sqlite3.DatabaseError:
            return StorageProbe(status="degraded", detail="corrupt")
        except Exception as exc:  # health: allow BLE001 -- probe reports, never raises
            return StorageProbe(status="degraded", detail=type(exc).__name__)
        return StorageProbe(status="ok", detail=None)


class _ThorStore:
    """One bound store: a ``SessionDB`` held by exactly one registry reference (shared) or owned outright (reader)."""

    def __init__(self, scope: ProfileScope, *, read_only: bool, store_path: Path,
                 acquire: Optional[Callable[[], Any]] = None, db: Any = None,
                 release: Callable[[Any], None]) -> None:
        self.scope = scope
        self.read_only = read_only
        self.capabilities = _CAPABILITIES
        self.health = _RegistryStorageHealth(store_path)
        self._store_path = store_path
        self._acquire = acquire
        self._db = db
        self._release: Optional[Callable[[Any], None]] = release
        self._executor: Optional[ThreadPoolExecutor] = None
        self._aio: Optional[AwaitableStore] = None
        self._lock = threading.Lock()

    def _require_db(self) -> Any:
        """The bound ``SessionDB``, acquired now if this is the first use; raises after ``close``."""
        with self._lock:
            if self._release is None:
                raise RuntimeError("persistence handle used after close")
            if self._db is None:
                assert self._acquire is not None
                self._db = self._acquire()
            return self._db

    @property
    def session_db(self) -> Any:
        """The bound ``SessionDB`` (migration-window escape hatch; see ``persistence.core.backend``)."""
        return self._require_db()

    @property
    def sessions(self) -> Any:
        """The typed ``SessionRepository`` over the bound store (sync 3a-4)."""
        from persistence.sqlite.conversation.sessions import SQLiteSessionRepository

        return SQLiteSessionRepository(self._require_db, store_path=self._store_path)

    @property
    def messages(self) -> Any:
        from persistence.sqlite.conversation.messages import SQLiteMessageRepository

        return SQLiteMessageRepository(self._require_db)

    @property
    def lineage(self) -> Any:
        from persistence.sqlite.conversation.lineage import SQLiteLineageRepository

        return SQLiteLineageRepository(self._require_db)

    @property
    def state_meta(self) -> Any:
        """The typed ``StateMetaRepository`` over the bound store (sync 3a-4)."""
        from persistence.sqlite.housekeeping.state_meta import SQLiteStateMetaRepository

        return SQLiteStateMetaRepository(self._require_db)

    @property
    def search(self) -> Any:
        """The typed ``SessionSearch`` over the bound store (sync 3a-4)."""
        from persistence.sqlite.conversation.search import SQLiteSessionSearch

        return SQLiteSessionSearch(self._require_db)

    @property
    def usage(self) -> Any:
        """The typed ``UsageRepository`` over the bound store (sync 3a-4)."""
        from persistence.sqlite.conversation.usage import SQLiteUsageRepository

        return SQLiteUsageRepository(self._require_db)

    @property
    def usage_analytics(self) -> Any:
        """The typed ``UsageAnalytics`` over the bound store (sync 3a-4)."""
        from persistence.sqlite.conversation.usage_analytics import SQLiteUsageAnalytics

        return SQLiteUsageAnalytics(self._require_db)

    @property
    def profile_identity(self) -> Any:
        """The typed ``ProfileIdentityRepository`` over the bound store (sync 3a-4)."""
        from persistence.sqlite.housekeeping.profile_identity import SQLiteProfileIdentityRepository

        return SQLiteProfileIdentityRepository(self._require_db)

    @property
    def maintenance(self) -> Any:
        from persistence.sqlite.housekeeping.maintenance import SQLiteSessionMaintenance

        return SQLiteSessionMaintenance(self._require_db)

    @property
    def worker_executions(self) -> Any:
        from persistence.sqlite.workers.executions import SQLiteWorkerExecutionRepository

        return SQLiteWorkerExecutionRepository(self._require_db)

    @property
    def admissions(self) -> Any:
        from persistence.sqlite.authority.admissions import SQLiteAdmissionRepository

        return SQLiteAdmissionRepository(self._require_db)

    @property
    def bindings(self) -> Any:
        from persistence.sqlite.authority.bindings import SQLiteSessionBindingRepository

        return SQLiteSessionBindingRepository(self._require_db)

    @property
    def runtime(self) -> Any:
        from persistence.sqlite.authority.runtime import SQLiteSessionRuntimeRepository

        return SQLiteSessionRuntimeRepository(self._require_db, store_path=self._store_path)

    @property
    def coordination(self) -> Any:
        from persistence.sqlite.authority.coordination import SQLiteCoordinationRepository

        return SQLiteCoordinationRepository(self._require_db, store_path=self._store_path)

    @property
    def routing(self) -> Any:
        from persistence.sqlite.gateway.routing import SQLiteRoutingRepository

        return SQLiteRoutingRepository(self._require_db, store_path=self._store_path)

    @property
    def hosted_rooms(self) -> Any:
        from persistence.sqlite.gateway.hosted_rooms import SQLiteHostedRoomRepository

        return SQLiteHostedRoomRepository(self._require_db, store_path=self._store_path)

    @property
    def hosted_room_peers(self) -> Any:
        from persistence.sqlite.gateway.hosted_room_peers import SQLiteHostedRoomPeerRepository

        return SQLiteHostedRoomPeerRepository(self._require_db, store_path=self._store_path)

    @property
    def hosted_room_replicas(self) -> Any:
        from persistence.sqlite.gateway.hosted_room_replicas import SQLiteHostedRoomReplicaRepository

        return SQLiteHostedRoomReplicaRepository(self._require_db, store_path=self._store_path)

    @property
    def hosted_room_driver(self) -> Any:
        from persistence.sqlite.gateway.hosted_room_driver import SQLiteHostedRoomDriverRepository

        return SQLiteHostedRoomDriverRepository(self._require_db, store_path=self._store_path)

    @property
    def hosted_room_policy(self) -> Any:
        from persistence.sqlite.gateway.hosted_room_policy import SQLiteHostedRoomPolicyRepository

        return SQLiteHostedRoomPolicyRepository(self._require_db, store_path=self._store_path)

    @property
    def hosted_room_attachments(self) -> Any:
        from persistence.sqlite.gateway.hosted_room_attachments import SQLiteHostedRoomAttachmentRepository

        return SQLiteHostedRoomAttachmentRepository(self._require_db, store_path=self._store_path)

    @property
    def aio(self) -> AwaitableStore:
        if self._aio is None:
            self._aio = AwaitableStore(self)
        return self._aio

    @property
    def executor(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._release is None:
                raise RuntimeError("persistence handle used after close")
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="thor-persistence")
            return self._executor

    def ready(self) -> None:
        self._require_db()

    def serves_same_store(self, other: Any) -> bool:
        return self._require_db() is other._require_db()

    def close(self) -> None:
        with self._lock:
            release, self._release = self._release, None
            db, self._db = self._db, None
            executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=False)
        if release is not None and db is not None:
            release(db)

    def __getattr__(self, name: str) -> Any:
        # Migration-window forwarding: SessionDB's public dict-shape verbs.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._require_db(), name)


class _RegistryBackend:
    """The assembled backend: ``thor_state_registry`` for shared stores, owned read-only ``SessionDB`` for readers."""

    capabilities = _CAPABILITIES

    def __init__(self, provider: str) -> None:
        self._provider = provider
        self._closed = False

    def open(self, scope: ProfileScope, *, read_only: bool = False, store_path: Optional[Path] = None) -> _ThorStore:
        if self._closed:
            raise RuntimeError("persistence backend used after close")
        path = store_path if store_path is not None else _state_db(scope)
        if read_only:
            def acquire() -> Any:
                from persistence.sqlite.state.session_db import SessionDB

                return SessionDB(db_path=path, read_only=True)

            return _ThorStore(scope, read_only=True, store_path=path, acquire=acquire,
                              release=lambda db: db.close())

        def acquire_shared() -> Any:
            from persistence.sqlite.state import registry

            return registry.acquire(path)

        def release_shared(db: Any) -> None:
            from persistence.sqlite.state import registry

            registry.release(db)

        return _ThorStore(scope, read_only=False, store_path=path, acquire=acquire_shared,
                          release=release_shared)

    def open_store_admin(self, target: ProfileScope | Path, *, read_only: bool = True) -> StoreAdmin | AdminUnsupported:
        return AdminUnsupported(PHYSICAL_ADMIN, self._provider)

    def open_profile_repair(self, scope: ProfileScope, *, read_only: bool) -> ProfileRepairAdmin | AdminUnsupported:
        return AdminUnsupported(PHYSICAL_ADMIN, self._provider)

    def close(self) -> None:
        self._closed = True


class Persistence:
    """A caller's handle on one profile's store. ``scope``, ``read_only``, ``capabilities`` and ``health`` are known at open and bind nothing; ``aio``, ``ready``, ``sessions``, ``session_db`` and every forwarded dict-shape verb bind the store on first access. ``close`` releases this handle's reference once; any of them read after it raises. A name the store does not declare raises ``AttributeError``, open or closed."""

    def __init__(self, scope: ProfileScope, *, read_only: bool, bind: Callable[[], _ThorStore]) -> None:
        self.scope = scope
        self.read_only = read_only
        self.capabilities = _CAPABILITIES
        self.health: StorageHealth = _RegistryStorageHealth(_state_db(scope))
        self._bind = bind
        self._store: Optional[_ThorStore] = None
        self._known_verbs: frozenset = frozenset()
        self._closed = False
        self._lock = threading.Lock()

    def _bound_store(self) -> _ThorStore:
        with self._lock:
            if self._closed:
                raise RuntimeError("persistence handle used after close")
            if self._store is None:
                self._store = self._bind()
            return self._store

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if self.__dict__.get("_closed"):
            known = name in _DECLARED or name in self.__dict__.get("_known_verbs", ())
            if not known:
                raise AttributeError(name)
            raise RuntimeError("persistence handle used after close")
        return getattr(self._bound_store(), name)

    def ready(self) -> None:
        """Bind and open the store now, raising its typed error at acquisition."""
        self._bound_store().ready()

    def serves_same_store(self, other: Persistence) -> bool:
        """Whether the two handles are bound to the same store generation."""
        return self._bound_store().serves_same_store(other._bound_store())

    def close(self) -> None:
        with self._lock:
            self._closed = True
            store = self._store
            if store is not None and store._db is not None:
                self._known_verbs = frozenset(
                    n for n in dir(store._db) if not n.startswith("_"))
        if store is not None:
            store.close()

    def __enter__(self) -> Persistence:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def profile_scope(profile: Optional[str] = None, *, home: Optional[Path] = None) -> ProfileScope:
    """The scope a target names: an explicit ``home`` first, then a named profile under the default root, then the current home. Only a named profile's own home carries its name; any other target is its own root, labelled ``default``."""
    from thor_constants import get_default_thor_root, get_thor_home, named_profile_home, profile_name_for_home

    if home is not None:
        target = Path(home)
    elif profile is not None and profile != "default":
        target = get_default_thor_root() / "profiles" / profile
    elif profile == "default":
        target = get_default_thor_root()
    else:
        target = get_thor_home()
    canonical = target.expanduser().resolve(strict=False)
    name = profile_name_for_home(canonical)
    if name is not None and name != "default" and (named_profile_home(canonical) or canonical) == canonical:
        return ProfileScope(profile_dir=canonical, name=name)
    return ProfileScope(profile_dir=canonical, name="default")


def store_owner_name(profile_dir: Path) -> Optional[str]:
    """The profile owning the store in ``profile_dir``: ``default`` for the default root, the profile's name for a folder directly under ``<root>/profiles`` with a valid profile name, else None. Never raises: a failure logs at debug and answers None."""
    try:
        from thor_constants import get_default_thor_root

        root = get_default_thor_root().resolve()
        folder = Path(profile_dir).resolve()
        if folder == root:
            return "default"
        if folder.parent == root / "profiles" and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", folder.name):
            return folder.name
    except Exception:  # health: allow BLE001 -- an underivable owner is None, never a fabricated one
        logging.getLogger(__name__).debug("own-profile derivation failed", exc_info=True)
    return None


def _provider_for_home(home: Path) -> str:
    """The configured ``persistence.provider`` for ``home``: the process config for the current home, the target's own ``config.yaml`` for another one. An absent section or file means ``sqlite``."""
    from thor_constants import get_thor_home, thor_home_key

    section: Any = None
    if thor_home_key(home) == thor_home_key(get_thor_home()):
        from thor_cli.config import load_config_readonly

        section = load_config_readonly().get("persistence")
    else:
        from utils import load_yaml_file_readonly

        try:
            loaded = load_yaml_file_readonly(home / "config.yaml")
        except Exception:  # health: allow BLE001 -- an unreadable or missing foreign config means the default
            loaded = None
        if isinstance(loaded, dict):
            section = loaded.get("persistence")
    provider = "sqlite"
    if isinstance(section, dict) and section.get("provider"):
        provider = str(section["provider"])
    if provider not in _KNOWN_PROVIDERS:
        raise ValueError(
            f"unknown persistence provider {provider!r} for {home} (known: {', '.join(_KNOWN_PROVIDERS)})"
        )
    return provider


def _assemble(provider: str) -> _RegistryBackend:
    """The one provider branch."""
    if provider == "sqlite":
        return _RegistryBackend(provider)
    raise ValueError(f"unknown persistence provider {provider!r}")


def _state_db(scope: ProfileScope) -> Path:
    return Path(scope.thor_home_key) / "state.db"


def open_persistence(scope: ProfileScope, *, eager: bool = False) -> Persistence:
    """A handle on ``scope``'s process-shared store.

    Every bound handle holds one ``thor_state_registry`` reference on the profile's single shared ``SessionDB`` generation. The first use of a handle reads the configured provider and assembles the backend, raising ``ValueError`` for an unknown provider before any store is created. With ``eager`` that use and the store's open happen here, so an unopenable store raises its typed error at acquisition."""
    def bind() -> _ThorStore:
        return _assemble(_provider_for_home(scope.profile_dir)).open(scope)

    persistence = Persistence(scope, read_only=False, bind=bind)
    if eager:
        try:
            persistence.ready()
        except BaseException:
            persistence.close()
            raise
    return persistence


@contextmanager
def open_persistence_reader(target: str | Path) -> Iterator[Persistence]:
    """An owned, read-only handle over one target, closed on exit or by its ``close``.

    ``target`` is a profile name, a Thor home directory, or a database file (a ``state.db`` path or any existing file). The store must exist: a reader never creates, migrates or repairs it. The handle's first use reads the configured provider and assembles its backend; closing the handle closes the owned read-only store."""
    path = target if isinstance(target, Path) and (target.name == "state.db" or target.is_file()) else None
    if isinstance(target, Path):
        scope = profile_scope(home=path.parent if path is not None else target)
    else:
        scope = profile_scope(target)
    store = path.expanduser().resolve(strict=False) if path is not None else _state_db(scope)

    def bind() -> _ThorStore:
        return _assemble(_provider_for_home(scope.profile_dir)).open(
            scope, read_only=True, store_path=store)

    with Persistence(scope, read_only=True, bind=bind) as handle:
        # A reader over a file target reports health for that file, not the profile default.
        handle.health = _RegistryStorageHealth(store)
        yield handle


def open_store_admin(target: ProfileScope | Path, *, read_only: bool = True,
                     provider: Optional[str] = None) -> StoreAdmin | AdminUnsupported:
    """An admin handle bound to ``target``, a profile's store or one database file with no live store behind it; ``AdminUnsupported`` when the backend has no physical admin capability. A profile's store uses that profile's configured provider. A file target reads no configuration of the folder it lies in: it uses ``provider`` when the caller passes one, else the provider configured for the current home; an unknown provider raises ``ValueError``."""
    if isinstance(target, ProfileScope):
        provider = _provider_for_home(target.profile_dir)
    elif provider is None:
        from thor_constants import get_thor_home

        provider = _provider_for_home(get_thor_home())
    return _assemble(provider).open_store_admin(target, read_only=read_only)


def open_profile_repair(scope: ProfileScope, *, read_only: bool) -> ProfileRepairAdmin | AdminUnsupported:
    """The crossed-profile repair handle bound to ``scope``'s store; ``AdminUnsupported`` when the configured backend has no physical admin capability."""
    return _assemble(_provider_for_home(scope.profile_dir)).open_profile_repair(scope, read_only=read_only)


def store_home_key(store: Any) -> Optional[str]:
    """Which profile's store *store* (a Persistence handle or SessionDB) writes, or None."""
    if isinstance(store, Persistence):
        return store.scope.thor_home_key
    path = getattr(store, "db_path", None)
    if path is None:
        return None
    from thor_constants import thor_home_key

    return thor_home_key(Path(path).parent)


def store_location(scope: ProfileScope) -> Optional[Path]:
    """The file that holds ``scope``'s store under the configured provider, or ``None`` for a provider without one."""
    return _state_db(scope)


def storage_health(scope: ProfileScope) -> StorageHealth:
    """The health latch and readiness probe of ``scope``'s store, answered without opening it."""
    return _RegistryStorageHealth(_state_db(scope))


def store_exists(scope: ProfileScope) -> bool:
    """Whether ``scope`` has a store yet, answered by its readiness probe without opening, creating or migrating it."""
    return storage_health(scope).probe().detail != "not initialized"


@contextmanager
def live_stores() -> Iterator[list[Persistence]]:
    """A handle on every store this process holds open, for in-process maintenance such as the deferred search-index retry. Each store stays open for the block even when its last owner releases it meanwhile; a handle acts on the store as it is held and never opens it again. The handles close when the block exits."""
    from persistence.sqlite.state import registry

    handles: list[Persistence] = []
    try:
        for db in registry.live_shared_session_dbs():
            # Pin one registry reference per live generation for the block.
            pinned = registry.acquire(Path(db.db_path))
            scope = profile_scope(home=Path(pinned.db_path).parent)

            def bind(pinned: Any = pinned, scope: ProfileScope = scope) -> _ThorStore:
                return _ThorStore(scope, read_only=False, store_path=Path(pinned.db_path),
                                  db=pinned, release=registry.release)

            handle = Persistence(scope, read_only=False, bind=bind)
            handle.ready()  # bind now so the pin is owned by the handle, not leaked
            handles.append(handle)
        yield handles
    finally:
        for handle in handles:
            handle.close()


def close_stores_under(directory: str | Path) -> int:
    """Force-close every store this process holds under ``directory`` (profile delete); returns how many closed. A backend that held one acquires it again on its next touch."""
    from persistence.sqlite.state import registry

    return registry.close_all_under(directory)


def close_all_stores() -> int:
    """Close every store this process holds, regardless of references (gateway shutdown); returns how many closed."""
    from persistence.sqlite.state import registry

    return registry.close_all()
