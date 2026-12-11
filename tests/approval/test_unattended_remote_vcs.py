"""Remote repository writes with nobody present to approve them (Thor port of upstream #60056).

A cron job (or a webhook/api_server turn) runs with nobody present to answer a prompt, so it
resolves from ``approvals.<ctx>_mode``; in deny mode a merge, release, GitHub API write or
default-branch push is refused. A turn a person asked for (attended, or their own
``thor chat -q``) runs the same commands as before. A feature-branch push stays ordinary work.

Thor adaptations vs upstream ``tests/approval/test_unattended_remote_vcs.py``: imports are
``tools.*``; env vars are ``THOR_*``; there is no Kanban wake / turn-origin concept in Thor, so
the Kanban tests map to the cron and webhook-platform contexts Thor actually has (a ``-q``
launched by another turn is indistinguishable here — see the item 5 plan note on ``person_asked``).
"""

import pytest

from tools import approval as gate
from tools import approval_context
from tools.approval_remote_vcs import GIT_PUSH_DEFAULT_BRANCH_DESCRIPTION, detect_remote_writes
from gateway.session_context import clear_session_vars, set_session_vars

REMOTE_WRITES = [
    "gh pr merge 60 --squash --delete-branch", "gh -R o/r pr merge 5", "timeout 30 gh pr merge 1",
    "sh -c 'cd repo && gh pr merge 1'", "gh release create v1.0", "gh release delete v1 -y",
    "gh release edit v1 --draft=false", "gh -R o/r release edit v1 --tag v2",
    "gh api -X POST repos/o/r/merges", "gh api --method=DELETE repos/o/r/git/refs/heads/x",
    "gh api repos/o/r/issues -f title=x",
    "gh api graphql -f query='mutation { resolveReviewThread(input:{threadId:\"x\"}) { thread { id } } }'",
    "git push origin main", "git push -u origin HEAD:main", "git push origin :master", "git push origin --delete main",
    "git -C /repo push origin refs/heads/main", "git push --all origin", "git push --mirror",
    # Text that only looks like an exception: a field value, a comment, a push option's value.
    "gh api repos/o/r/issues -f title=graphql", "git push origin main # --dry-run", "git push -o -n origin main",
    "git push origin main -o 'ci --dry-run'", "gh api repos/o/r/issues -f title=x # -X GET",
    "git push origin HEAD:main>/dev/null", "git push origin main 2>&1", "git push --repo=origin main",
    "git push -o ci.skip origin main", "git push origin 2>/dev/null main", "git push 2>&1 origin main",
    "git push origin>/dev/null main",
]
NOT_REMOTE_WRITES = [
    "gh pr view 60", "gh pr list --search merge", "gh release list", "gh release view v1", "gh api repos/o/r/pulls",
    "gh api -X GET repos/o/r/issues -f state=open", "gh api graphql -f query='query { viewer { login } }'",
    "echo 'gh pr merge 5'", "git push origin feature-x", "git push -u origin fix/main-menu", "git push origin main-fix",
    "git push --dry-run origin main", "git pull origin main", "git checkout main", "grep -r 'git push origin main' docs",
    # A quoted GraphQL endpoint is still a read; a remote or option value named main is not a branch.
    "gh api 'graphql' -f query='query { viewer { login } }'", "git push main feature-x",
    # Local-only stash (thor_cli/update_cmd_stash.py): not a remote write.
    "git stash push -m backup", "git stash push --include-untracked",
    "git push --push-option main origin feature-x", "git push origin -o main feature-x",
]


@pytest.mark.parametrize("command", REMOTE_WRITES)
def test_remote_writes_are_detected(command):
    assert detect_remote_writes(command)


@pytest.mark.parametrize("command", NOT_REMOTE_WRITES)
def test_reads_and_feature_branch_pushes_are_not_remote_writes(command):
    assert detect_remote_writes(command) == []


def test_a_long_run_of_redirections_reads_in_one_pass():
    """Each `2>x` has one reading: an ambiguous grammar would take exponential time on this."""
    assert detect_remote_writes("git push " + "2>x " * 200 + "origin feature-x") == []
    assert detect_remote_writes("git push " + "2>x " * 200 + "origin main")


def _clear_env(monkeypatch):
    for name in ("THOR_CRON_SESSION", "THOR_SINGLE_QUERY_SESSION", "THOR_GATEWAY_SESSION",
                 "THOR_EXEC_ASK", "THOR_SESSION_PLATFORM", "THOR_YOLO_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(approval_context, "_get_approval_mode", lambda: "manual")


@pytest.fixture
def cron_turn(monkeypatch):
    """A turn cron started: no approval surface, resolves from approvals.cron_mode."""
    _clear_env(monkeypatch)
    monkeypatch.setattr(approval_context, "_get_cron_approval_mode", lambda: "deny")
    tokens = set_session_vars(cron_session="1")
    try:
        yield
    finally:
        clear_session_vars(tokens)


@pytest.fixture
def webhook_turn(monkeypatch):
    """A turn on an unattended platform (webhook): resolves from approvals.unattended_mode."""
    _clear_env(monkeypatch)
    monkeypatch.setattr(approval_context, "_get_unattended_approval_mode", lambda: "deny")
    tokens = set_session_vars(platform="webhook")
    try:
        yield
    finally:
        clear_session_vars(tokens)


def test_cron_refuses_a_merge_and_a_default_branch_push(cron_turn):
    for command in ("gh pr merge 60 --squash --delete-branch", "git push origin main"):
        result = gate.check_all_command_guards(command, "local")
        assert result["approved"] is False, command
        assert "approvals.cron_mode" in result["message"]
        assert result.get("status") != "pending_approval"
    # A feature-branch push is ordinary work: it still runs.
    assert gate.check_all_command_guards("git push origin feature-x", "local")["approved"] is True


def test_cron_resolves_flagged_code_without_a_card(cron_turn):
    """No approval card nobody can answer: execute_code and a flagged command deny at once."""
    code = gate.check_execute_code_guard(
        "import subprocess\nsubprocess.run(['gh', 'pr', 'merge', '1'])", "local")
    assert code["approved"] is False and code.get("status") != "pending_approval"
    flagged = gate.check_all_command_guards("rm -rf /tmp/some-dir", "local")
    assert flagged["approved"] is False and flagged.get("status") != "pending_approval"


def test_unattended_mode_approve_trusts_the_webhook_turn(webhook_turn, monkeypatch):
    monkeypatch.setattr(approval_context, "_get_unattended_approval_mode", lambda: "approve")
    assert gate.check_all_command_guards("gh pr merge 60 --squash", "local")["approved"] is True


def test_interactive_cli_push_runs_unprompted(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("THOR_INTERACTIVE", "1")
    asked = []
    result = gate.check_all_command_guards(
        "git push origin main", "local", approval_callback=lambda *a, **k: asked.append(a))
    assert result["approved"] is True and not asked


def test_an_allowlisted_rule_key_lets_the_unattended_turn_run_it(cron_turn, monkeypatch):
    monkeypatch.setattr(gate, "_permanent_set", lambda: {GIT_PUSH_DEFAULT_BRANCH_DESCRIPTION})
    assert gate.check_all_command_guards("git push origin main", "local")["approved"] is True
    assert gate.check_all_command_guards("gh pr merge 3", "local")["approved"] is False
    # The push's key does not carry a merge chained to it.
    assert gate.check_all_command_guards("git push origin main && gh pr merge 3", "local")["approved"] is False


def test_a_persons_own_single_query_run_merges_and_pushes_as_before(monkeypatch):
    """`thor chat -q` is a request a person typed: only a turn Thor started refuses remote writes."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("THOR_INTERACTIVE", "1")
    monkeypatch.setenv("THOR_SINGLE_QUERY_SESSION", "1")
    monkeypatch.setattr(approval_context, "_get_single_query_approval_mode", lambda: "deny")
    for command in ("gh pr merge 60 --squash --delete-branch", "git push origin main"):
        assert gate.check_all_command_guards(command, "local")["approved"] is True, command
    # Its dangerous-command handling is unchanged: still the single_query_mode deny.
    assert gate.check_all_command_guards("rm -rf /tmp/some-dir", "local")["approved"] is False
