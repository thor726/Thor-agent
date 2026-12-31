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
    "gh release new v1.0", "gh -R o/r release new v1.0",  # gh's alias of `release create`
    # Destructive and administrative subcommands; `remove` is gh's alias of `delete`.
    "gh repo delete o/r --yes", "gh repo edit o/r --visibility public", "gh repo archive o/r -y",
    "gh repo rename new-name", "gh -R o/r repo edit --enable-wiki=false",
    "gh secret set TOKEN --body x", "gh secret delete TOKEN", "gh secret remove TOKEN",
    "gh secret --env prod set TOKEN", "gh variable set NAME --body x", "gh variable delete NAME",
    "gh variable remove NAME", "gh issue delete 5 --yes", "gh issue transfer 5 o/other",
    "gh workflow run ci.yml", "gh workflow -R o/r run ci.yml --ref main", "gh run rerun 123 --failed",
    "gh run cancel 123", "cd repo && gh repo delete o/r --yes", "timeout 30 gh workflow run ci.yml",
    "gh workflow -R run-llama/llama_index run ci.yml", "gh release -R new-org/x new v1",
    "gh release delete-asset v1 app.zip -y", "gh release -R o/r delete-asset v1 a",
    "gh -R o/r release delete-asset v1 app.zip -y", "gh repo unarchive o/r --yes", "gh -R o/r repo unarchive -y",
    "gh run delete 123",
    # A quoted option value before the verb is one word, spaces included.
    "gh secret --env \"production us\" set TOKEN --body x", "gh secret --env 'production us' set TOKEN --body x",
    "gh secret --env=\"production us east\" set TOKEN --body x", "gh secret --env production\\ us set TOKEN --body x",
    "gh secret --env \"a & b\" delete TOKEN", "bash -c 'gh secret --env \"production us\" set TOKEN'",
    "bash -c \"gh secret --env \\\"production us\\\" set TOKEN\"", "bash -c \"gh pr -R \\\"o/r\\\" merge 1\"",
    # The text the rules read has its escapes removed; what looks like a quote then does not hide the verb.
    "gh pr -t a\\\\ merge 5", "gh pr -t \"a\\\\\" merge 5 -b \"x\"", "cd x && gh pr -t it\\'s merge 5 -b 'x y'",
    "cd x && gh pr -t 5\\\" merge 5 -b \"x y\"", "(gh pr -b it\\'s merge 5 -t 'a b')",
    "cd x && gh pr -t it\\'s -b \"a b\" merge 5",
    # A quoted value before the `graphql` endpoint does not hide a mutation.
    "gh api -f query='mutation { a }' graphql", "gh api --jq '.data | keys' graphql -f query='mutation { a }'",
    "gh api -H \"Accept: application/json; charset=utf-8\" graphql -f query='mutation { a }'",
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
    # Reads of the same groups, and the collaboration work unattended jobs do, are not refused.
    "gh repo view o/r", "gh repo list", "gh repo clone o/r", "gh repo create o/new --private",
    "gh secret list", "gh variable list", "gh variable get NAME", "gh issue view 5", "gh issue list --search delete",
    "gh issue create --title t --body b", "gh issue comment 5 --body 'gh issue delete 5'", "gh issue close 5",
    "gh issue edit 5 --add-label bug", "gh pr create --fill", "gh pr comment 5 --body ok",
    "gh pr review 5 --approve", "gh pr edit 5 --title t", "gh pr close 5", "gh label create bug",
    "gh workflow list", "gh workflow view ci.yml", "gh run list --workflow ci.yml", "gh run view 123 --log",
    "gh run watch 123", "gh run download 123", "gh search repos delete", "echo 'gh repo delete o/r'",
    # `-R`'s value before the verb is a repository, also when its owner's name starts like a refused verb.
    "gh workflow -R run-llama/llama_index list", "gh release -R new-org/x view v1", "gh secret -R set-org/x list",
    "gh run -R cancel-org/x list", "gh issue -R delete/x list", "gh repo -R rename-me/x view",
    "gh release -R delete-asset/x view v1", "gh release -R delete-org/x view v1", "gh repo sync owner/fork",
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


def test_cron_refuses_admin_subcommands_but_reviews_and_opens_pull_requests(cron_turn):
    """Deleting a repository, changing a secret or starting a workflow needs a person; reviewing,
    commenting and opening a pull request are what a cron job is for."""
    for command in ("gh repo delete o/r --yes", "gh repo edit o/r --visibility public",
                    "gh secret set TOKEN --body x", "gh variable delete NAME", "gh issue delete 5 --yes",
                    "gh workflow run ci.yml", "gh run rerun 123", "gh release new v1.0",
                    "gh release delete-asset v1 app.zip -y",
                    "gh secret --env \"production us\" set TOKEN --body x"):
        result = gate.check_all_command_guards(command, "local")
        assert result["approved"] is False and "approvals.cron_mode" in result["message"], command
    for command in ("gh pr review 5 --approve", "gh pr comment 5 --body ok", "gh pr create --fill",
                    "gh issue close 5", "gh run view 123 --log", "gh secret list"):
        assert gate.check_all_command_guards(command, "local")["approved"] is True, command


def test_a_run_rerun_key_does_not_carry_a_repository_delete(cron_turn, monkeypatch):
    """Each group has its own rule key, so allowing a job to rerun CI allows nothing else."""
    from tools.approval_remote_vcs import GH_RUN_CONTROL_DESCRIPTION
    monkeypatch.setattr(gate, "_permanent_set", lambda: {GH_RUN_CONTROL_DESCRIPTION})
    assert gate.check_all_command_guards("gh run rerun 123 --failed", "local")["approved"] is True
    for command in ("gh repo delete o/r --yes", "gh workflow run ci.yml", "gh secret set TOKEN --body x",
                    "gh run rerun 123 && gh issue delete 5 --yes"):
        assert gate.check_all_command_guards(command, "local")["approved"] is False, command


def test_an_allowlisted_release_key_still_carries_the_asset_delete(cron_turn, monkeypatch):
    """`gh release delete-asset` answers to the `gh release create/delete` key."""
    from tools.approval_remote_vcs import GH_RELEASE_DESCRIPTION
    monkeypatch.setattr(gate, "_permanent_set", lambda: {GH_RELEASE_DESCRIPTION})
    assert gate.check_all_command_guards("gh release delete-asset v1 app.zip -y", "local")["approved"] is True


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
