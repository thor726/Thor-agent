"""Construction guard (sync 3a-3): application code opens a profile store only
through ``persistence_assembly`` (``open_persistence`` for the shared writer,
``open_persistence_reader`` for an owned read-only handle), never by
constructing ``SessionDB`` directly.

Exceptions, each with its reason:
- ``persistence_assembly.py`` — the door itself; its reader backend constructs
  the owned read-only ``SessionDB`` behind the handle.
- ``persistence/sqlite/state/registry.py`` — the shared-store factory the door binds through
  (one registry reference per handle).
- ``thor_cli/session_recovery.py`` — builds a fresh destination database at an
  arbitrary output path for offline recovery; that file is not a profile
  store, so neither door can name it.
- ``evals/`` and test trees — probe/fixture scripts constructing stores on
  arbitrary files (delivery.db, per-session tmp DBs, schema fixtures); they
  are not application code and several targets are not profile stores.
"""

import ast
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWLIST = {
    "persistence_assembly.py",
    "persistence/sqlite/state/registry.py",
    "thor_cli/session_recovery.py",
}
SKIP_DIRS = {"tests", "evals", ".git", "__pycache__", "node_modules"}


def _direct_constructions(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name == "SessionDB":
            lines.append(node.lineno)
    return lines


def test_no_direct_sessiondb_construction_outside_allowlist():
    offenders = []
    tracked = subprocess.check_output(
        ["git", "ls-files", "*.py"], cwd=ROOT, text=True).splitlines()
    for name in tracked:
        rel = Path(name)
        if SKIP_DIRS & set(rel.parts) or "tests" in rel.parts:
            continue
        if name in ALLOWLIST:
            continue
        for line in _direct_constructions(ROOT / rel):
            offenders.append(f"{name}:{line}")
    assert offenders == [], (
        "direct SessionDB construction outside the persistence door "
        f"(use open_persistence/open_persistence_reader): {offenders}"
    )
