"""The memory-bearing review prompts carry the evidence-grounding rule; the skill prompt does not.

Without it the review fork saved guesses (trait inferences, a one-off "make it shorter" turned
into "user prefers concise responses") as durable memory.
"""

from agent.background_review import _COMBINED_REVIEW_PROMPT, _MEMORY_REVIEW_PROMPT, _SKILL_REVIEW_PROMPT

_RULE_MARKERS = ("GROUNDED in this conversation", "never turn a one-off request into a standing preference")


def test_grounding_rule_is_in_both_memory_prompts_and_not_the_skill_prompt():
    for marker in _RULE_MARKERS:
        assert marker in _MEMORY_REVIEW_PROMPT
        assert marker in _COMBINED_REVIEW_PROMPT
        assert marker not in _SKILL_REVIEW_PROMPT


_CREDENTIAL_MARKERS = ("Never write a password, token, key, or login header into a skill",
                       "environment variable or an argument")


def test_credential_rule_is_in_both_skill_prompts_and_not_the_memory_prompt():
    """A credential the conversation used must not be persisted into a skill or script; the review
    writes only the environment variable / argument it is taken from at run time."""
    for marker in _CREDENTIAL_MARKERS:
        assert marker in _SKILL_REVIEW_PROMPT
        assert marker in _COMBINED_REVIEW_PROMPT
        assert marker not in _MEMORY_REVIEW_PROMPT
