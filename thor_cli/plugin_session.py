"""The session a plugin hook or tool is running for, read from the turn's task-local context.

Plugin hooks and tools run in the gateway process, whose own cwd is the install root and is shared
by every session (it is never ``os.chdir``-ed). These read the calling session's key, client surface
and recorded working directory instead.
"""
from __future__ import annotations

import os


def _active_policy():
    from gateway.session_policy import active_policy
    return active_policy()


def session_key() -> str:
    """Route key of the session whose turn is running in this context, ``""`` outside one."""
    from gateway.session_context import get_session_env
    return get_session_env("THOR_SESSION_KEY", "")


def session_surface() -> str:
    """``cli``/``tui``/``desktop``/``acp`` for a local session's turn, the messaging platform
    (``telegram``, ``discord``, ...) for a chat's turn, ``""`` outside any session."""
    policy = _active_policy()
    if policy is not None:
        return policy.platform
    from gateway.session_context import get_session_env
    return get_session_env("THOR_SESSION_PLATFORM", "")


def session_client() -> dict | None:
    """The client that created the calling local session, as it declared itself on ``session.create``:
    a copy of ``{"name": ..., "version": ...}`` (``version`` only when sent). ``None`` outside a local
    session, for a messaging chat, and for a client that sent no ``client`` (Ink, Desktop, the CLI and
    ACP today). A label the client chose, not an authentication: never grant anything on it.
    Under ``plugins.isolation: host`` the plugin's own process has no session context; read
    ``info["client"]`` in a prompt section there."""
    from gateway.session_client import policy_client
    return policy_client(_active_policy())


def session_cwd() -> str:
    """The calling session's recorded working directory (a local session's workspace, else the
    profile's terminal cwd), ``""`` when it has none. Never the gateway process's own cwd.
    In ingress hooks (``pre_gateway_dispatch``), which run before any session, it is the profile's
    terminal cwd, not the workspace of the session the message will reach."""
    from agent.runtime_cwd import scope_terminal_cwd, scoped_session_cwd
    policy = _active_policy()
    return scoped_session_cwd() or (policy.cwd if policy is not None else "") or scope_terminal_cwd().strip()


def context_surface(manager) -> str:
    """``session_surface()`` for a plugin context: the classic CLI process itself is ``cli``."""
    return "cli" if manager._cli_ref is not None else session_surface()


def context_cwd(manager) -> str:
    """``session_cwd()`` for a plugin context: the classic CLI process keeps its launch directory."""
    return os.getcwd() if manager._cli_ref is not None else session_cwd()


def _in_delegated_child() -> bool:
    """A delegated child runs in a copy of its parent turn's context (stamp and session vars
    included), yet no admission of its own executes there: the turn's facts are not the child's."""
    from agent.delegation_context import is_delegated_child_context
    return is_delegated_child_context()


def webhook_delivery_platforms() -> tuple[str, ...] | None:
    """The targets the running webhook turn delivers to: ``("telegram",)``,
    ``("github_comment",)``. ``()`` for a route that only logs (``deliver: log``). ``None`` for
    every turn no webhook route produced, outside a turn, in a delegated child, and in a managed
    worker. Only target names: never secrets, chat ids, thread ids or the route's other delivery
    settings, and never read from the webhook subscription or config files. Use it to skip a
    notification of your own when the webhook turn already delivers to your platform. Answers
    only inside the gateway process: under ``plugins.isolation: host`` it is always ``None`` in
    the plugin's own process, where ``ctx.webhook_delivery_platforms()`` asks the gateway
    instead."""
    if _in_delegated_child():
        return None
    from gateway.session_context import bound_webhook_delivery_platforms
    return bound_webhook_delivery_platforms()


def session_source() -> str:
    """The label the calling session was created with: its launch policy's ``source``. ``cli``,
    ``tui``, ``gui`` or ``acp`` for a chat opened in that client, ``tool`` for a run a third-party
    integration launched (``thor chat --source tool``), ``oneshot`` for a finite ``chat -q`` /
    ``-z`` run; any other non-empty value is a label Thor gives a session it starts itself. It is a
    launch label, not proof that a person is waiting. ``""`` says only that no launch policy is
    bound: outside a session, for a person's messaging chat turn and for a cron run
    (``current_cron_execution`` names that one). A delegated child runs in its parent turn's context
    and reads the parent session's label. Never read from ``os.environ``."""
    policy = _active_policy()
    return policy.source if policy is not None else ""


def in_delegated_child(*, include_subprocesses: bool = False) -> bool:
    """``True`` while the calling code runs for a ``delegate_task`` child. With
    ``include_subprocesses=True``, also ``True`` in a process a delegated child started (Thor marks
    that process's environment)."""
    from agent.delegation_context import is_delegated_child_context, is_delegated_child_process_context
    return is_delegated_child_process_context() if include_subprocesses else is_delegated_child_context()
