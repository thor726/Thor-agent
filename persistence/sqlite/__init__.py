"""SQLite adapters for the persistence contracts, over Thor's live store.

Thor divergence (sync 3a-4): upstream this package also holds the holder,
registry, schema and the ``_state`` split. Thor's holder/writer and registry
stay where they are (``thor_state.py``/``thor_state_*.py``/
``thor_state_registry.py``; the physical move is slice 3a-5), so the modules
here are only the per-domain repository adapters: each implements one
contract protocol by delegating to the bound ``SessionDB`` the assembly
already holds, translating its failures into the contract error family.
"""

from __future__ import annotations
