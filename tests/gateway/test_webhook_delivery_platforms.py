"""Item 2 (Fase 1 sync): the webhook turn's delivery targets survive admission restore.

Upstream v1.0.0 ``tests/gateway/test_webhook_delivery_platforms.py`` drives the full adapter
through ``storage_holder`` / ``webhook_route_authority`` fixtures Thor does not have, so these
tests pin the mechanism at unit level instead: the event field + setter/getter, the bound
session function, and the ``plugin_session`` / ``PluginContext`` exposure. The adapter call
site (``_admit_agent_run``) is covered by the existing ``test_webhook_adapter.py`` run, which
keeps passing with the setter wired in.
"""

from agent.delegation_context import delegated_child_context
from gateway.platforms.event import MessageEvent, MessageType
from gateway.session_context import (
    bound_webhook_delivery_platforms,
    clear_session_vars,
    set_session_vars,
)
from thor_cli.plugin_session import webhook_delivery_platforms
from thor_cli.plugins import PluginContext, PluginManager, PluginManifest


def _event() -> MessageEvent:
    return MessageEvent(text="hi", message_type=MessageType.TEXT)


def test_setter_records_a_single_target():
    event = _event()
    event.set_webhook_delivery_platforms("telegram")
    assert event.webhook_delivery_platforms() == ("telegram",)


def test_setter_drops_log_only_route():
    event = _event()
    event.set_webhook_delivery_platforms("log")
    assert event.webhook_delivery_platforms() == ()


def test_setter_normalizes_deduplicates_and_lowercases():
    event = _event()
    event.set_webhook_delivery_platforms(
        [" Telegram ", "telegram", "DISCORD", "", "log"]
    )
    assert event.webhook_delivery_platforms() == ("telegram", "discord")


def test_setter_records_nothing_for_non_string_values():
    for bad in (None, 42, ["telegram", 1], {"telegram"}):
        event = _event()
        event.set_webhook_delivery_platforms(bad)
        assert event.webhook_delivery_platforms() is None


def test_getter_walks_rewritten_from_chain():
    original = _event()
    original.set_webhook_delivery_platforms("telegram")
    rewritten = _event()
    rewritten._rewritten_from = original
    assert rewritten.webhook_delivery_platforms() == ("telegram",)
    assert _event().webhook_delivery_platforms() is None


def test_bound_function_inside_and_outside_a_turn():
    event = _event()
    event.set_webhook_delivery_platforms("telegram")
    assert bound_webhook_delivery_platforms() is None
    tokens = set_session_vars(platform="webhook", session_key="wh", turn_event=event)
    try:
        assert bound_webhook_delivery_platforms() == ("telegram",)
    finally:
        clear_session_vars(tokens)
    assert bound_webhook_delivery_platforms() is None


def test_plugin_session_inside_and_outside_a_turn():
    event = _event()
    event.set_webhook_delivery_platforms("discord")
    assert webhook_delivery_platforms() is None
    tokens = set_session_vars(platform="webhook", session_key="wh", turn_event=event)
    try:
        assert webhook_delivery_platforms() == ("discord",)
    finally:
        clear_session_vars(tokens)
    assert webhook_delivery_platforms() is None


def test_plugin_session_returns_none_in_a_delegated_child():
    event = _event()
    event.set_webhook_delivery_platforms("telegram")
    tokens = set_session_vars(platform="webhook", session_key="wh", turn_event=event)
    try:
        with delegated_child_context():
            assert webhook_delivery_platforms() is None
        assert webhook_delivery_platforms() == ("telegram",)
    finally:
        clear_session_vars(tokens)


def test_ctx_webhook_delivery_platforms():
    ctx = PluginContext(PluginManifest(name="demo"), PluginManager())
    assert ctx.webhook_delivery_platforms() is None
    event = _event()
    event.set_webhook_delivery_platforms("telegram")
    tokens = set_session_vars(platform="webhook", session_key="wh", turn_event=event)
    try:
        assert ctx.webhook_delivery_platforms() == ("telegram",)
    finally:
        clear_session_vars(tokens)
