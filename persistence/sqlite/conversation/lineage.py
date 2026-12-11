"""``LineageRepository`` on SQLite: the compression chain walks, the compression
write side and the durable compressor counters, over the bound store (3a-4)."""

from __future__ import annotations

import sqlite3
from typing import Mapping, Optional, Sequence

from persistence.conversation.lineage import CompressionChild
from persistence.conversation.messages import ConversationMessage, NewMessage, RowStamp
from persistence.conversation.sessions import SessionRecord
from persistence.core.errors import CompressionPublishRefused, Conflict
from persistence.core.identity import MessageId, SessionId
from persistence.sqlite.state.delegate_children import delegate_descendant_ids

from .._errors import refusals
from .messages import _message_dict, _stamp

__all__ = ["SQLiteLineageRepository"]


class SQLiteLineageRepository:
    """Lineage walks and the compression write side over the bound profile's ``state.db``."""

    def __init__(self, require_db) -> None:
        self._require_db = require_db

    # ── writes ────────────────────────────────────────────────────────────────

    def publish_compression_child(
        self, parent_session_id: SessionId, child: CompressionChild, handoff: Sequence[NewMessage], *,
        compression_lock_holder: Optional[str] = None, require_compression_lease: bool = True,
        require_lease_refresh: bool = False, lease_ttl_seconds: float = 300.0, watermark: Optional[MessageId] = None,
        watermark_ceiling: Optional[MessageId] = None,
    ) -> tuple[RowStamp, ...]:
        db = self._require_db()
        messages = [_message_dict(message) for message in handoff]
        with refusals(db, parent_session_id):
            try:
                db.publish_compression_child(parent_session_id=parent_session_id, child_session_id=child.session_id, source=child.source,
                    messages=messages, model=child.model,
                    model_config=dict(child.model_config) if child.model_config is not None else None,
                    system_prompt=child.system_prompt, cwd=child.cwd, profile_name=child.profile_name,
                    compression_lock_holder=compression_lock_holder,
                    require_compression_lease=require_compression_lease, require_lease_refresh=require_lease_refresh,
                    lease_ttl_seconds=lease_ttl_seconds,
                    watermark=int(watermark) if watermark is not None else None,
                    watermark_ceiling=int(watermark_ceiling) if watermark_ceiling is not None else None)
            except sqlite3.IntegrityError as exc:
                if "sessions.id" not in str(exc):
                    raise
                raise Conflict("session", str(child.session_id)) from exc
            except RuntimeError as exc:
                # The store's precondition refusals are plain RuntimeErrors; its typed refusals subclass it.
                if type(exc) is not RuntimeError:
                    raise
                raise CompressionPublishRefused(parent_session_id, str(exc)) from exc
        return tuple(_stamp(message, {}) for message in messages)

    def reopen_orphaned_compression(self, session_id: SessionId) -> bool:
        db = self._require_db()
        with refusals(db, session_id):
            return db.reopen_orphaned_compression_session(session_id)

    def finalize_orphaned_compression_children(self) -> int:
        db = self._require_db()
        with refusals(db):
            return db.finalize_orphaned_compression_sessions()

    def stamp_legacy_compression_chains(self) -> int:
        db = self._require_db()
        with refusals(db):
            return db.stamp_legacy_compression_chains()

    def set_compression_fallback_streak(self, session_id: SessionId, value: int) -> None:
        db = self._require_db()
        with refusals(db, session_id):
            db.set_compression_fallback_streak(session_id, value)

    def set_compression_ineffective_count(self, session_id: SessionId, value: int) -> None:
        db = self._require_db()
        with refusals(db, session_id):
            db.set_compression_ineffective_count(session_id, value)

    def set_compression_overload_streak(self, session_id: SessionId, value: int) -> None:
        db = self._require_db()
        with refusals(db, session_id):
            db.set_compression_overload_streak(session_id, value)

    def increment_compression_overload_streak(self, session_id: SessionId) -> Optional[int]:
        db = self._require_db()
        with refusals(db, session_id):
            return db.increment_compression_overload_streak(session_id)

    def set_compression_recovery_deadline(self, session_id: SessionId, deadline: Optional[float]) -> None:
        db = self._require_db()
        with refusals(db, session_id):
            db.set_compression_recovery_deadline(session_id, deadline)

    # ── reads ─────────────────────────────────────────────────────────────────

    def tip(self, session_id: SessionId) -> SessionId:
        db = self._require_db()
        with refusals(db, session_id):
            return SessionId(db.get_compression_tip(session_id) or session_id)

    def lineage(self, session_id: SessionId) -> tuple[SessionId, ...]:
        db = self._require_db()
        with refusals(db, session_id):
            return tuple(SessionId(sid) for sid in db.get_compression_lineage(session_id))

    def chain(self, session_id: SessionId) -> tuple[SessionId, ...]:
        db = self._require_db()
        with refusals(db, session_id):
            return tuple(SessionId(sid) for sid in db.get_compression_chain(session_id))

    def conversation_root(self, session_id: SessionId) -> SessionId:
        db = self._require_db()
        with refusals(db, session_id):
            return SessionId(db.get_conversation_root(session_id))

    def tool_rotation_root(self, session_id: SessionId) -> SessionId:
        db = self._require_db()
        with refusals(db, session_id):
            return SessionId(db.get_tool_rotation_root(session_id))

    def is_fork_child(self, session_id: SessionId) -> bool:
        db = self._require_db()
        with refusals(db, session_id):
            return db.is_explicit_fork_child(session_id)

    def is_compression_child(self, child: SessionRecord) -> bool:
        db = self._require_db()
        row = {"source": child.source, "model_config": child.model_config, "parent_session_id": child.parent_session_id}
        with refusals(db, child.session_id):
            return db._is_compression_child_row(row)

    def resolve_resume_target(self, session_id: SessionId) -> SessionId:
        db = self._require_db()
        with refusals(db, session_id):
            return SessionId(db.resolve_resume_session_id(session_id))

    def resume_lineage_ids(self, session_id: SessionId) -> tuple[SessionId, ...]:
        db = self._require_db()
        with refusals(db, session_id):
            return tuple(SessionId(sid) for sid in db._resume_lineage_ids(session_id))

    def delegated_child_lineage_ids(self, session_id: SessionId) -> tuple[SessionId, ...]:
        db = self._require_db()
        with refusals(db, session_id):
            return tuple(SessionId(sid) for sid in db.transcript_lineage_ids(session_id))

    def delegate_descendant_ids(self, session_id: SessionId) -> tuple[SessionId, ...]:
        db = self._require_db()
        with refusals(db, session_id):
            return tuple(SessionId(sid) for sid in delegate_descendant_ids(db, session_id))

    def current_segments(self, session_ids: Sequence[SessionId]) -> Mapping[SessionId, SessionId]:
        db = self._require_db()
        with refusals(db):
            found = db.session_current_segments([str(sid) for sid in session_ids])
        return {SessionId(sid): SessionId(segment) for sid, segment in found.items()}

    def ancestor_display_prefix(self, session_id: SessionId) -> tuple[ConversationMessage, ...]:
        db = self._require_db()
        with refusals(db, session_id):
            messages = db.get_ancestor_display_prefix(session_id)
        return tuple(ConversationMessage.from_openai_message(message) for message in messages)

    def compression_fallback_streak(self, session_id: SessionId) -> int:
        db = self._require_db()
        with refusals(db, session_id):
            return db.get_compression_fallback_streak(session_id)

    def compression_ineffective_count(self, session_id: SessionId) -> int:
        db = self._require_db()
        with refusals(db, session_id):
            return db.get_compression_ineffective_count(session_id)

    def compression_overload_streak(self, session_id: SessionId) -> int:
        db = self._require_db()
        with refusals(db, session_id):
            return db.get_compression_overload_streak(session_id)

    def compression_recovery_deadline(self, session_id: SessionId) -> float:
        db = self._require_db()
        with refusals(db, session_id):
            return db.get_compression_recovery_deadline(session_id)


