"""Real owner parity, safe mode: stable admission IDs, physical history and terminal publication.

Split out of test_managed_worker_lineage.py (rc.17): all 10 lineage cases together blew past
the 600 s per-file cap in rc.16, so the safe-mode cases run here on their own worker. The case
body is unchanged in tests/gateway/fixtures/worker_lineage_case.py.
"""
import pytest

from tests.gateway.fixtures.worker_lineage_case import run_worker_lineage_case


@pytest.mark.parametrize(('mode', 'invariant'), [
    ('safe', invariant) for invariant in ('finish', 'reset', 'rewind')
])
def test_worker_lineage_and_settlement_safe(tmp_path, mode, invariant):
    run_worker_lineage_case(tmp_path, mode, invariant)
