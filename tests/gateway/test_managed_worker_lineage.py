"""Real owner parity: stable admission IDs, physical history and terminal publication.

Normal + managed modes only; the safe-mode cases live in test_managed_worker_lineage_safe.py.
The file was split (rc.17) because all 10 cases together blew past the 600 s per-file cap in
rc.16 — each case spawns a fresh gateway daemon. The case body is unchanged in
tests/gateway/fixtures/worker_lineage_case.py.
"""
import pytest

from tests.gateway.fixtures.worker_lineage_case import run_worker_lineage_case


@pytest.mark.parametrize(('mode', 'invariant'), [
    (mode, invariant) for mode in ('normal', 'managed')
    for invariant in ('finish', 'reset', 'rewind')
] + [('managed', 'initialization')])
def test_worker_lineage_and_settlement(tmp_path, mode, invariant):
    run_worker_lineage_case(tmp_path, mode, invariant)
