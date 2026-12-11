"""``SessionMaintenance`` on SQLite: prune, sweeps, idle archive, export/import, heartbeats and probes over the bound ``SessionDB``.

Thor adaptation (sync 3a-4): upstream delegates to private store modules over a holder; Thor's store is ``SessionDB`` (the ``thor_state_*`` split until the physical move, 3a-5), so each verb delegates to the same-named ``SessionDB`` method and maps dicts to the contract records. The verbs Thor's store lacked (stale open-empty prune, settled-result compaction, reclaim estimate, idle-candidate list) were ported into ``thor_state_maintenance`` / ``thor_state_settled_results``. Divergences, documented at the verb: ``media_root`` is accepted but unused (Thor retires media through its own sweep and ``sessions_dir`` transcript-file removal is not the media root, as in the sessions repository); the store already fires the delete hook and retired-media collection inside its prune verbs, so a caller must not re-fire them from the returned ids; Thor keeps no sessions-list revision triggers, so ``session_projection_revision`` honestly answers ``None`` and callers use the digest; the projection/tree probes read through the pooled reader, so ``busy_timeout_s`` does not re-tune the wait.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from persistence.core.errors import ExportTooLarge
from persistence.core.identity import SessionId
from persistence.housekeeping.maintenance import (
    SESSION_PROJECTION_FIELDS, ForeignImportResult, ForeignOrigin, ForeignTurn, ImportResult,
    PruneCandidate, PruneCriteria, PruneReclaimEstimate, PruneResult, SearchIndexLayout, SessionExport,
    SessionExportRow, SessionLineageExport, TreeServeFacts,
)

from .._errors import translated
from ..conversation.messages import _transcript_row

__all__ = ["SQLiteSessionMaintenance"]

_EXPORT_COLUMNS = tuple(field.name for field in dataclasses.fields(SessionExportRow)[:-3])

# Whether the tree still serves a session: an active /loop, /heartbeat or /goal row (status
# ``active`` when the field is absent) and a row no viewer close ended.
_SERVED_TREE_SQL = (
    "SELECT 1 FROM sessions s WHERE thor_inside_tree(s.cwd) AND (s.ended_at IS NULL OR EXISTS ("
    "SELECT 1 FROM state_meta m WHERE m.key IN ('loop:'||s.id, 'heartbeat:'||s.id, 'goal:'||s.id) "
    "AND (json_valid(m.value)=0 OR COALESCE(json_extract(m.value,'$.status'),'active')='active'))) LIMIT 1")


def _export_row(session: Mapping[str, Any]) -> SessionExportRow:
    """The contract record of one session row dict (the ``get_session`` / ``search_sessions`` shape); a column the dict lacks reads as its stored default."""
    values = {column: session.get(column) for column in _EXPORT_COLUMNS}
    for column in ("runtime_revision", "runtime_generation", "expiry_finalized", "message_count",
                   "tool_call_count", "input_tokens", "output_tokens", "cache_read_tokens",
                   "cache_write_tokens", "reasoning_tokens", "git_metadata_generation", "api_call_count",
                   "compression_fallback_streak", "compression_ineffective_count",
                   "compression_overload_streak", "rewind_count", "archived", "auto_archived", "pinned",
                   "hidden", "transcript_revision"):
        if values[column] is None:
            values[column] = 0
    return SessionExportRow(
        **values, last_active=session.get("last_active"),
        reset_from=session.get("_reset_from"), branched_from=session.get("_branched_from"))


def _export(session: Mapping[str, Any]) -> SessionExport:
    return SessionExport(
        session=_export_row(session),
        messages=tuple(_transcript_row(row) for row in session.get("messages") or ()))


def _inside_tree(worktree_path: str) -> Callable[[Any], int]:
    """``inside(path) -> 0/1``: *path* is the tree or under it (native path identity: Windows is case-insensitive, either separator; the tree's own spelling and its resolved one)."""
    def key(value: Any) -> str:
        return os.path.normcase(str(value)).replace("\\", "/").rstrip("/")

    roots = {key(Path(worktree_path)), key(Path(worktree_path).resolve())}

    def inside(cwd: Any) -> int:
        return int(bool(cwd) and any(key(cwd) == root or key(cwd).startswith(root + "/") for root in roots))
    return inside


class SQLiteSessionMaintenance:
    """See ``persistence.housekeeping.maintenance.SessionMaintenance``."""

    def __init__(self, require_db: Callable[[], Any]) -> None:
        self._require_db = require_db

    @property
    def _db(self) -> Any:
        return self._require_db()

    # ── prune and sweeps ──────────────────────────────────────────────────

    def prune_sessions(self, older_than_days: Optional[float] = 90, source: Optional[str] = None, *,
                       criteria: PruneCriteria = PruneCriteria(), exclude_active_write_guards: bool = False,
                       media_root: str) -> PruneResult:
        del media_root  # Thor divergence: see module docstring.
        deleted_ids: list = []
        with translated():
            count = self._db.prune_sessions(
                older_than_days, source, exclude_active_write_guards=exclude_active_write_guards,
                deleted_ids=deleted_ids, **asdict(criteria))
        return PruneResult(count=int(count), deleted_ids=tuple(SessionId(sid) for sid in deleted_ids))

    def prune_empty_ghost_sessions(self, *, media_root: str) -> tuple[SessionId, ...]:
        del media_root
        removed_ids: list = []
        with translated():
            self._db.prune_empty_ghost_sessions(removed_ids=removed_ids)
        return tuple(SessionId(sid) for sid in removed_ids)

    def prune_stale_open_empty_sessions(self, *, media_root: str) -> tuple[SessionId, ...]:
        del media_root
        removed_ids: list = []
        with translated():
            self._db.prune_stale_open_empty_sessions(removed_ids=removed_ids)
        return tuple(SessionId(sid) for sid in removed_ids)

    def sweep_orphaned_sessions(self, *, max_idle_seconds: float,
                                sources: tuple[str, ...] = ("tui", "desktop", "subagent"),
                                exclude_ids: tuple[str, ...] = (), exclude_pinned: bool = False,
                                heartbeat_staleness_seconds: Optional[float] = None,
                                heartbeat_ownership_grace_seconds: Optional[float] = None,
                                respect_gateway_heartbeats: bool = True) -> tuple[SessionId, ...]:
        with translated():
            ids = self._db.sweep_orphaned_sessions(
                max_idle_seconds=max_idle_seconds, sources=sources, exclude_ids=exclude_ids,
                exclude_pinned=exclude_pinned, heartbeat_staleness_seconds=heartbeat_staleness_seconds,
                heartbeat_ownership_grace_seconds=heartbeat_ownership_grace_seconds,
                respect_gateway_heartbeats=respect_gateway_heartbeats)
        return tuple(SessionId(sid) for sid in ids or ())

    def compact_settled_results(self) -> int:
        with translated():
            return int(self._db.compact_settled_results())

    def auto_archive_lineage(self, session_id: SessionId) -> bool:
        with translated():
            return bool(self._db._auto_archive_lineage(session_id))

    # ── selection reads and the idle archive ──────────────────────────────

    def list_prune_candidates(self, older_than_days: Optional[float] = None, source: Optional[str] = None, *,
                              criteria: PruneCriteria = PruneCriteria(),
                              whole_lineages: bool = False) -> tuple[PruneCandidate, ...]:
        with translated():
            rows = self._db.list_prune_candidates(
                older_than_days, source, whole_lineages=whole_lineages, **asdict(criteria))
        return tuple(PruneCandidate(
            session_id=SessionId(row["id"]), source=row["source"], title=row["title"], model=row["model"],
            started_at=row["started_at"], last_active=row["last_active"], ended_at=row["ended_at"],
            message_count=row["message_count"], archived=row["archived"]) for row in rows)

    def count_prune_matches(self, older_than_days: Optional[float] = None, source: Optional[str] = None, *,
                            criteria: PruneCriteria = PruneCriteria(), pinned_only: bool = False) -> int:
        with translated():
            return int(self._db.count_prune_matches(
                older_than_days, source, pinned_only=pinned_only, **asdict(criteria)))

    def count_open_prune_matches(self, older_than_days: Optional[float] = None, source: Optional[str] = None, *,
                                 criteria: PruneCriteria = PruneCriteria()) -> int:
        with translated():
            return int(self._db.count_open_prune_matches(older_than_days, source, **asdict(criteria)))

    def prune_reclaim_estimate(self, older_than_days: Optional[float], source: Optional[str] = None, *,
                               criteria: PruneCriteria = PruneCriteria(), whole_lineages: bool = True,
                               measure_total_bytes: bool = True) -> PruneReclaimEstimate:
        with translated():
            estimate = self._db.prune_reclaim_estimate(
                older_than_days, source, whole_lineages=whole_lineages,
                measure_total_bytes=measure_total_bytes, **asdict(criteria))
        return PruneReclaimEstimate(**estimate)

    def list_idle_archive_candidates(self, idle_days: float, *,
                                     exclude_pinned: bool = True) -> tuple[SessionId, ...]:
        with translated():
            ids = self._db.list_idle_archive_candidates(idle_days, exclude_pinned=exclude_pinned)
        return tuple(SessionId(sid) for sid in ids)

    # ── export and import ─────────────────────────────────────────────────

    def export_session(self, session_id: SessionId, include_compacted: bool = False,
                       include_inactive: bool = False) -> Optional[SessionExport]:
        with translated():
            session = self._db.export_session(session_id, include_compacted, include_inactive)
        return None if session is None else _export(session)

    def export_session_lineage(self, session_id: SessionId, include_compacted: bool = False,
                               include_inactive: bool = False) -> Optional[SessionLineageExport]:
        with translated():
            payload = self._db.export_session_lineage(session_id, include_compacted, include_inactive)
        if payload is None:
            return None
        segments = tuple(_export(segment) for segment in payload.get("segments") or ())
        return SessionLineageExport(
            segments=segments,
            lineage_session_ids=tuple(SessionId(sid) for sid in payload.get("lineage_session_ids") or ()),
            message_count=int(payload.get("message_count") or 0),
            messages=tuple(_transcript_row(row) for row in payload.get("messages") or ()))

    def export_all(self, source: Optional[str] = None, include_compacted: bool = False,
                   include_inactive: bool = False) -> tuple[SessionExport, ...]:
        with translated():
            sessions = self._db.export_all(source, include_compacted, include_inactive)
        return tuple(_export(session) for session in sessions)

    def import_sessions(self, sessions: Sequence[Mapping[str, Any]]) -> ImportResult:
        with translated():
            result = self._db.import_sessions([dict(session) for session in sessions])
        return ImportResult(
            ok=bool(result.get("ok")), imported=int(result.get("imported") or 0),
            skipped=int(result.get("skipped") or 0), detached=int(result.get("detached") or 0),
            imported_ids=tuple(SessionId(sid) for sid in result.get("imported_ids") or ()),
            skipped_ids=tuple(SessionId(sid) for sid in result.get("skipped_ids") or ()),
            errors=tuple(result.get("errors") or ()))

    def find_foreign_import(self, origin: ForeignOrigin) -> Optional[SessionId]:
        with translated():
            found = self._db.find_foreign_import(origin.as_dict())
        return None if found is None else SessionId(found)

    def import_foreign_history(self, origin: ForeignOrigin, messages: Sequence[ForeignTurn], *,
                               title: str, cwd: Optional[str], profile: str) -> ForeignImportResult:
        with translated():
            result = self._db.import_foreign_history(
                origin.as_dict(), [{"role": turn.role, "content": turn.content} for turn in messages],
                title=title, cwd=cwd, profile=profile)
        return ForeignImportResult(
            session_id=SessionId(result["session_id"]), already_imported=bool(result["already_imported"]))

    # ── backend heartbeats ────────────────────────────────────────────────

    def register_backend_heartbeat(self, *, backend_id: str, pid: int, started_at: float,
                                   last_heartbeat: Optional[float] = None, profile: str = "",
                                   host: str = "") -> None:
        with translated():
            self._db.register_backend_heartbeat(
                backend_id=backend_id, pid=pid, started_at=started_at,
                last_heartbeat=last_heartbeat, profile=profile, host=host)

    def clear_backend_heartbeat(self, backend_id: str) -> bool:
        with translated():
            return bool(self._db.clear_backend_heartbeat(backend_id))

    # ── read-only probes ──────────────────────────────────────────────────

    def assert_export_safe(self, session_id: SessionId, max_messages: int) -> int:
        if max_messages < 0:
            raise ValueError("max_messages must be non-negative")
        if max_messages == 0:
            return 0
        from persistence.sqlite.state.session_db import SessionExportTooLargeError
        try:
            with translated():
                return int(self._db.assert_export_safe(session_id, max_messages))
        except SessionExportTooLargeError as exc:
            raise ExportTooLarge(session_id, int(exc.message_count), int(exc.limit)) from exc

    def session_projection_revision(self, *, busy_timeout_s: float = 0.05) -> Optional[tuple[int, int]]:
        del busy_timeout_s
        # Thor divergence: no sessions-list revision triggers are kept, so the
        # contract's honest answer is None; callers use the digest.
        return None

    def session_projection_digest(self, *, busy_timeout_s: float = 0.05
                                  ) -> Optional[tuple[tuple[str, ...], bytes]]:
        del busy_timeout_s  # Thor divergence: pooled reader, see module docstring.
        with translated(), self._db._read_ctx() as conn:
            available = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
            fields = tuple(field for field in SESSION_PROJECTION_FIELDS if field in available)
            if not fields:
                return None
            order = " ORDER BY id" if "id" in available else ""
            digest = hashlib.blake2b(digest_size=16)
            for row in conn.execute(f"SELECT {', '.join(fields)} FROM sessions{order}"):
                digest.update(repr(tuple(row)).encode("utf-8", "backslashreplace"))
                digest.update(b"\0")
            return fields, digest.digest()

    def retained_tree_is_live(self, worktree_path: str, *, pending_only: bool = False) -> bool:
        with translated(), self._db._read_ctx() as conn:
            conn.create_function("thor_inside_tree", 1, _inside_tree(worktree_path), deterministic=True)
            try:
                row = conn.execute(
                    "SELECT 1 FROM sessions s WHERE thor_inside_tree(s.cwd) AND ("
                    + ("" if pending_only else "s.message_count>0 OR ")
                    + "EXISTS (SELECT 1 FROM session_admissions a WHERE a.target_session_id=s.id "
                    "AND a.status!='terminal')) LIMIT 1").fetchone()
            finally:
                conn.create_function("thor_inside_tree", 1, None)
        return row is not None

    def tree_served_sessions(self, worktree_path: str) -> TreeServeFacts:
        with translated(), self._db._read_ctx() as conn:
            conn.create_function("thor_inside_tree", 1, _inside_tree(worktree_path), deterministic=True)
            try:
                if conn.execute(_SERVED_TREE_SQL).fetchone():
                    return TreeServeFacts(served=True)
                chats = {row[0] for row in conn.execute(
                    "SELECT chat_id FROM sessions WHERE thor_inside_tree(cwd) AND chat_id IS NOT NULL")}
            finally:
                conn.create_function("thor_inside_tree", 1, None)
        return TreeServeFacts(served=False, chat_ids=frozenset(chats))

    def search_index_layout(self) -> SearchIndexLayout:
        db = self._db
        with translated(), db._read_ctx() as conn:
            from persistence.sqlite.state.fts import fts_layout_drift

            drift = tuple(fts_layout_drift(conn))
            legacy_inline = bool(db._db_has_legacy_inline_fts(conn))
            interrupted = bool(
                conn.execute(
                    "SELECT 1 FROM state_meta WHERE key = 'fts_rebuild_high_water' LIMIT 1"
                ).fetchone()
                or conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                    "AND name LIKE 'fts\\_v22\\_trash\\_%' ESCAPE '\\' LIMIT 1"
                ).fetchone()
            )
        return SearchIndexLayout(drift=drift, legacy_inline=legacy_inline,
                                 rebuild_interrupted=interrupted)

    def probe_declared_schema(self) -> None:
        db = self._db
        with translated(), db._read_ctx() as conn:
            from persistence.sqlite.state.schema import schema_read_probe_statements

            for statement in schema_read_probe_statements():
                conn.execute(statement).fetchone()
