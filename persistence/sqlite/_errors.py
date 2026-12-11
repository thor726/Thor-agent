"""The live store's failures raised as the contract's error family.

Thor adaptation (sync 3a-4): upstream splits this between
``persistence/sqlite/_backend.py`` (``translated``) and
``persistence/sqlite/conversation/_errors.py`` (``refusals``). Thor's store
errors live in ``thor_state_errors`` until the physical move (3a-5), so both
context managers live here over that module; the translation table is
upstream's.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Any, Generator, Optional

from persistence.core.errors import (
    AuthorityRefusal, CompressionBusy, CompressionClosed, CompressionInProgress, CorruptStoreError,
    DeletedWalGeneration, DiskFull, HeldRowRewritten, MalformedSchema, PermanentStoreError, PersistenceError,
    PruneRowStale, PruneRowUnresolved, SearchIndexCorrupt, SessionWriteGuarded, StoreContention,
    StoreQuarantined, StoreReplaced, StoreUnavailable, TransientStoreError, TurnLeaseLost, UnknownExecution,
)
from persistence.core.identity import SessionId
from persistence.sqlite.state.errors import (
    _DISK_IO_ERROR_MARKER, CompressionSessionBusyError, CompressionSessionClosedError,
    DeletedWalGenerationError, HeldRowRewrittenError, PruneRowStaleError, PruneRowUnresolvedError,
    SessionActiveWriteGuardError, SessionCompressionInProgressError, SessionTurnLeaseLostError,
    StateDbCorruptError, StateDbReplacedError, _is_no_more_rows, classify_persistence_error,
    is_disk_full_error, is_fts_scoped_corruption_error, is_malformed_schema_error, is_sqlite_lock_error,
)

__all__ = ["refusals", "translated"]


def _store_error(exc: sqlite3.Error) -> PersistenceError:
    """The contract error for one SQLite error the store raised."""
    message = str(exc)
    if is_disk_full_error(exc):
        return DiskFull(message)
    if is_sqlite_lock_error(exc) or _is_no_more_rows(exc):
        return StoreContention(message)
    if _DISK_IO_ERROR_MARKER in message.lower():
        return TransientStoreError(message)
    if is_fts_scoped_corruption_error(exc):
        return SearchIndexCorrupt(message)
    if is_malformed_schema_error(exc):
        return MalformedSchema(message)
    if classify_persistence_error(exc) == "corrupt":
        return CorruptStoreError(message)
    if "unable to open database file" in message.lower():
        return StoreUnavailable(message)
    return PermanentStoreError(message)


@contextmanager
def translated() -> Generator[None, None, None]:
    """Raise the store's failures as the contract's error family, chaining the original."""
    try:
        yield
    except DeletedWalGenerationError as exc:
        raise DeletedWalGeneration(str(exc)) from exc
    except StateDbReplacedError as exc:
        raise StoreReplaced(str(exc)) from exc
    except StateDbCorruptError as exc:
        raise StoreQuarantined(str(exc)) from exc
    except sqlite3.Error as exc:
        raise _store_error(exc) from exc


@contextmanager
def refusals(db: Optional[Any] = None, session_id: Optional[str] = None) -> Generator[None, None, None]:
    """Raise the store's failures (``translated``) and its typed refusals as the contract's classes, chaining the original. An authority refusal already is the contract's class and passes unchanged, except that a bare ``unknown_execution`` becomes ``UnknownExecution``. ``session_id`` names the session a session-level refusal reports, and ``db`` resolves the live continuation a compression-closed refusal carries."""
    sid = SessionId(session_id or "")
    try:
        with translated():
            yield
    except AuthorityRefusal as exc:
        if type(exc) is AuthorityRefusal and exc.reason == "unknown_execution":
            raise UnknownExecution("session", sid) from exc
        raise
    except SessionCompressionInProgressError as exc:
        raise CompressionInProgress(sid, str(exc)) from exc
    except CompressionSessionBusyError as exc:
        raise CompressionBusy(sid, str(exc)) from exc
    except CompressionSessionClosedError as exc:
        tip = (db.get_compression_tip(exc.session_id) if db is not None else None) or exc.session_id
        raise CompressionClosed(SessionId(exc.session_id), SessionId(tip)) from exc
    except SessionTurnLeaseLostError as exc:
        raise TurnLeaseLost(sid, str(exc)) from exc
    except SessionActiveWriteGuardError as exc:
        raise SessionWriteGuarded(sid, str(exc)) from exc
    except HeldRowRewrittenError as exc:
        raise HeldRowRewritten(sid, str(exc)) from exc
    except PruneRowStaleError as exc:
        raise PruneRowStale(sid, str(exc)) from exc
    except PruneRowUnresolvedError as exc:
        raise PruneRowUnresolved(sid, str(exc)) from exc
