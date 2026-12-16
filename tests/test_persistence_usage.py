"""Behavior-contract tests for the usage repositories (sync 3a-4).

``handle.usage`` / ``handle.usage_analytics`` are the typed
``UsageRepository`` / ``UsageAnalytics`` over the bound ``SessionDB``.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def home(tmp_path):
    target = tmp_path / "profile-home"
    target.mkdir()
    return target


def _handle(home):
    from persistence_assembly import open_persistence, profile_scope

    return open_persistence(profile_scope(home=home), eager=True)


def test_usage_delta_queue_and_reads(home):
    from persistence.conversation.usage import (
        BillingRoute, TokenCounts, UsageDelta, UsageRepository, UsageTotalsQuery,
    )
    from persistence.core.identity import SessionId

    with _handle(home) as handle:
        handle.create_session("s1", "cli")
        handle.append_message("s1", "user", "hello")
        repo = handle.usage
        assert isinstance(repo, UsageRepository)
        repo.queue_usage(SessionId("s1"), UsageDelta(
            tokens=TokenCounts(input_tokens=100, output_tokens=50),
            api_call_count=1, estimated_cost_usd=0.25,
            route=BillingRoute(model="m1", billing_provider="p1"),
            source="cli"))
        assert repo.flush_usage() is True
        row = handle.get_session("s1")
        assert row["input_tokens"] == 100 and row["output_tokens"] == 50
        route = repo.recent_route(SessionId("s1"))
        assert route is not None and route.route.model == "m1"
        assert route.route.billing_provider == "p1" and route.api_call_count == 1
        totals = repo.usage_totals(UsageTotalsQuery(min_message_count=1))
        assert totals.tokens == 150 and totals.cost_usd == pytest.approx(0.25)
        clock = repo.prompt_cache_clock(SessionId("s1"))
        assert clock is not None and clock.generation == 0
        assert repo.prompt_cache_clock(SessionId("missing")) is None
        assert repo.prompt_cache_generation(SessionId("missing")) == 0


def test_usage_auxiliary_and_billing_route(home):
    from persistence.conversation.usage import TokenCounts
    from persistence.core.identity import SessionId

    with _handle(home) as handle:
        handle.create_session("s1", "cli")
        repo = handle.usage
        repo.record_auxiliary_usage(
            SessionId("s1"), "title", model="m2",
            tokens=TokenCounts(input_tokens=10, output_tokens=5),
            estimated_cost_usd=0.01)
        by_task = repo.auxiliary_usage_by_task(SessionId("s1"))
        assert by_task["title"].tokens.input_tokens == 10
        assert by_task["title"].api_call_count == 1
        repo.set_billing_route(SessionId("s1"), provider="p9", base_url="https://x")
        row = handle.get_session("s1")
        assert row["billing_provider"] == "p9" and row["billing_base_url"] == "https://x"


def test_usage_record_validation():
    from persistence.conversation.usage import TokenCounts, UsageDelta, UsageTotalsQuery

    with pytest.raises(ValueError):
        TokenCounts(input_tokens=-1)
    with pytest.raises(ValueError):
        UsageDelta(api_call_count=-1)
    with pytest.raises(ValueError):
        UsageTotalsQuery(min_message_count=-1)


def test_usage_analytics_reads(home):
    from persistence.conversation.usage import UsageAnalytics

    with _handle(home) as handle:
        handle.create_session("s1", "cli", model="m1")
        handle.append_message("s1", "user", "hello")
        handle.update_token_counts("s1", input_tokens=100, output_tokens=50,
                                   model="m1", billing_provider="p1", api_call_count=1)
        analytics = handle.usage_analytics
        assert isinstance(analytics, UsageAnalytics)
        totals = analytics.session_usage_totals(started_after=0)
        assert totals["total_input"] == 100 and totals["total_sessions"] == 1
        by_model = analytics.session_usage_by_model(started_after=0)
        assert by_model and by_model[0]["model"] == "m1"
        assert analytics.daily_usage(started_after=0)
        assert analytics.session_usage_by_route(started_after=0)
        assert analytics.session_tool_calls_by_route(started_after=0)
        assert analytics.call_usage_by_route(started_after=0)
        assert analytics.auxiliary_usage_by_model_task(started_after=0) == []
        sessions = analytics.insight_sessions(started_since=0)
        assert [row["id"] for row in sessions] == ["s1"]
        assert analytics.insight_sessions(started_since=0, source="cli")
        assert analytics.insight_sessions(started_since=0, source="gateway") == []
        stats = analytics.insight_message_stats(started_since=0)
        assert stats["total_messages"] == 1 and stats["user_messages"] == 1
        assert analytics.insight_tool_result_counts(started_since=0) == []
        assert analytics.insight_model_usage(started_since=0)
