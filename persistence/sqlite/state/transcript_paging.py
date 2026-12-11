"""Canonical transcript page reader: lineage merging, display dedup, legacy
fallback and tool previews behind one page function (v1 sync, 3a-4).

Both the plain row read and the typed repository's page read flow through
``get_messages_page`` so the rules have one source of truth.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from persistence.conversation.messages import TranscriptCursor, TranscriptView
from persistence.core.identity import MessageId, SessionId
from persistence.sqlite.state.common import _lineage_rows_sql, _placeholders
from persistence.sqlite.state.identity import _uid_list
from persistence.sqlite.state.tool_preview import (
    build_tool_preview_select,
    fetch_rows_by_ids_with_preview,
    read_plain_rows_with_preview,
)


def _in_one_read(db, read):
    """``read(conn)`` in one read transaction (inside a ``transcript_read_snapshot``: its transaction)."""
    def run(conn):
        began = not conn.in_transaction
        if began:
            conn.execute("BEGIN")
        try:
            return read(conn)
        finally:
            if began and conn.in_transaction:
                conn.execute("ROLLBACK")
    return db._read_retrying_ioerr(run)


def legacy_display_page_with_cursor(
    db,
    session_id: str,
    *,
    active_clause: str,
    limit: Optional[int],
    offset: int,
    latest: bool,
    before_cursor: Optional[tuple[int, int]] = None,
    tool_preview_chars: Optional[int] = None,
    extra_whole_tool_names: frozenset[str] = frozenset(),
) -> tuple[list[Any], bool, Optional[tuple[int, int]]]:
    """Project a legacy read-only display page plus ``(has_more, (position, durable_id))``."""

    if limit == 0:
        return [], False, None

    representatives: dict[bytes, tuple[int, int]] = {}
    first_seen: dict[bytes, int] = {}
    with db._read_ctx() as conn:
        conn.execute("BEGIN")
        try:
            has_session_index = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
                ("idx_messages_session_id",),
            ).fetchone() is not None
            index_hint = "INDEXED BY idx_messages_session_id" if has_session_index else "NOT INDEXED"
            rows = conn.execute(
                "SELECT id, role, content, timestamp, tool_call_id, tool_calls, tool_name, active, api_content, "
                f"display_kind, display_metadata FROM messages {index_hint} "
                f"WHERE session_id = ?{active_clause} ORDER BY id ASC",
                (session_id,))
            for row in rows:
                if db._is_model_only_row(row):
                    continue
                identity = db._display_identity(db._display_dedupe_key(row))
                first_seen.setdefault(identity, int(row["id"]))
                current = representatives.get(identity)
                candidate = (row["active"], int(row["id"]))
                if current is None or candidate > current:
                    representatives[identity] = candidate
            rows.close()

            ordered = [(first_seen[ident], representatives[ident][1]) for ident in representatives]
            if before_cursor is not None:
                pos, durable = before_cursor
                exact = next((i for i, (fid, rep) in enumerate(ordered) if fid == durable or rep == durable), None)
                end = exact if exact is not None else next((i for i, (fid, _rep) in enumerate(ordered) if fid >= pos), len(ordered))
                start = 0 if limit is None else max(0, end - limit)
                page_entries = ordered[start:end]
                has_more = start > 0
            elif (limit is not None and limit < 0) or offset < 0:
                page_entries = ordered[::-1][offset:][:limit][::-1] if latest else ordered[offset:][:limit]
                has_more = False
            elif latest:
                end = max(0, len(ordered) - offset)
                start = 0 if limit is None else max(0, end - limit)
                page_entries = ordered[start:end]
                has_more = start > 0
            else:
                page_entries = ordered[offset:] if limit is None else ordered[offset:offset + limit]
                has_more = limit is not None and (offset + limit) < len(ordered)

            selected_ids = [rep_id for _fid, rep_id in page_entries]
            selected = {}
            if tool_preview_chars is not None:
                cols_sql, preview_params = build_tool_preview_select(
                    conn, "messages", limit=tool_preview_chars, extra_whole_tool_names=extra_whole_tool_names)
            else:
                cols_sql, preview_params = "*", []
            for start_idx in range(0, len(selected_ids), 900):
                chunk = selected_ids[start_idx:start_idx + 900]
                selected.update({row["id"]: row for row in conn.execute(
                    f"SELECT {cols_sql} FROM messages WHERE session_id = ?{active_clause} "
                    f"AND id IN ({_placeholders(chunk)})",
                    [*preview_params, session_id, *chunk])})
            result_rows = [selected[row_id] for row_id in selected_ids if row_id in selected]
            cursor_key = (page_entries[0][0], page_entries[0][0]) if (latest and has_more and page_entries) else None
            return result_rows, has_more, cursor_key
        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")



_SEGMENT_MAX_ID_SQL = "SELECT MAX(id) FROM messages WHERE session_id = ?"


def _shared_stamps_sql(prefix: list[str]) -> str:
    return (f"SELECT DISTINCT timestamp FROM messages INDEXED BY idx_messages_session WHERE session_id IN "
            f"({_placeholders(prefix)}) AND timestamp BETWEEN ? AND ?")


def _uid_holders_sql(prefix: list[str]) -> str:
    """Earlier-segment rows (any state) that may hold a suffix uid: its ``message_uid``, or any absorbed list
    (parsed in Python, as the dedupe parses it)."""
    return (f"SELECT message_uid, absorbed_message_uids FROM messages WHERE session_id IN ({_placeholders(prefix)}) "
            "AND (message_uid IN (SELECT value FROM json_each(?)) OR absorbed_message_uids IS NOT NULL)")


def _row_uids(row) -> set[str]:
    return {uid for uid in (row["message_uid"], *_uid_list(row["absorbed_message_uids"])) if uid}


def _read_suffix(db, session_ids: list[str], start: int, *, display: bool,
                 active_clause: str) -> Optional[tuple[list[Any], int, set[Any], set[str]]]:
    """In one read: the rows of ``session_ids[start:]`` (with the removed rows' identities for a display
    read), the highest row id of the earlier segments, and which suffix timestamps and uids an earlier
    segment's row (any state) also has. None when a suffix timestamp is not a number (a legacy row): the
    range probe cannot answer for it."""
    suffix, prefix = session_ids[start:], session_ids[:start]

    def read(conn):
        rows = conn.execute(_lineage_rows_sql("*", suffix, active_clause), tuple(suffix)).fetchall()
        if display:
            rows = db._with_removed_identities(rows, suffix, conn)
        stamps = [row["timestamp"] for row in rows]
        if any(type(stamp) not in (int, float) for stamp in stamps):
            return None
        prefix_max = max((conn.execute(_SEGMENT_MAX_ID_SQL, (sid,)).fetchone()[0] or 0 for sid in prefix), default=0)
        shared = {found[0] for found in conn.execute(
            _shared_stamps_sql(prefix), (*prefix, min(stamps), max(stamps)))} if stamps else set()
        uids = set().union(*map(_row_uids, rows))
        shared_uids: set[str] = set()
        if uids:
            for held in conn.execute(_uid_holders_sql(prefix), (*prefix, json.dumps(sorted(uids)))):
                shared_uids |= _row_uids(held) & uids
        return rows, prefix_max, shared, shared_uids

    return _in_one_read(db, read)


def _reach(rows: list[Any], prefix_max: int, shared: set[Any], shared_uids: set[str], members: dict) -> int:
    reached = {row["id"] for row in rows if row["timestamp"] in shared or not _row_uids(row).isdisjoint(shared_uids)}
    reach = max(reached, default=0)
    for ids in members.values():
        if reached.intersection(ids):
            reach = max(reach, *ids)
    return max(prefix_max, reach)


def slice_lineage_rows(
    rows: list[Any],
    first_ids: dict[int, int],
    sort_positions: dict[int, int],
    *,
    limit: Optional[int],
    offset: int,
    latest: bool,
    before_cursor: Optional[TranscriptCursor],
) -> tuple[list[Any], bool]:
    """The page of *rows* (one per logical message, in display order) a read asks for, and whether the
    read has more rows beyond it."""
    if before_cursor is not None:
        durable_target = int(before_cursor.durable_id)
        exact = next(
            (idx for idx, row in enumerate(rows) if first_ids.get(row["id"], row["id"]) == durable_target),
            None,
        )
        if exact is not None:
            end = exact
        else:
            end = next(
                (idx for idx, row in enumerate(rows) if sort_positions.get(row["id"], row["id"]) >= before_cursor.position),
                len(rows),
            )
        start = 0 if limit is None else max(0, end - limit)
        return rows[start:end], start > 0
    if (limit is not None and limit < 0) or offset < 0:
        return (rows[::-1][offset:][:limit][::-1] if latest else rows[offset:][:limit]), False
    if latest:
        end = max(0, len(rows) - offset)
        start = 0 if limit is None else max(0, end - limit)
        return rows[start:end], start > 0
    selected = rows[offset:] if limit is None else rows[offset:offset + limit]
    has_more = limit is not None and (offset + limit) < len(rows)
    return selected, has_more


def read_lineage_tail_page(
    db,
    session_ids: list[str],
    *,
    display: bool,
    active_clause: str,
    limit: Optional[int],
    offset: int,
    latest: bool,
    before_cursor: Optional[TranscriptCursor],
) -> Optional[tuple[list[Any], dict[int, int], dict[int, int]]]:
    """``(selected, first_ids, sort_positions)`` of a latest page that has more rows before it, read from
    the newest segments (module docstring); None when only the whole-lineage read can answer it (an
    oldest-first or unbounded read, a page reaching the root). It is cut by the slicer the whole-lineage read
    uses."""
    if not latest or limit is None or limit < 0 or offset < 0:
        return None
    take = 1
    while take < len(session_ids):
        snapshot = _read_suffix(db, session_ids, len(session_ids) - take, display=display,
                                active_clause=active_clause)
        if snapshot is None:
            return None
        rows, prefix_max, shared, shared_uids = snapshot
        first_ids: dict[int, int] = {}
        sort_positions: dict[int, int] = {}
        members: dict = {}
        deduped = db._dedupe_display_generations(rows, drop_removed=display, first_ids=first_ids,
                                              sort_positions=sort_positions, members=members)
        reach = _reach(rows, prefix_max, shared, shared_uids, members)
        tail = [row for row in deduped if sort_positions[row["id"]] > reach]
        # Only a message before the reach can hold a durable id at or below it, and the slicer stops at the
        # first message holding the cursor's: such a cursor may stop on a message the tail does not hold.
        if before_cursor is None or int(before_cursor.durable_id) > reach:
            selected, has_more = slice_lineage_rows(tail, first_ids, sort_positions, limit=limit, offset=offset,
                                                    latest=True, before_cursor=before_cursor)
            if has_more:
                return selected, first_ids, sort_positions
        take *= 2
    return None


def _validate_page_args(
    *,
    after_id: Optional[int],
    latest: bool,
    offset: int,
    include_compacted: bool,
    include_ancestors: bool,
    tool_preview_chars: Optional[int],
    before_cursor: Optional[TranscriptCursor],
    session_ids: list[str],
    view: TranscriptView,
) -> None:
    if after_id is not None and (latest or offset):
        raise ValueError("after_id is incompatible with latest/offset paging")
    if after_id is not None and include_compacted:
        raise ValueError("after_id is incompatible with include_compacted (deduped display reads use offset paging)")
    if after_id is not None and include_ancestors:
        raise ValueError("after_id is incompatible with include_ancestors (merged-lineage reads use offset paging)")
    if tool_preview_chars is not None and (type(tool_preview_chars) is not int or tool_preview_chars <= 0):
        raise ValueError("tool_preview_chars must be a positive int or None")
    if before_cursor is None:
        return
    if before_cursor.view is not view:
        raise ValueError("before_cursor view does not match TranscriptRead.view")
    if not before_cursor.matches_lineage(session_ids):
        raise ValueError("before_cursor does not belong to this session lineage")


def _read_lineage_page(
    db,
    session_ids: list[str],
    *,
    view: TranscriptView,
    display: bool,
    active_clause: str,
    limit: Optional[int],
    offset: int,
    latest: bool,
    before_cursor: Optional[TranscriptCursor],
    with_pagination: bool,
    tool_preview_chars: Optional[int],
    extra_whole_tool_names: frozenset[str],
) -> tuple[list[Any], bool, Optional[TranscriptCursor]]:
    tail_page = read_lineage_tail_page(
        db, session_ids, display=display, active_clause=active_clause,
        limit=limit, offset=offset, latest=latest, before_cursor=before_cursor,
    )
    if tail_page is not None:
        selected, first_ids, sort_positions = tail_page
        has_more = True
    else:
        sql = _lineage_rows_sql("*", session_ids, active_clause)
        fetched = db._display_set(sql, session_ids) if display else db._read_all(sql, session_ids)
        first_ids, sort_positions = {}, {}
        deduped = db._dedupe_display_generations(
            fetched, drop_removed=display, first_ids=first_ids, sort_positions=sort_positions,
        )
        selected, has_more = slice_lineage_rows(
            deduped, first_ids, sort_positions,
            limit=limit, offset=offset, latest=latest, before_cursor=before_cursor,
        )
    next_cursor: Optional[TranscriptCursor] = None
    if with_pagination and latest and has_more and selected:
        oldest_id = int(selected[0]["id"])
        next_cursor = TranscriptCursor.for_lineage(
            position=int(sort_positions.get(oldest_id, oldest_id)),
            durable_id=MessageId(int(first_ids.get(oldest_id, oldest_id))),
            view=view,
            lineage_root=SessionId(session_ids[0]),
        )
    if tool_preview_chars is not None and selected:
        selected_ids = [int(r["id"]) for r in selected]
        selected = db._read_retrying_ioerr(lambda conn: fetch_rows_by_ids_with_preview(
            conn, selected_ids, tool_preview_chars=tool_preview_chars,
            extra_whole_tool_names=extra_whole_tool_names,
        ))
    return selected, has_more if with_pagination else False, next_cursor


def _read_indexed_display_page(
    db,
    session_id: str,
    *,
    limit: Optional[int],
    offset: int,
    latest: bool,
    before_cursor: Optional[TranscriptCursor],
    with_pagination: bool,
    tool_preview_chars: Optional[int],
    extra_whole_tool_names: frozenset[str],
) -> tuple[list[Any], bool, Optional[TranscriptCursor]]:
    want_more = with_pagination and limit is not None and limit >= 0 and offset >= 0
    probe_limit = (limit + 1) if (want_more and limit is not None) else limit

    def _read(conn):
        after_slot: Optional[int] = None
        if before_cursor is not None:
            found = db._transcript_cursor_slot(conn, session_id, int(before_cursor.durable_id))
            after_slot = before_cursor.position if found is None else found
        raw = db._display_rows_from_conn(
            conn, session_id, limit=probe_limit, offset=offset, latest=latest, after=after_slot,
            tool_preview_chars=tool_preview_chars, extra_whole_tool_names=extra_whole_tool_names,
        )
        has_more = want_more and limit is not None and len(raw) > limit
        selected = (raw[-limit:] if latest else raw[:limit]) if (has_more and limit is not None) else raw
        next_cursor: Optional[TranscriptCursor] = None
        if with_pagination and latest and has_more and selected:
            oldest = selected[0]
            durable = db._transcript_durable_firsts(conn, session_id, [oldest])[oldest["id"]]
            next_cursor = TranscriptCursor.for_lineage(
                position=int(oldest["display_order"]),
                durable_id=MessageId(int(durable)),
                view=TranscriptView.DISPLAY,
                lineage_root=SessionId(session_id),
            )
        return selected, has_more, next_cursor

    return _in_one_read(db, _read)


def _read_plain_page(
    db,
    session_id: str,
    *,
    view: TranscriptView,
    active_clause: str,
    limit: Optional[int],
    offset: int,
    latest: bool,
    after_id: Optional[int],
    before_cursor: Optional[TranscriptCursor],
    with_pagination: bool,
    tool_preview_chars: Optional[int],
    extra_whole_tool_names: frozenset[str],
) -> tuple[list[Any], bool, Optional[TranscriptCursor]]:
    before_id = None if before_cursor is None else int(before_cursor.durable_id)
    want_more = with_pagination and limit is not None and limit >= 0 and offset >= 0
    probe_limit = (limit + 1) if (want_more and limit is not None) else limit
    if tool_preview_chars is not None:
        raw = db._read_retrying_ioerr(lambda conn: read_plain_rows_with_preview(
            conn, session_id, active_clause=active_clause, limit=probe_limit, offset=offset,
            latest=latest, after_id=after_id, before_id=before_id,
            tool_preview_chars=tool_preview_chars, extra_whole_tool_names=extra_whole_tool_names,
        ))
    else:
        bound_clause = " AND id > ?" if after_id is not None else (" AND id < ?" if before_id is not None else "")
        params: list[Any] = [session_id]
        if after_id is not None:
            params.append(after_id)
        elif before_id is not None:
            params.append(before_id)
        sql = f"SELECT * FROM messages WHERE session_id = ?{active_clause}{bound_clause} ORDER BY id {'DESC' if latest else 'ASC'}"
        if probe_limit is not None or offset:
            sql += " LIMIT ? OFFSET ?"
            params.extend([-1 if probe_limit is None else probe_limit, offset])
        raw = db._read_all(sql, params)
    if latest:
        raw.reverse()
    has_more = want_more and limit is not None and len(raw) > limit
    selected = (raw[-limit:] if latest else raw[:limit]) if (has_more and limit is not None) else raw
    next_cursor: Optional[TranscriptCursor] = None
    if with_pagination and latest and has_more and selected:
        oldest_id = int(selected[0]["id"])
        next_cursor = TranscriptCursor.for_lineage(
            position=oldest_id,
            durable_id=MessageId(oldest_id),
            view=view,
            lineage_root=SessionId(session_id),
        )
    return selected, has_more, next_cursor


def get_messages_page(
    db,
    session_id: str,
    *,
    view: Optional[TranscriptView] = None,
    include_inactive: bool = False,
    include_compacted: bool = False,
    limit: Optional[int] = None,
    offset: int = 0,
    latest: bool = False,
    after_id: Optional[int] = None,
    before_cursor: Optional[TranscriptCursor] = None,
    include_ancestors: bool = False,
    tool_preview_chars: Optional[int] = None,
    extra_whole_tool_names: frozenset[str] = frozenset(),
    with_pagination: bool = True,
) -> tuple[list[dict[str, Any]], bool, Optional[TranscriptCursor]]:
    """Read one page of messages with optional ``has_more`` and backward ``next_cursor``."""
    if view is not None:
        include_inactive = view is TranscriptView.ALL
        include_compacted = view is TranscriptView.DISPLAY
        effective_view = view
    else:
        effective_view = (
            TranscriptView.ALL if include_inactive
            else (TranscriptView.DISPLAY if include_compacted else TranscriptView.ACTIVE)
        )
    active_clause = db._active_clause(include_inactive, include_compacted)
    session_ids = db._resume_lineage_ids(session_id) if include_ancestors else [session_id]
    _validate_page_args(
        after_id=after_id, latest=latest, offset=offset,
        include_compacted=include_compacted, include_ancestors=include_ancestors,
        tool_preview_chars=tool_preview_chars, before_cursor=before_cursor,
        session_ids=session_ids, view=effective_view,
    )
    if limit == 0:
        return [], False, None

    if len(session_ids) > 1:
        rows, has_more, next_cursor = _read_lineage_page(
            db, session_ids, view=effective_view, display=include_compacted and not include_inactive,
            active_clause=active_clause, limit=limit, offset=offset, latest=latest,
            before_cursor=before_cursor, with_pagination=with_pagination,
            tool_preview_chars=tool_preview_chars, extra_whole_tool_names=extra_whole_tool_names,
        )
    elif include_compacted and not include_inactive and db._ensure_display_order(session_id):
        rows, has_more, next_cursor = _read_indexed_display_page(
            db, session_id, limit=limit, offset=offset, latest=latest,
            before_cursor=before_cursor, with_pagination=with_pagination,
            tool_preview_chars=tool_preview_chars, extra_whole_tool_names=extra_whole_tool_names,
        )
    elif include_compacted:
        legacy_key = None if before_cursor is None else (before_cursor.position, int(before_cursor.durable_id))
        rows, has_more, cursor_key = legacy_display_page_with_cursor(
            db, session_id, active_clause=active_clause, limit=limit, offset=offset,
            latest=latest, before_cursor=legacy_key, tool_preview_chars=tool_preview_chars,
            extra_whole_tool_names=extra_whole_tool_names,
        )
        if not with_pagination:
            has_more, next_cursor = False, None
        else:
            next_cursor = (
                None if cursor_key is None else TranscriptCursor.for_lineage(
                    position=cursor_key[0], durable_id=MessageId(cursor_key[1]),
                    view=effective_view, lineage_root=SessionId(session_id),
                )
            )
    else:
        rows, has_more, next_cursor = _read_plain_page(
            db, session_id, view=effective_view, active_clause=active_clause,
            limit=limit, offset=offset, latest=latest, after_id=after_id,
            before_cursor=before_cursor, with_pagination=with_pagination,
            tool_preview_chars=tool_preview_chars, extra_whole_tool_names=extra_whole_tool_names,
        )
    return (
        [db._row_to_message_dict(row, warn_context="get_messages", summary_flag=True) for row in rows],
        has_more,
        next_cursor,
    )
