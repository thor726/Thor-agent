"""``ProfileIdentityRepository`` on SQLite: the bound store's own profile rekey/purge, with its count dicts mapped to the contract's records and its collision ``ValueError`` raised as ``ProfileIdentityCollision``."""

from __future__ import annotations

from typing import Any, Callable

from persistence.housekeeping.profile_identity import (
    ProfileIdentityCollision, ProfilePurgeCounts, ProfileRekeyCounts,
)

from .._errors import translated

__all__ = ["SQLiteProfileIdentityRepository"]


class SQLiteProfileIdentityRepository:
    """Profile identity rewrite and purge inside the bound profile's ``state.db``.

    ``require_db`` resolves the assembly handle's bound ``SessionDB`` on each
    verb, so the repository binds lazily and refuses after the handle closes.
    """

    def __init__(self, require_db: Callable[[], Any]) -> None:
        self._require_db = require_db

    def rekey_profile(self, old_name: str, new_name: str) -> ProfileRekeyCounts:
        with translated():
            try:
                counts = self._require_db().rekey_profile_state(old_name, new_name)
            except ValueError as exc:
                if "collision" not in str(exc):
                    raise
                raise ProfileIdentityCollision((new_name or "").strip(), str(exc)) from exc
        return ProfileRekeyCounts(**counts)

    def purge_profile(self, profile: str) -> ProfilePurgeCounts:
        with translated():
            counts = self._require_db().purge_profile_state(profile)
        return ProfilePurgeCounts(**counts)
