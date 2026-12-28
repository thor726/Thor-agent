"""``SessionSearch`` on SQLite: message search over the FTS5 and trigram indexes and the recovery of those indexes, through the bound store's search verbs and its schema recovery."""

from __future__ import annotations

import logging
from typing import Any, Callable, Collection, Optional, Sequence

from persistence.conversation.search import SearchContext, SearchHit, SearchIndexRebuildStatus, SearchSort, SenderScope
from persistence.core.identity import MessageId, SessionId

from .._errors import refusals

__all__ = ["SQLiteSessionSearch"]

logger = logging.getLogger("gateway.session")

# The store's sort argument per contract order; relevance is its default rank order.
_SORT = {SearchSort.RELEVANCE: None, SearchSort.NEWEST: "newest", SearchSort.OLDEST: "oldest"}


def _optional_list(values: Optional[Sequence[str]]) -> Optional[list[str]]:
    return None if values is None else list(values)


def _hit(match: dict[str, Any]) -> SearchHit:
    """One store match dict as a hit; keys the projection left out stay unset."""
    message_id = match.get("id")
    session_id = match.get("session_id")
    return SearchHit(
        message_id=MessageId(int(message_id)) if message_id is not None else None,
        session_id=SessionId(session_id) if session_id is not None else None,
        role=match.get("role"), snippet=match.get("snippet"), timestamp=match.get("timestamp"),
        tool_name=match.get("tool_name"), source=match.get("source"), model=match.get("model"),
        session_started=match.get("session_started"),
        context=tuple(SearchContext(row["role"], row["content"]) for row in match.get("context") or ()),
    )


class SQLiteSessionSearch:
    """Message search and index recovery over the bound profile's ``state.db``.

    ``require_db`` resolves the assembly handle's bound ``SessionDB`` on each
    verb, so the repository binds lazily and refuses after the handle closes.
    """

    def __init__(self, require_db: Callable[[], Any]) -> None:
        self._require_db = require_db

    def rebuild_search_index(self) -> int:
        db = self._require_db()
        with refusals(db):
            foreign_holders = db._foreign_state_db_holders()
            if foreign_holders:
                logger.warning(
                    "Skipping Session DB FTS rebuild while foreign processes hold the database or "
                    "WAL sidecars (%s); canonical transcript writes remain available.", foreign_holders)
                return 0
            return db.rebuild_fts()

    def retry_deferred_search_recovery(self) -> bool:
        db = self._require_db()
        with refusals(db):
            return db.retry_deferred_fts_recovery()

    def search_messages(
        self, query: str, *, source_filter: Optional[Sequence[str]] = None,
        exclude_sources: Optional[Sequence[str]] = None, role_filter: Optional[Sequence[str]] = None,
        limit: int = 20, offset: int = 0, sort: SearchSort = SearchSort.RELEVANCE, include_inactive: bool = False,
        fields: Optional[Collection[str]] = None, after_ts: Optional[int] = None, before_ts: Optional[int] = None,
        session_ids: Optional[Sequence[str]] = None, compacted_in_session: Optional[str] = None,
        sender_scope: Optional[SenderScope] = None,
    ) -> tuple[SearchHit, ...]:
        db = self._require_db()
        with refusals(db):
            matches = db.search_messages(
                query, source_filter=_optional_list(source_filter), exclude_sources=_optional_list(exclude_sources),
                role_filter=_optional_list(role_filter), limit=limit, offset=offset, sort=_SORT[sort],
                include_inactive=include_inactive, fields=fields, after_ts=after_ts, before_ts=before_ts,
                session_ids=_optional_list(session_ids), compacted_in_session=compacted_in_session,
                sender_scope=sender_scope)
        return tuple(_hit(match) for match in matches)

    def any_term_query(self, query: str) -> Optional[str]:
        db = self._require_db()
        return db._or_relaxed_query(db._sanitize_fts5_query(query or ""))

    def search_index_rebuild_status(self) -> Optional[SearchIndexRebuildStatus]:
        db = self._require_db()
        with refusals(db):
            status = db.fts_rebuild_status()
        return None if status is None else SearchIndexRebuildStatus(total=status["total"], indexed=status["indexed"])
