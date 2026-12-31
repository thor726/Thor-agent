"""Direct unit tests for ``agent.anchors.build_anchor_index``.

The anchor index is the mechanically extracted exact-identifier ledger carried
through lean compaction; until now it had no direct unit tests. These pin the
existing categories, the snake_case config-key pattern, delegation ids, the
ranking, and the shared character budget.
"""

from agent.anchors import _LEAN_ANCHOR_BUDGET_CHARS, _LEAN_ANCHOR_HEADING, build_anchor_index


def _section(index: str, label: str) -> str:
    for line in index.splitlines():
        if line.startswith(f"{label}: "):
            return line
    return ""


def test_empty_and_identifier_free_text_have_no_index():
    assert build_anchor_index("") == ""
    assert build_anchor_index("plain prose only, nothing exact to anchor here.") == ""


def test_existing_categories_are_extracted_exactly():
    index = build_anchor_index(
        "Fixed in PR #12345 at commit abcdef1234567 on fix/anchor-keys; "
        "see agent/anchors.py, ping @thor-team, docs at https://example.com/anchors/guide "
        "after a ValueError: bad anchor input"
    )
    assert _LEAN_ANCHOR_HEADING in index
    assert "#12345" in _section(index, "PRs/issues")
    assert "abcdef1234567" in _section(index, "commits")
    assert "fix/anchor-keys" in _section(index, "branches")
    assert "agent/anchors.py" in _section(index, "files")
    assert "@thor-team" in _section(index, "handles")
    assert "https://example.com/anchors/guide" in _section(index, "urls")
    assert "ValueError" in _section(index, "errors")


def test_config_keys_are_captured_in_every_config_context():
    index = build_anchor_index(
        "We set compression.context_hard_ceiling_seconds to 300. "
        "`checkpoint_required` forces micro off; the yaml had micro_compact: true "
        "and prepare_ahead = false. Bare protect_first_n decays after one pass, "
        "and hygiene_failure_cooldown_seconds ladders x1/x3/x9."
    )
    keys = _section(index, "config keys")
    for key in (
        "context_hard_ceiling_seconds",  # dotted path
        "checkpoint_required",  # backticked one-underscore key
        "micro_compact",  # YAML assignment
        "prepare_ahead",  # = assignment
        "protect_first_n",  # bare two-underscore key
        "hygiene_failure_cooldown_seconds",  # bare long key
    ):
        assert key in keys, key


def test_one_underscore_bare_words_do_not_flood_the_index():
    # Ordinary snake_case mentions without a config-key context stay out;
    # only the backticked key is anchored.
    index = build_anchor_index(
        "the file_name and user_id and some_value were mentioned in passing, "
        "but `micro_compact` was the actual setting under discussion."
    )
    keys = _section(index, "config keys")
    assert "micro_compact" in keys
    assert "file_name" not in keys
    assert "user_id" not in keys
    assert "some_value" not in keys


def test_delegation_ids_are_captured():
    index = build_anchor_index(
        "Batch deleg_0123abcd finished; unit deleg_0123abcd-2 and child "
        "subagent-1-deadbeef reported back. A deleg_short or subagent-x-nope is not an id."
    )
    delegations = _section(index, "delegations")
    assert "deleg_0123abcd" in delegations
    assert "deleg_0123abcd-2" in delegations
    assert "subagent-1-deadbeef" in delegations
    assert "deleg_short" not in delegations
    assert "subagent-x-nope" not in delegations


def test_ranking_is_frequency_then_recency_with_literal_counts():
    index = build_anchor_index(
        "alpha_beta_gamma once, delta_epsilon_zeta twice delta_epsilon_zeta, "
        "eta_theta_iota once at the end"
    )
    keys = _section(index, "config keys")
    # Most frequent first (with its literal count), then the most recent tie.
    assert keys.index("delta_epsilon_zeta(x2)") < keys.index("eta_theta_iota")
    assert keys.index("eta_theta_iota") < keys.index("alpha_beta_gamma")


def test_synthetic_bank_config_keys_survive_an_identifier_flood_within_budget():
    """A bank full of distinct long snake_case identifiers must not evict the
    config keys under discussion, and the whole index stays within budget."""
    bank = (
        "Set compression.context_hard_ceiling_seconds to 300; "
        "`checkpoint_required` forces micro off; micro_compact: true was set.\n"
        + "\n".join(f"identifier_number_{i}_value mentioned once" for i in range(200))
        + "\ncontext_hard_ceiling_seconds again at the end"
    )
    index = build_anchor_index(bank)
    keys = _section(index, "config keys")
    assert "context_hard_ceiling_seconds" in keys
    assert "checkpoint_required" in keys
    assert "micro_compact" in keys
    # Cap: at most 40 config-key entries however large the bank.
    assert keys.count("identifier_number_") <= 37
    # Shared budget: heading + sections + footer stay bounded.
    assert len(index) <= _LEAN_ANCHOR_BUDGET_CHARS + 300


def test_budget_drops_later_sections_instead_of_overflowing():
    bank = "\n".join(f"https://example.com/some/long/path/{i}/page" for i in range(200))
    bank += "\n" + "\n".join(f"#{10000 + i}" for i in range(200))
    bank += "\n" + "\n".join(f"some/deeply/nested/module_{i}/file_name_{i}.py" for i in range(200))
    index = build_anchor_index(bank)
    assert len(index) <= _LEAN_ANCHOR_BUDGET_CHARS + 300
