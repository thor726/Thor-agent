"""The SQLite message repository: the transcript verbs over the bound store (3a-4).

Delegates to the handle-bound ``SessionDB`` transcript methods and the
page/timeline readers; the holder, writer and registry are not replaced.
Divergences from the v1 reference, all behavior-preserving for callers:
the two 1 s lock-wait probes read through the pooled WAL reader
(``_read_ctx``), which needs no lock; the rewind/resume error types are
translated to the contract's; the display-generation and segment-page
projections are composed here from the store's own reads. The display
dedupe does not yet fold a re-stated in-flight request onto the request
it repeats.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Callable, ContextManager, Generator, Iterator, Literal, Mapping, Optional, Sequence

from agent.context_compressor import _DB_PERSISTED_MARKER
from agent.conversation_compression_archive import (
    MERGED_DURABLE_ROWS, OWN_ROW, RETIRED_DURABLE_ROWS, RETIRED_ROW, UNNAMED_DURABLE_ROWS,
)
from agent.message_metadata import DB_ROW_SNAPSHOT, RESTORED_FROM_STORE, message_uid_or_none
from agent.transcript_repair import _active_logical_message_row, transcript_row_snapshot
from persistence.conversation.messages import (
    AnchoredView, AnchoredWindow, BatchAppendProgress, BatchAppendResult, CompactionResult, CompressionCooldown,
    ConversationMessage, ConversationPeer, ConversationRequest, ConversationRevision, CooldownSnapshot,
    DelegationDelivery, HeldCoverage, HeldMessage, MarkerPurgeReport, MessageRecord, MessageStorageState,
    NewMessage, PagedMessage, PromptPage, PrUrlHit, PrunedRowChange, PruneRewriteResult, Reaction, ReadCheck,
    ReplaceMode, ReplaceResult, ResumeConversations, ResumeTooLarge, RewindPlan, RewindTargetUnavailable,
    RowDisposition, RowOutcome, RowStamp, RowUids, SegmentPage, SessionTimeline, TimelineEntry, TranscriptPage,
    TranscriptRead, TranscriptRow, TranscriptView, UnseenReaction, UserTurnRewind, Watermark,
)
from persistence.core.conventions import RowVisibility
from persistence.core.errors import CooldownRestoreRefused, PersistenceError, RewindRefused, SessionRowMissing
from persistence.core.identity import JsonValue, MessageId, SessionId
from persistence.sqlite.state.session_db import SessionResumeTooLargeError
from persistence.sqlite.state.errors import classify_persistence_error
from persistence.sqlite.state.identity import _restore_row_identity
from persistence.sqlite.state.messages import _parse_tool_calls
from persistence.sqlite.state.rewind import RewindTargetUnavailableError
from persistence.sqlite.state.search import SUPERSEDED_ORIGINAL_SQL
from persistence.sqlite.state.tool_preview import get_display_message
from persistence.sqlite.state.transcript_paging import get_messages_page

from persistence.sqlite.state import timeline

from .._errors import refusals

__all__ = ["SQLiteMessageRepository", "_message_dict", "_stamp"]

# Rows whose content or api_content references a spillover/pruned-cache file.
SPILLOVER_SQL_FILTER = (
    "(instr(content, 'spillover') > 0 OR instr(api_content, 'spillover') > 0 "
    "OR instr(content, 'cache/pruned/') > 0 OR instr(api_content, 'cache/pruned/') > 0)")


@contextmanager
def _rewind_unavailable() -> Generator[None, None, None]:
    """The store's rewind-target error as the contract's."""
    try:
        yield
    except RewindTargetUnavailableError as exc:
        raise RewindTargetUnavailable(str(exc)) from exc


def _gateway_input_owner_row(db, session_id: str, owner: str) -> Optional[int]:
    """Newest active unobserved user row whose gateway input owner is *owner*."""
    row = db._read_one(
        "SELECT id FROM messages WHERE session_id = ? AND role = 'user' AND observed = 0 AND active = 1 "
        "AND CASE WHEN json_valid(display_metadata) "
        "THEN json_extract(display_metadata, '$.gateway_input_owner') END = ? "
        "ORDER BY id DESC LIMIT 1", (session_id, owner))
    return None if row is None else int(row[0])


def _display_generations(db, session_id: str, lineage_ids: list[str]) -> list[tuple[dict[str, Any], int]]:
    """``[(replay dict with its row id, first durable id), ...]`` of the lineage's display set."""
    first_ids: dict[int, int] = {}
    fetched = db._fetch_conversation_rows(lineage_ids, "", with_session_id=False, with_compacted=True)
    rows = db._dedupe_display_generations([dict(row) for row in fetched], drop_removed=True, first_ids=first_ids)
    messages = db._rows_to_conversation(rows, session_id=session_id, include_ancestors=True,
                                        repair_alternation=False, include_row_ids=True)
    return [(message, first_ids.get(message["_row_id"], message["_row_id"])) for message in messages]


def _segment_page_messages(db, segment: str, *, latest: bool, after: Optional[tuple[int, int]],
                           count: int, inclusive: bool = False):
    """``(messages with their (display_order, durable) key, full, edge key, first slot)`` of one segment page."""
    raw, firsts, before = db.transcript_segment_page(segment, latest=latest, after=after, count=count,
                                                    inclusive=inclusive)
    keys = {row["id"]: (row["display_order"], firsts[row["id"]]) for row in raw}
    context = {row["id"] for row in before}
    messages = [message for message in db._rows_to_conversation(
        [*before, *raw], session_id=segment, include_ancestors=False, repair_alternation=False, include_row_ids=True)
        if message["_row_id"] not in context]
    edge = None if not raw else keys[raw[0]["id"] if latest else raw[-1]["id"]]
    start = min((row["display_order"] for row in raw), default=None)
    return [(message, keys[message["_row_id"]]) for message in messages], len(raw) == count, edge, start


# The legacy store's rewind refusal texts, by the contract reason each one is.
_REWIND_REFUSALS: dict[
    str, Literal["history_changed", "target_unidentified", "target_changed", "handoff_lost"]
] = {
    "session history changed before the rewind could be persisted": "history_changed",
    "active transcript changed before the rewind could be persisted": "history_changed",
    "rewind target has no durable row identity": "target_unidentified",
    "rewind target changed before it could be persisted": "target_changed",
    "rewind did not retain its compaction handoff": "handoff_lost",
}

# ``NewMessage`` fields that travel under their own name when set.
_MESSAGE_OPTIONALS = (
    "tool_name", "tool_call_id", "display_kind", "api_content", "platform_message_id", "effect_disposition",
    "finish_reason", "reasoning", "reasoning_content", "reasoning_details", "codex_reasoning_items",
    "codex_message_items",    "token_count", "message_uid",
)
_SIDECARS = ("reasoning_details", "codex_reasoning_items", "codex_message_items")


@contextmanager
def _refusals(db, session_id: Optional[str] = None) -> Generator[None, None, None]:
    """``refusals`` plus the transcript writes' own: a rejected session-row foreign key is ``SessionRowMissing``
    and a rewind's ``RuntimeError`` is ``RewindRefused`` with its reason."""
    try:
        with refusals(db, session_id):
            yield
    except PersistenceError as exc:
        if session_id is not None and classify_persistence_error(exc.__cause__) == "session_row_missing":
            raise SessionRowMissing(SessionId(session_id)) from exc.__cause__
        raise
    except RuntimeError as exc:
        reason = _REWIND_REFUSALS.get(str(exc))
        if reason is None or session_id is None:
            raise
        raise RewindRefused(SessionId(session_id), reason, str(exc)) from exc


def _visibility(active: Any, compacted: Any) -> RowVisibility:
    if active:
        return RowVisibility.ACTIVE
    return RowVisibility.COMPACTION_ARCHIVED if compacted else RowVisibility.REWOUND


def _message_dict(message: NewMessage) -> dict[str, Any]:
    """One ``NewMessage`` as the message dict the legacy store's writers take."""
    msg: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.timestamp is not None:
        msg["timestamp"] = message.timestamp
    if message.tool_calls:
        msg["tool_calls"] = list(message.tool_calls)
    for name in _MESSAGE_OPTIONALS:
        value = getattr(message, name)
        if value is not None:
            msg[name] = value
    if message.display_metadata is not None:
        msg["display_metadata"] = dict(message.display_metadata)
    if message.compressed_summary:
        msg["_compressed_summary"] = True
    if message.observed:
        msg["observed"] = True
    if message.repair_target is not None:
        msg["_row_id"] = int(message.repair_target)
    if message.db_row_snapshot is not None:
        msg[DB_ROW_SNAPSHOT] = message.db_row_snapshot
    if message.absorbed_message_uids:
        msg["_absorbed_message_uids"] = list(message.absorbed_message_uids)
    if message.tool_call_uids is not None:
        msg["_tool_call_uids"] = dict(message.tool_call_uids)
    if message.tool_call_uid is not None:
        msg["_tool_call_uid"] = message.tool_call_uid
    if message.data_use:
        msg["data_use"] = list(message.data_use)
    if message.merged_durable_rows:
        msg[MERGED_DURABLE_ROWS] = message.merged_durable_rows
    if message.unnamed_durable_rows:
        msg[UNNAMED_DURABLE_ROWS] = message.unnamed_durable_rows
    if message.absorbed_row_ids:
        msg["_absorbed_row_ids"] = [int(i) for i in message.absorbed_row_ids]
    if message.restored_from_store:
        msg[RESTORED_FROM_STORE] = True
    return msg


def _held_dict(held: HeldMessage) -> dict[str, Any]:
    """One ``HeldMessage`` as the held message dict the legacy store compares."""
    msg: dict[str, Any] = {"role": held.role, "content": held.content}
    if held.tool_call_id is not None:
        msg["tool_call_id"] = held.tool_call_id
    if held.tool_calls:
        msg["tool_calls"] = list(held.tool_calls)
    if held.timestamp is not None:
        msg["timestamp"] = held.timestamp
    if held.row_id is not None:
        msg["_row_id"] = int(held.row_id)
    if held.persisted:
        msg["_db_persisted"] = True
    if held.db_row_snapshot is not None:
        msg[DB_ROW_SNAPSHOT] = held.db_row_snapshot
    if held.message_uid is not None:
        msg["message_uid"] = held.message_uid
    if held.absorbed_row_ids:
        msg["_absorbed_row_ids"] = [int(i) for i in held.absorbed_row_ids]
    if held.merged_durable_rows:
        msg[MERGED_DURABLE_ROWS] = held.merged_durable_rows
    if held.retired_durable_rows:
        msg[RETIRED_DURABLE_ROWS] = [_held_dict(row) for row in held.retired_durable_rows]
    if held.tool_call_ids:
        msg["tool_call_ids"] = list(held.tool_call_ids)
    if held.own_row:
        msg[OWN_ROW] = True
    if held.retired_row:
        msg[RETIRED_ROW] = True
    return msg


def _pruned_original(change: PrunedRowChange) -> dict[str, Any]:
    """The message dict the legacy rewrite names, compares and diffs: ``before`` as written, with the held original's
    fields over it, so the row id and ownership version come from the original alone."""
    before = {key: value for key, value in _message_dict(change.before).items() if key not in ("_row_id", DB_ROW_SNAPSHOT)}
    return {**before, **_held_dict(change.original)}


def _transcript_row(row: Mapping[str, Any]) -> TranscriptRow:
    """A stored row dict (``_row_to_message_dict``) as its record."""
    return TranscriptRow(
        id=MessageId(int(row["id"])),
        session_id=SessionId(row["session_id"]),
        role=row["role"],
        content=row.get("content"),
        timestamp=row["timestamp"],
        visibility=_visibility(row.get("active"), row.get("compacted")),
        tool_call_id=row.get("tool_call_id"),
        tool_calls=row.get("tool_calls"),
        tool_name=row.get("tool_name"),
        effect_disposition=row.get("effect_disposition"),
        token_count=row.get("token_count"),
        finish_reason=row.get("finish_reason"),
        reasoning=row.get("reasoning"),
        reasoning_content=row.get("reasoning_content"),
        reasoning_details=row.get("reasoning_details"),
        codex_reasoning_items=row.get("codex_reasoning_items"),
        codex_message_items=row.get("codex_message_items"),
        platform_message_id=row.get("platform_message_id"),
        observed=bool(row.get("observed")),
        compressed_summary=row.get("_compressed_summary") is True,
        api_content=row.get("api_content"),
        display_kind=row.get("display_kind"),
        display_metadata=row.get("display_metadata"),
        message_uid=row.get("message_uid"),
        absorbed_message_uids=row.get("absorbed_message_uids"),
        tool_call_uids=row.get("tool_call_uids"),
        tool_call_uid=row.get("tool_call_uid"),
        content_truncated=bool(row.get("content_truncated")),
        content_bytes=row.get("content_bytes"),
        content_chars=row.get("content_chars"),
    )


def _sidecar(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


def _message_record(row: Mapping[str, Any]) -> MessageRecord:
    """A stored row dict as its typed record (reactions are not part of the record's metadata)."""
    metadata = row.get("display_metadata")
    if isinstance(metadata, dict):
        metadata = {key: value for key, value in metadata.items() if key != "reactions"} or None
    return MessageRecord(
        id=MessageId(int(row["id"])), role=row["role"], content=row.get("content"), timestamp=float(row["timestamp"]),
        tool_calls=tuple(row.get("tool_calls") or ()), tool_name=row.get("tool_name"),
        tool_call_id=row.get("tool_call_id"), display_kind=row.get("display_kind"),
        compressed_summary=bool(row.get("_compressed_summary")),
        visibility=_visibility(row.get("active"), row.get("compacted")), api_content=row.get("api_content"),
        display_metadata=metadata, platform_message_id=row.get("platform_message_id"),
        observed=bool(row.get("observed")), effect_disposition=row.get("effect_disposition"),
        finish_reason=row.get("finish_reason"), reasoning=row.get("reasoning"),
        reasoning_content=row.get("reasoning_content"),
        **{name: _sidecar(row.get(name)) for name in _SIDECARS}, message_uid=row.get("message_uid"))


def _conversation(messages: Sequence[Mapping[str, Any]]) -> tuple[ConversationMessage, ...]:
    return tuple(ConversationMessage.from_openai_message(m) for m in messages)


def _stamp(msg: Mapping[str, Any], stored: Mapping[int, Mapping[str, Any]]) -> RowStamp:
    """The row state a write left on one message dict; a kept row the write did not restamp takes its stored
    timestamp."""
    row_id = int(msg["_row_id"])
    timestamp = msg.get("timestamp")
    if timestamp is None:
        timestamp = stored[row_id]["timestamp"]
    return RowStamp(id=MessageId(row_id), timestamp=float(timestamp), db_row_snapshot=msg.get(DB_ROW_SNAPSHOT),
                    message_uid=msg.get("message_uid") or stored.get(row_id, {}).get("message_uid") or "",
                    tool_call_uids=msg.get("_tool_call_uids"), tool_call_uid=msg.get("_tool_call_uid"))


def _append_chunk(db, session_id: SessionId, messages: list[dict[str, Any]], **guards: Any) -> int:
    """One batch write transaction; returns the fresh-row count. A restored dict the repair left unwritten (stamped
    persisted, no ``_row_id``) takes, in the same transaction, the row state of the newest active row of its role
    carrying its uid, as a row repaired in place does."""
    if not messages:
        return 0

    def _do(conn) -> int:
        inserted = db._append_messages_in_transaction(conn, session_id, messages, **guards)
        for msg in messages:
            if msg.get(RESTORED_FROM_STORE) and msg.get(_DB_PERSISTED_MARKER) and "_row_id" not in msg:
                row = _active_logical_message_row(conn, session_id, msg["role"], message_uid_or_none(msg))
                if row is not None:
                    msg.update({"_row_id": int(row["id"]), "timestamp": row["timestamp"], DB_ROW_SNAPSHOT: transcript_row_snapshot(row)})
                    _restore_row_identity(row, msg)
        return inserted
    return db._execute_transcript_write(_do, messages, patience_s=db._TRANSCRIPT_WRITE_PATIENCE_S)


def _row_outcomes(rows: Sequence[Mapping[str, Any]], count: int) -> tuple[RowOutcome, ...]:
    """The batch's outcomes from the row state the write stamped on each dict and its fresh-row ``count``. Fresh ids
    are minted inside the write, so they are the ``count`` largest; any other row resolved to an existing target:
    ADOPTED when it took a canonical row other than lent metadata, REPAIRED otherwise."""
    fresh = set(sorted({int(row["_row_id"]) for row in rows}, reverse=True)[:count])
    outcomes = []
    for row in rows:
        row_id, canonical = int(row["_row_id"]), row.get("_canonical_row")
        if row_id in fresh:
            disposition = RowDisposition.APPENDED
        elif canonical is not None and not canonical.get("_metadata_only"):
            disposition = RowDisposition.ADOPTED
        else:
            disposition = RowDisposition.REPAIRED
        outcomes.append(RowOutcome(id=MessageId(row_id), disposition=disposition, timestamp=float(row["timestamp"]),
                                   db_row_snapshot=str(row.get(DB_ROW_SNAPSHOT) or ""), canonical_row=canonical,
                                   message_uid=row.get("message_uid"), tool_call_uids=row.get("_tool_call_uids"),
                                   tool_call_uid=row.get("_tool_call_uid")))
    return tuple(outcomes)


class SQLiteMessageRepository:
    """See the ``persistence.conversation.messages`` protocol for the contract each method implements."""

    def __init__(self, require_db) -> None:
        self._require_db = require_db

    # ── writes ──

    def append(self, session_id: SessionId, message: NewMessage, *,
               turn_lease_holder: Optional[str] = None, turn_lease_ttl_seconds: float = 300.0) -> MessageId:
        db = self._require_db()
        msg = _message_dict(message)
        with _refusals(db, session_id):
            return MessageId(db.append_message(session_id, message.role, content=message.content, tool_name=message.tool_name,
                tool_calls=msg.get("tool_calls"), tool_call_id=message.tool_call_id, token_count=message.token_count,
                finish_reason=message.finish_reason, reasoning=message.reasoning,
                reasoning_content=message.reasoning_content, reasoning_details=message.reasoning_details,
                codex_reasoning_items=message.codex_reasoning_items, codex_message_items=message.codex_message_items,
                platform_message_id=message.platform_message_id, observed=message.observed,
                effect_disposition=message.effect_disposition, _compressed_summary=message.compressed_summary,
                timestamp=message.timestamp, api_content=message.api_content, display_kind=message.display_kind,
                display_metadata=msg.get("display_metadata"),
                turn_lease_holder=turn_lease_holder, turn_lease_ttl_seconds=turn_lease_ttl_seconds,
                message_uid=message.message_uid))

    def append_batch(self, session_id: SessionId, messages: Sequence[NewMessage], *,
                     turn_lease_holder: Optional[str] = None,
                     chunk_rows: Optional[int] = None, turn_lease_ttl_seconds: float = 300.0) -> BatchAppendResult:
        db = self._require_db()
        dicts = [_message_dict(m) for m in messages]
        chunks = [dicts]
        if chunk_rows is not None and len(dicts) > chunk_rows:
            tool_uid_index: dict[str, str] = {}
            for msg in dicts:  # each chunk indexes only its own rows: pair results across chunk boundaries
                db._stamp_tool_call_uids(msg, _parse_tool_calls(msg.get("tool_calls")), tool_uid_index)
            chunks = [dicts[start:start + chunk_rows] for start in range(0, len(dicts), chunk_rows)]
        committed: list[RowOutcome] = []
        try:
            with _refusals(db, session_id):
                for chunk in chunks:  # one write transaction each
                    inserted = _append_chunk(db,
                        session_id, chunk,
                        turn_lease_holder=turn_lease_holder, turn_lease_ttl_seconds=turn_lease_ttl_seconds)
                    committed.extend(_row_outcomes(chunk, inserted))
        except BaseException as exc:
            exc.batch_progress = BatchAppendProgress(  # ty: ignore[missing-attribute]  # dynamic attachment read by batch_progress()
                outcomes=tuple(committed),
                uids=tuple(
                    RowUids(message_uid=msg.get("message_uid") or None, tool_call_uids=msg.get("_tool_call_uids"),
                            tool_call_uid=msg.get("_tool_call_uid")) for msg in dicts
                ),
            )
            raise
        return BatchAppendResult(outcomes=tuple(committed))

    def append_delegation_delivery(self, session_id: SessionId, delivery: DelegationDelivery) -> MessageId:
        db = self._require_db()
        with _refusals(db, session_id):
            return MessageId(db.append_delegation_delivery(session_id, delivery.content, dict(delivery.metadata)))

    def append_completion_note(self, session_id: SessionId, admission_id: str, content: str, display_kind: str,
                               metadata: Mapping[str, JsonValue]) -> MessageId:
        db = self._require_db()
        with _refusals(db, session_id):
            return MessageId(db.append_completion_note(session_id, admission_id, content, display_kind,
                                                       dict(metadata)))

    def replace_transcript(self, session_id: SessionId, messages: Sequence[NewMessage], mode: ReplaceMode, *,
                           reject_active_turn_lease: bool = False) -> ReplaceResult:
        db = self._require_db()
        dicts = [_message_dict(m) for m in messages]
        for msg in dicts:  # a replace stamps no ownership version on a row it keeps
            msg.pop(DB_ROW_SNAPSHOT, None)
        with _refusals(db, session_id):
            db.replace_messages(session_id, dicts, active_only=mode is ReplaceMode.PRESERVE_EXISTING_ARCHIVE,
                archive_dropped=mode is ReplaceMode.ARCHIVE_DROPPED,
                reject_active_turn_lease=reject_active_turn_lease)
            kept = any(m.get("timestamp") is None or not m.get("message_uid") for m in dicts)
            stored = {int(r["id"]): r for r in db.get_messages(session_id)} if kept else {}
        return ReplaceResult(rows=tuple(_stamp(m, stored) for m in dicts))

    def clear_transcript(self, session_id: SessionId) -> None:
        db = self._require_db()
        with _refusals(db, session_id):
            db.clear_messages(session_id)

    def rewind_user_turn(self, session_id: SessionId, user_ordinal: int, *,
                         warm_history: Optional[Sequence[Mapping[str, Any]]] = None, require_retryable: bool = False,
                         require_composite: bool = False, adopt_row_ids: bool = False) -> UserTurnRewind:
        db = self._require_db()
        with _refusals(db, session_id), _rewind_unavailable():
            outcome = db.rewind_user_turn(session_id, user_ordinal, warm_history=None if warm_history is None else [dict(m) for m in warm_history],
                require_retryable=require_retryable, require_composite=require_composite, adopt_row_ids=adopt_row_ids)
        return UserTurnRewind(prefix=tuple(outcome.prefix), live_view=outcome.live_view, live_text=outcome.live_text,
                              rewound_count=outcome.rewound_count, turns_undone=outcome.turns_undone)

    def retain_refused_turn_for_display(self, session_id: SessionId, *, notice: str,
                                        boundary_row_id: Optional[MessageId] = None) -> bool:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.retain_refused_turn_for_display(session_id, notice=notice, boundary_row_id=boundary_row_id)

    def compact(self, session_id: SessionId, replacement: Sequence[NewMessage], *,
                watermark: Optional[Watermark] = None, carried_tail_count: int = 0,
                lock_holder: Optional[str] = None, model_config_patch: Optional[Mapping[str, JsonValue]] = None,
                carried: Sequence[HeldMessage] = (), coverage: Optional[HeldCoverage] = None,
                held_for_cas: Optional[Sequence[HeldMessage]] = None) -> CompactionResult:
        db = self._require_db()
        dicts = [_message_dict(m) for m in replacement]
        with _refusals(db, session_id):
            active = db.archive_and_compact(session_id, dicts, model_config_patch=None if model_config_patch is None else dict(model_config_patch),
                watermark=None if watermark is None else int(watermark.last_active or 0),
                lock_holder=lock_holder, tail_count=carried_tail_count,
                carried_messages=[_held_dict(m) for m in carried] or None,
                covered_ids=None if coverage is None else [int(i) for i in coverage.covered_ids],
                unresolved_held=None if coverage is None else [_held_dict(m) for m in coverage.unresolved],
                held_for_cas=None if held_for_cas is None else [_held_dict(m) for m in held_for_cas])
        return CompactionResult(active_count=active, rows=tuple(_stamp(m, {}) for m in dicts))

    def rewrite_pruned_rows(self, session_id: SessionId, changes: Sequence[PrunedRowChange], *,
                            model_config_patch: Optional[Mapping[str, JsonValue]] = None,
                            turn_lease_holder: Optional[str] = None,
                            turn_lease_ttl_seconds: float = 300.0) -> PruneRewriteResult:
        db = self._require_db()
        pairs = [(_pruned_original(c), _message_dict(c.replacement)) for c in changes]
        for _, replacement in pairs:
            replacement.pop(DB_ROW_SNAPSHOT, None)
        with _refusals(db, session_id):
            rewritten = db.rewrite_pruned_rows(session_id, pairs, model_config_patch=None if model_config_patch is None else dict(model_config_patch),
                turn_lease_holder=turn_lease_holder, turn_lease_ttl_seconds=turn_lease_ttl_seconds)
        return PruneRewriteResult(rewritten=rewritten,
                                  snapshots=tuple(replacement.get(DB_ROW_SNAPSHOT) for _, replacement in pairs))

    def purge_stale_tool_call_markers(self, *, dry_run: bool = False, backup: bool = True) -> MarkerPurgeReport:
        db = self._require_db()
        with _refusals(db):
            report = db.purge_stale_tool_call_markers(dry_run=dry_run, backup=backup)
        return MarkerPurgeReport(dry_run=report["dry_run"], rows_affected=report["rows_affected"],
                                 row_ids=tuple(MessageId(i) for i in report["row_ids"]),
                                 backup_path=report["backup_path"])

    def set_user_message_content(self, session_id: SessionId, message_id: MessageId, content: JsonValue, display_metadata: Optional[Mapping[str, JsonValue]] = None) -> bool:
        db = self._require_db()
        metadata = dict(display_metadata) if display_metadata is not None else None
        with _refusals(db, session_id):
            return bool(db.set_user_message_content(session_id, message_id, content, metadata))

    def deactivate_message(self, session_id: SessionId, message_id: MessageId) -> bool:
        db = self._require_db()
        with _refusals(db, session_id):
            return bool(db.deactivate_message(session_id, message_id))

    def deactivate_messages_by_display_kind(self, session_id: SessionId, display_kind: str) -> int:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.deactivate_messages_by_display_kind(session_id, display_kind)

    def set_latest_matching_message_display_kind(self, session_id: SessionId, *, role: str, content: str,
                                                 display_kind: str,
                                                 display_metadata: Optional[Mapping[str, JsonValue]] = None) -> bool:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.set_latest_matching_message_display_kind(session_id, role=role, content=content, display_kind=display_kind,
                display_metadata=None if display_metadata is None else dict(display_metadata))

    def set_latest_user_api_content(self, session_id: SessionId, content: JsonValue, api_content: str) -> bool:
        db = self._require_db()
        with _refusals(db, session_id):
            return bool(db.set_latest_user_api_content(session_id, content, api_content))

    def set_message_api_content(self, session_id: SessionId, message_id: MessageId, content: JsonValue,
                                api_content: str) -> bool:
        db = self._require_db()
        with _refusals(db, session_id):
            return bool(db.set_message_api_content(session_id, message_id, content, api_content))

    def record_compression_cooldown(self, session_id: SessionId, until: float, error: Optional[str] = None) -> None:
        db = self._require_db()
        with _refusals(db, session_id):
            db.record_compression_failure_cooldown(session_id, until, error)

    def clear_compression_cooldown(self, session_id: SessionId) -> None:
        db = self._require_db()
        with _refusals(db, session_id):
            db.clear_compression_failure_cooldown(session_id)

    def restore_compression_cooldown(self, session_id: SessionId, snapshot: CooldownSnapshot) -> None:
        db = self._require_db()
        row = {"session_exists": snapshot.present, "cooldown_until": snapshot.until, "error": snapshot.error}
        try:
            with _refusals(db, session_id):
                db.restore_compression_failure_cooldown_row(session_id, row)
        except RuntimeError as exc:
            if isinstance(exc, PersistenceError):
                raise
            raise CooldownRestoreRefused(session_id, str(exc)) from exc

    def set_reaction(self, session_id: SessionId, message_id: MessageId, emoji: Optional[str], *,
                     author: str) -> Optional[tuple[Reaction, ...]]:
        db = self._require_db()
        with _refusals(db, session_id):
            reactions = db.set_message_reaction(session_id, message_id, emoji, author=author)
        if reactions is None:
            return None
        return tuple(Reaction(emoji=str(r.get("emoji") or ""), author=str(r.get("author") or ""), at=float(r.get("at") or 0.0),
                              seen=bool(r.get("seen")))
                     for r in reactions)

    def take_unseen_reactions(self, session_id: SessionId, *, author: str = "user") -> tuple[UnseenReaction, ...]:
        db = self._require_db()
        with _refusals(db, session_id):
            pending = db.take_unseen_reactions(session_id, author=author)
        return tuple(UnseenReaction(row_id=MessageId(p["row_id"]), role=p["role"], emoji=p["emoji"], text=p["text"])
                     for p in pending)

    # ── reads ──

    def read_transcript(self, session_id: SessionId, request: TranscriptRead = TranscriptRead()) -> tuple[TranscriptRow, ...]:
        return self.read_transcript_page(session_id, request).rows

    def read_transcript_page(self, session_id: SessionId, request: TranscriptRead = TranscriptRead()) -> TranscriptPage:
        db = self._require_db()
        with _refusals(db, session_id):
            rows, has_more, next_cursor = get_messages_page(
                db,
                session_id,
                view=request.view,
                limit=request.limit,
                offset=request.offset,
                latest=request.latest,
                after_id=None if request.after_id is None else int(request.after_id),
                before_cursor=request.before_cursor,
                include_ancestors=request.include_lineage,
                tool_preview_chars=request.tool_preview_chars,
                extra_whole_tool_names=request.extra_whole_tool_names,
            )
        return TranscriptPage(
            rows=tuple(_transcript_row(row) for row in rows),
            has_more=has_more,
            next_cursor=next_cursor,
        )

    def active_message_ids(self, session_id: SessionId) -> tuple[MessageId, ...]:
        db = self._require_db()
        with _refusals(db, session_id):
            return tuple(MessageId(i) for i in db.get_active_message_ids(session_id))

    def active_watermark(self, session_id: SessionId) -> Watermark:
        db = self._require_db()
        with _refusals(db, session_id):
            last = db.get_active_message_watermark(session_id)
        return Watermark(MessageId(last) if last else None)

    def count_all(self) -> int:
        db = self._require_db()
        with _refusals(db):
            return db.message_count()

    def display_count(self, session_id: SessionId) -> int:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.display_message_count(session_id)

    def conversation_revision(self, session_id: SessionId, *, include_lineage: bool = False) -> ConversationRevision:
        db = self._require_db()
        with _refusals(db, session_id):
            ids, count, max_id, revision = db.conversation_revision(session_id, include_ancestors=include_lineage)
        return ConversationRevision(lineage_ids=tuple(SessionId(i) for i in ids), active_count=count,
                                    max_active_id=max_id, transcript_revision=revision)

    def read_conversation(self, session_id: SessionId,
                          request: ConversationRequest = ConversationRequest()) -> tuple[ConversationMessage, ...]:
        db = self._require_db()
        with _refusals(db, session_id):
            messages = db.get_messages_as_conversation(session_id, include_ancestors=request.include_lineage,
                include_inactive=request.view is TranscriptView.ALL, repair_alternation=request.repair_alternation,
                include_row_ids=request.include_row_ids, include_compacted=request.view is TranscriptView.DISPLAY)
        return _conversation(messages)

    def read_resume_conversations(self, session_id: SessionId) -> ResumeConversations:
        db = self._require_db()
        with _refusals(db, session_id):
            model, display = db.get_resume_conversations(session_id)
        return ResumeConversations(model=_conversation(model), display=_conversation(display))

    def assert_resume_safe(self, session_id: SessionId, *, max_messages: int, tip_only: bool = False) -> int:
        db = self._require_db()
        with _refusals(db, session_id):
            try:
                return db.assert_resume_safe(session_id, max_messages, tip_only=tip_only)
            except SessionResumeTooLargeError as exc:
                raise ResumeTooLarge(exc.message_count, exc.limit, scope=exc.scope) from exc

    def read_around(self, session_id: SessionId, anchor: MessageId, *, window: int = 5) -> AnchoredWindow:
        db = self._require_db()
        with _refusals(db, session_id):
            around = db.get_messages_around(session_id, anchor, window=window)
        return AnchoredWindow(window=tuple(_message_record(r) for r in around["window"]),
                              before=around["messages_before"], after=around["messages_after"])

    def read_anchored_view(self, session_id: SessionId, anchor: MessageId, *, window: int = 5, bookend: int = 3,
                           keep_roles: Optional[tuple[str, ...]] = ("user", "assistant")) -> AnchoredView:
        db = self._require_db()
        with _refusals(db, session_id):
            view = db.get_anchored_view(session_id, anchor, window=window, bookend=bookend, keep_roles=keep_roles)
        return AnchoredView(
            window=tuple(_message_record(r) for r in view["window"]), before=view["messages_before"],
            after=view["messages_after"], bookend_start=tuple(_message_record(r) for r in view["bookend_start"]),
            bookend_end=tuple(_message_record(r) for r in view["bookend_end"]))

    def find_pr_url_hits(self, session_ids: Sequence[SessionId]) -> tuple[PrUrlHit, ...]:
        db = self._require_db()
        with _refusals(db):
            hits = db.find_pr_url_messages(list(session_ids))
        return tuple(PrUrlHit(session_id=SessionId(h["session_id"]), content=h["content"]) for h in hits)

    def latest_todo_result(self, session_id: SessionId, *, max_chars: int) -> Optional[str]:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.get_latest_todo_result(session_id, max_chars=max_chars)

    def read_session_timeline(self, session_id: SessionId, *, limit: int = 500,
                              after_row_id: int = 0) -> SessionTimeline:
        db = self._require_db()
        with _refusals(db, session_id):
            result = timeline.get_session_timeline(db, session_id, limit=limit, after_row_id=after_row_id)
        page = result["pagination"]
        return SessionTimeline(
            entries=tuple(TimelineEntry(row_id=MessageId(e["row_id"]), preview=e["preview"], timestamp=e["timestamp"])
                          for e in result["entries"]),
            limit=page["limit"], after_row_id=page["after_row_id"], returned=page["returned"], total=page["total"],
            has_more=page["has_more"], next_cursor=page["next_cursor"])

    def read_prompt_page(
        self,
        session_id: SessionId,
        row_id: MessageId,
        *,
        limit: int = 120,
        tool_preview_chars: Optional[int] = None,
        extra_whole_tool_names: frozenset[str] = frozenset(),
    ) -> Optional[PromptPage]:
        db = self._require_db()
        with _refusals(db, session_id):
            result = timeline.get_session_messages_around(
                db, session_id, row_id, limit=limit,
                tool_preview_chars=tool_preview_chars, extra_whole_tool_names=extra_whole_tool_names)
        if result is None:
            return None
        page = result["pagination"]
        return PromptPage(messages=tuple(_transcript_row(r) for r in result["messages"]), row_id=MessageId(page["row_id"]),
                          limit=page["limit"], returned=page["returned"], offset=page["offset"], total=page["total"],
                          has_older=page["has_older"], has_newer=page["has_newer"])

    def read_display_message(
        self,
        session_id: SessionId,
        message_id: MessageId,
        *,
        include_lineage: bool = True,
    ) -> Optional[TranscriptRow]:
        db = self._require_db()
        with _refusals(db, session_id):
            row = get_display_message(db, session_id, int(message_id), include_ancestors=include_lineage)
        return None if row is None else _transcript_row(row)

    def latest_conversation_role(self, session_id: SessionId) -> Optional[str]:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.latest_conversation_role(session_id)

    def latest_dialogue_message(self, session_id: SessionId) -> Optional[str]:
        # Read with the writer connection's 1 s lock wait.
        db = self._require_db()
        with _refusals(db, session_id):
            with db._read_ctx() as conn:
                row = conn.execute(
                    "SELECT content FROM messages"
                    " WHERE session_id = ? AND role IN ('user', 'assistant')"
                    " AND active = 1 AND content IS NOT NULL AND TRIM(content) != ''"
                    " ORDER BY id DESC LIMIT 1",
                    (session_id,)).fetchone()
        return row[0] if row else None

    def message_storage_state(self, message_id: MessageId) -> Optional[MessageStorageState]:
        if not message_id:
            return None
        # Read with the writer connection's 1 s lock wait.
        db = self._require_db()
        with _refusals(db):
            with db._read_ctx() as conn:
                row = conn.execute(
                    f"SELECT m.session_id, m.active, m.compacted, {SUPERSEDED_ORIGINAL_SQL} AS superseded"
                    " FROM messages m WHERE m.id = ?", (message_id,)).fetchone()
        if row is None:
            return None
        return MessageStorageState(session_id=SessionId(row["session_id"]),
                                   visibility=_visibility(row["active"], row["compacted"]), superseded=bool(row["superseded"]))

    def latest_row_id(self, session_id: SessionId, *, role: str = "user", offset: int = 0,
                      require_text: bool = True) -> Optional[MessageId]:
        db = self._require_db()
        with _refusals(db, session_id):
            row_id = db.latest_message_row_id(session_id, role=role, offset=offset, require_text=require_text)
        return None if row_id is None else MessageId(row_id)

    def message_role(self, session_id: SessionId, message_id: MessageId) -> Optional[str]:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.get_message_role(session_id, message_id)

    def resolve_active_row_id(self, session_id: SessionId, message_id: MessageId) -> Optional[MessageId]:
        db = self._require_db()
        with _refusals(db, session_id):
            row_id = db.resolve_active_row_id(session_id, message_id)
        return None if row_id is None else MessageId(row_id)

    def rewritten_held_row_ids(self, session_id: SessionId, held: Sequence[HeldMessage]) -> tuple[MessageId, ...]:
        db = self._require_db()
        with _refusals(db, session_id):
            return tuple(MessageId(i) for i in db.rewritten_held_row_ids(session_id, [_held_dict(m) for m in held]))

    def plan_user_turn_rewind(self, session_id: SessionId, user_ordinal: int, *,
                              warm_history: Optional[Sequence[Mapping[str, Any]]] = None,
                              require_retryable: bool = False, require_composite: bool = False) -> RewindPlan:
        db = self._require_db()
        with _refusals(db, session_id), _rewind_unavailable():
            plan = db.plan_user_turn_rewind(session_id, user_ordinal, warm_history=None if warm_history is None else [dict(m) for m in warm_history],
                require_retryable=require_retryable, require_composite=require_composite)
        return RewindPlan(
            target_row_id=MessageId(plan.target_row_id),
            expected_active_ids=tuple(MessageId(i) for i in plan.expected_active_ids),
            expected_target_content=plan.expected_target_content, scaffold=plan.scaffold, prefix=tuple(plan.prefix),
            durable_prefix=tuple(plan.durable_prefix), live_view=plan.live_view, live_text=plan.live_text,
            durable_user=tuple(plan.durable_user), user_ordinal=plan.user_ordinal)

    def has_platform_message_id(self, session_id: SessionId, platform_message_id: str) -> bool:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.has_platform_message_id(session_id, platform_message_id)

    def has_gateway_input_owner(self, session_id: SessionId, owner: str) -> bool:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.has_gateway_input_owner(session_id, owner)

    def gateway_input_owner_row(self, session_id: SessionId, owner: str) -> Optional[MessageId]:
        db = self._require_db()
        with _refusals(db, session_id):
            row_id = _gateway_input_owner_row(db, session_id, owner)
        return None if row_id is None else MessageId(row_id)

    def latest_conversation_boundary(self, peer: ConversationPeer) -> Optional[int]:
        db = self._require_db()
        with _refusals(db):
            return db.latest_conversation_boundary(peer.session_key, peer.source)

    def read_compression_cooldown(self, session_id: SessionId, at: float) -> Optional[CompressionCooldown]:
        snapshot = self.read_compression_cooldown_snapshot(session_id)
        if snapshot.until is None or float(snapshot.until) <= at:
            return None
        return CompressionCooldown(until=float(snapshot.until), error=snapshot.error)

    def read_compression_cooldown_snapshot(self, session_id: SessionId) -> CooldownSnapshot:
        db = self._require_db()
        with _refusals(db, session_id):
            row = db.get_compression_failure_cooldown_row(session_id)
        if not row["session_exists"]:
            return CooldownSnapshot(present=False)
        return CooldownSnapshot(present=True, until=row["cooldown_until"], error=row["error"])

    def terminal_tool_call_payloads(self, *, since_ts: float) -> Iterator[tuple[str, str]]:
        db = self._require_db()
        with _refusals(db):
            with db._read_ctx() as conn:
                cur = conn.execute(
                    "SELECT session_id, tool_calls FROM messages WHERE role='assistant' AND tool_calls IS NOT NULL "
                    "AND tool_calls LIKE '%terminal%' AND timestamp >= ?",
                    (since_ts,),
                )
                while rows := cur.fetchmany(2000):
                    yield from ((session_id, raw) for session_id, raw in rows)

    def blocked_tool_result_payloads(self, *, since_ts: float) -> Iterator[tuple[str, str, Optional[str], Optional[str]]]:
        db = self._require_db()
        with _refusals(db):
            with db._read_ctx() as conn:
                cur = conn.execute(
                    "SELECT session_id, tool_call_id, tool_name, content FROM messages "
                    "WHERE role='tool' AND tool_call_id IS NOT NULL AND timestamp >= ? "
                    "AND (content LIKE '%BLOCKED%' OR content LIKE '%approval%')",
                    (since_ts,),
                )
                while rows := cur.fetchmany(2000):
                    yield from (tuple(row) for row in rows)

    def has_any_message(self) -> bool:
        db = self._require_db()
        with _refusals(db):
            with db._read_ctx() as conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'").fetchone() is None:
                    return False
                return conn.execute("SELECT 1 FROM messages LIMIT 1").fetchone() is not None

    def spillover_reference_rows(self) -> Iterator[tuple[Optional[str], Optional[str]]]:
        # No row cap: a capped read answered "unknown" past it and the sweep then kept every file for good.
        db = self._require_db()
        with _refusals(db):
            with db._read_ctx() as conn:
                cur = conn.execute(f"SELECT content, api_content FROM messages WHERE {SPILLOVER_SQL_FILTER}")
                while rows := cur.fetchmany(2000):
                    yield from ((content, api_content) for content, api_content in rows)

    def read_snapshot(self) -> ContextManager[ReadCheck]:
        return self._require_db().transcript_read_snapshot()

    def display_index_complete(self, session_id: SessionId) -> bool:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.transcript_display_index_complete( session_id)

    def ensure_display_index(self, session_id: SessionId) -> bool:
        db = self._require_db()
        with _refusals(db, session_id):
            return db._ensure_display_order(session_id)

    def display_generations(self, session_id: SessionId, lineage_ids: Sequence[SessionId]) -> tuple[PagedMessage, ...]:
        db = self._require_db()
        with _refusals(db, session_id):
            found = _display_generations(db, session_id, [str(sid) for sid in lineage_ids])
        return tuple(PagedMessage(message=ConversationMessage.from_openai_message(message), position=int(durable),
                                  durable_id=MessageId(int(durable))) for message, durable in found)

    def transcript_segment_page(self, session_id: SessionId, *, latest: bool, after: Optional[tuple[int, int]], count: int,
                                inclusive: bool = False) -> SegmentPage:
        db = self._require_db()
        with _refusals(db, session_id):
            found, full, edge, start = _segment_page_messages(
                db, session_id, latest=latest, after=None if after is None else (int(after[0]), int(after[1])),
                count=count, inclusive=inclusive)
        return SegmentPage(messages=tuple(PagedMessage(message=ConversationMessage.from_openai_message(message),
                                                       position=int(position), durable_id=MessageId(int(durable)))
                                          for message, (position, durable) in found),
                           full=full, edge=None if edge is None else (int(edge[0]), int(edge[1])), start=start)

    def transcript_handoff_rows(self, shown_ids: Sequence[MessageId], segment_ids: Sequence[SessionId]) -> Mapping[MessageId, tuple[TranscriptRow, ...]]:
        db = self._require_db()
        with _refusals(db):
            found = db.transcript_handoff_rows( [int(i) for i in shown_ids], [str(s) for s in segment_ids])
        return {MessageId(shown): tuple(_transcript_row(row) for row in rows) for shown, rows in found.items()}

    def transcript_handoffs_shown_before(self, session_id: SessionId, before: int, handoffs: Sequence[tuple[Optional[str], JsonValue]]) -> tuple[TranscriptRow, ...]:
        db = self._require_db()
        with _refusals(db, session_id):
            rows = db.transcript_handoffs_shown_before( session_id, before, handoffs)
        return tuple(_transcript_row(row) for row in rows)

    def transcript_tool_calls_before(self, segment_ids: Sequence[SessionId], before_id: MessageId, *, limit: int = 16) -> tuple[tuple[Optional[str], Optional[str]], ...]:
        db = self._require_db()
        with _refusals(db):
            return tuple(db.transcript_tool_calls_before( [str(s) for s in segment_ids], int(before_id), limit))

    def transcript_cursor_state(self, session_id: SessionId, through_id: MessageId, lineage_ids: Sequence[SessionId]) -> tuple[int, int, int]:
        db = self._require_db()
        with _refusals(db, session_id):
            return db.transcript_cursor_state( session_id, int(through_id), [str(s) for s in lineage_ids])


