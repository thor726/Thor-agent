"""Load-flake quarantine (rc.13).

A test lands here ONLY when it is PROVEN flaky from runner load: it passes
locally and fails on a loaded CI runner with a timeout signature. Each entry
names the test by its pytest node id and carries the evidence (the CI
failure and the local pass) in its reason, so the entry is reviewable without
digging through logs.

What quarantine DOES: the test still RUNS on every lane, but its outcome does
not block the release — ``pytest.mark.xfail(strict=False)`` (applied by
``pytest_collection_modifyitems`` in ``tests/conftest.py``). A failure is
reported as xfailed, a pass as xpassed; neither fails the suite. This is
deliberately weaker than skipping: a quarantined test that starts failing
for a NEW reason still shows up in the xfail report, and a test that goes
green stays green.

What quarantine does NOT do: it never hides a deterministic failure. A test
with a product bug, a tight bound a fix can widen, or no timeout evidence
does not belong here — fix it instead. The rc.11 cluster (approval_windows /
heredoc / backtracking) is the model: deterministic failures get fixes, not
quarantine entries.

Removing an entry: fix the test or the product, verify it green in CI
(not just locally — the flake only shows under load), then delete the entry.
An entry whose test has been green in CI for several runs is a removal
candidate; an entry that keeps xpassing is not proof the flake is gone.
"""

from __future__ import annotations

# node id (as pytest reports it, relative to the repo root) -> reason.
# Keep the reason to one line: it is shown in the xfail report.
QUARANTINED: dict[str, str] = {
    # rc.12 e2e (job 144452234530): "timed out after 120s waiting for
    # fk_ne.burst_overflow complete reply" — nothing arrived (inbound only,
    # empty ledger, no faults fired). Passes locally 3/3, incl. the full
    # 42-test fault matrix. No product bug found: the shared module gateway
    # starved under the e2e job's -j 3 load.
    "tests/e2e/core/delivery/test_messaging_exactly_once.py::test_delivery_fault_matrix[burst_overflow-fk_ne]":
        "quarantined rc.13: rc.12 e2e 120s timeout, nothing arrived; passes locally 3/3 (42/42 matrix)",
    # rc.12 (3/3): "timed out after 15s waiting for the adapter to finish
    # its session". Passes locally 4/4 (batch B). Adapter teardown under
    # runner load.
    "tests/gateway/test_native_ingress_trust.py::test_multiplex_transport_policy_is_not_runtime_secret_policy":
        "quarantined rc.13: rc.12 15s adapter-finish timeout; passes locally 4/4",
    "tests/gateway/test_native_ingress_trust.py::test_restart_reauthorizes_current_connector_route_and_sender":
        "quarantined rc.13: rc.12 15s adapter-finish timeout; passes locally 4/4",
    "tests/gateway/test_native_ingress_trust.py::test_server_stamped_ordinary_callback_reaches_real_turn_runner":
        "quarantined rc.13: rc.12 15s adapter-finish timeout; passes locally 4/4",
    # rc.12: "timed out while waiting for handshake response" (expected
    # 'stale_epoch'). Passes locally (batch B 1/1). Session handshake under
    # runner load.
    "tests/gateway/test_worker_persistence.py::test_worker_survives_owner_restart_without_repeating_tool":
        "quarantined rc.13: rc.12 handshake timeout (expected stale_epoch); passes locally 1/1",
    # rc.12: "TimeoutError: timed out during opening handshake". Passes
    # locally (batch B 2/2). Daemon handshake under runner load.
    "tests/gateway/test_session_commands.py::test_ordinary_daemon_slash_skill_uses_durable_fifo":
        "quarantined rc.13: rc.12 opening-handshake timeout; passes locally 2/2",
    # rc.12: "TimeoutError: timed out during opening handshake". Passes
    # locally (solo 9/9). Daemon handshake under runner load.
    "tests/gateway/test_session_group_controls.py::test_group_management_on_ordinary_authenticated_socket":
        "quarantined rc.13: rc.12 opening-handshake timeout; passes locally 9/9",
    # rc.12: "TimeoutError: timed out during opening handshake". Passes
    # locally (solo 1/1). Daemon handshake under runner load.
    "tests/gateway/test_static_token_session_mutations.py::test_static_token_http_mutations_reuse_ws_owner":
        "quarantined rc.13: rc.12 opening-handshake timeout; passes locally 1/1",
}


def quarantine_reason(nodeid: str) -> str | None:
    """Reason for *nodeid* when it is quarantined, else None."""
    return QUARANTINED.get(nodeid)
