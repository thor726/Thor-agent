"""``StateMetaRepository`` on SQLite: the ``state_meta`` key/value rows, read and written through the bound store's own ``get_meta``, ``set_meta``, ``replace_meta`` and ``list_meta_prefix``."""

from __future__ import annotations

from typing import Any, Callable, Optional

from persistence.housekeeping.state_meta import StateMetaEntry

from .._errors import translated

__all__ = ["SQLiteStateMetaRepository"]


class SQLiteStateMetaRepository:
    """Core-owned bookkeeping keys of the bound profile's ``state.db``.

    ``require_db`` resolves the assembly handle's bound ``SessionDB`` on each
    verb, so the repository binds lazily and refuses after the handle closes,
    exactly like the dict-shape surface.
    """

    def __init__(self, require_db: Callable[[], Any]) -> None:
        self._require_db = require_db

    def get(self, key: str) -> Optional[str]:
        if not key:
            raise ValueError("state_meta key must be non-empty")
        with translated():
            return self._require_db().get_meta(key)

    def set(self, key: str, value: str) -> None:
        if not key:
            raise ValueError("state_meta key must be non-empty")
        with translated():
            self._require_db().set_meta(key, value)

    def replace(self, key: str, expected: str, value: str) -> bool:
        if not key:
            raise ValueError("state_meta key must be non-empty")
        with translated():
            return self._require_db().replace_meta(key, expected, value)

    def list_prefix(self, prefix: str) -> tuple[StateMetaEntry, ...]:
        if not prefix:
            raise ValueError("state_meta prefix must be non-empty")
        with translated():
            rows = self._require_db().list_meta_prefix(prefix)
        # The store's LIKE folds ASCII case and reads in table order.
        return tuple(StateMetaEntry(key, value) for key, value in rows)
