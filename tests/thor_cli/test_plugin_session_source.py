"""Item 7 (Fase 1 sync): ``plugin_session.session_source`` / ``in_delegated_child`` (+ ctx).

Ported from upstream v1.0.0 ``hermes_cli/plugin_session.py``: ``session_source`` reads the
launch policy's ``source`` (Thor already carries it); ``in_delegated_child`` is the public
wrapper around Thor's ``agent.delegation_context`` checks. ``turn_client`` / ``turn_origin`` /
``session_viewers`` / ``fork_origin`` are NOT ported here: Thor stamps no per-turn client or
origin at admission and has no detached forks (Fase 2).
"""

import contextlib
from types import SimpleNamespace

from agent.delegation_context import DELEGATED_CHILD_ENV_MARKER, delegated_child_context
from thor_cli.plugin_session import in_delegated_child, session_source
from thor_cli.plugins import PluginContext, PluginManager, PluginManifest


@contextlib.contextmanager
def _turn_of(tmp_path, monkeypatch, **request):
    """The task-local state a local session's turn runs under (``policy_scope`` sets the same var)."""
    from gateway import session_policy
    monkeypatch.setenv('THOR_HOME', str(tmp_path))
    policy = session_policy.build_policy({'source': 'tui', 'cwd': str(tmp_path), **request}, {'model': {'default': 'm'}})
    token = session_policy._ACTIVE_POLICY.set(policy)
    try:
        yield policy
    finally:
        session_policy._ACTIVE_POLICY.reset(token)


def test_session_source_reads_the_launch_policy(tmp_path, monkeypatch):
    assert session_source() == ""
    with _turn_of(tmp_path, monkeypatch):
        assert session_source() == "tui"
    assert session_source() == ""


def test_in_delegated_child_false_outside_a_child():
    assert in_delegated_child() is False
    assert in_delegated_child(include_subprocesses=True) is False


def test_in_delegated_child_true_inside_a_child(monkeypatch):
    with delegated_child_context():
        assert in_delegated_child() is True
        assert in_delegated_child(include_subprocesses=True) is True


def test_in_delegated_child_subprocess_marker_only_with_flag(monkeypatch):
    monkeypatch.setenv(DELEGATED_CHILD_ENV_MARKER, "1")
    assert in_delegated_child() is False
    assert in_delegated_child(include_subprocesses=True) is True


def test_ctx_session_source_and_in_delegated_child(tmp_path, monkeypatch):
    ctx = PluginContext(PluginManifest(name="demo"), PluginManager())
    assert ctx.session_source() == ""
    assert ctx.in_delegated_child() is False
    with _turn_of(tmp_path, monkeypatch):
        assert ctx.session_source() == "tui"
    with delegated_child_context():
        assert ctx.in_delegated_child() is True


def test_session_source_uses_the_active_policy_not_the_environment(monkeypatch):
    import thor_cli.plugin_session as plugin_session_mod
    monkeypatch.setattr(plugin_session_mod, "_active_policy", lambda: SimpleNamespace(source="tool"))
    assert session_source() == "tool"
    monkeypatch.setattr(plugin_session_mod, "_active_policy", lambda: None)
    assert session_source() == ""
