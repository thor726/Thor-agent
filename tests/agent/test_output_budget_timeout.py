"""Item 7 (Fase 1 sync): ``agent.output_budget_timeout`` (verbatim upstream v1.0.0 module).

Output-budget stale-timeout scaling for multi-hop non-streaming API calls; Thor had no such
module. Pure functions, no Thor state involved.
"""

from agent.output_budget_timeout import (
    OUTPUT_BUDGET_HOP_TOKENS,
    output_budget_hops,
    output_budget_stale_multiplier,
)


def test_single_hop_fits_the_cap():
    assert OUTPUT_BUDGET_HOP_TOKENS == 32_768
    assert output_budget_hops(1) == 1
    assert output_budget_hops(32_768) == 1
    assert output_budget_hops(0) == 1


def test_hops_are_an_upper_bound():
    assert output_budget_hops(32_769) == 2
    assert output_budget_hops(65_536) == 2
    assert output_budget_hops(100_000) == 4


def test_non_int_budgets_count_as_one_hop():
    assert output_budget_hops(None) == 1
    assert output_budget_hops("100000") == 1
    assert output_budget_hops(True) == 1


def test_multiplier_reads_extra_body_max_output_tokens():
    assert output_budget_stale_multiplier({}) == 1
    assert output_budget_stale_multiplier({"extra_body": {"max_output_tokens": 100_000}}) == 4
    assert output_budget_stale_multiplier({"extra_body": {}}) == 1
    assert output_budget_stale_multiplier(None) == 1
    assert output_budget_stale_multiplier("nope") == 1
