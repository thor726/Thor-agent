"""Head/tail truncation for oversized tool output (terminal, execute_code, MCP results).

The ``*_middle``/``capped_*``/``captured_*`` helpers below are the secret-aware forms: a cut
that would go through a secret moves off it (see ``agent.redaction.cut``), so the part left
shown still reads as a secret to the redaction pass that follows.

One algorithm and one notice wording: 40% head (errors surface early) / 60% tail (the most
recent lines matter most) around a single ``... [<LABEL> TRUNCATED - N <unit> omitted out of
T total] ...`` marker, so downstream code that recognises the marker sees one shape. Limits
live in ``tools/tool_output_limits.py``; line-snapped, path-bearing footers (web/browser,
read_file pagination) are different products and stay separate.
"""

from __future__ import annotations

import re
from typing import Any

from agent.redaction.cut import Hide, clean_cut, hidden_near, join_cut, seal

HEAD_RATIO = 0.4


def truncation_notice(omitted: int, total: int, *, label: str = "OUTPUT", unit: str = "chars") -> str:
    return f"\n\n... [{label} TRUNCATED - {omitted:,} {unit} omitted out of {total:,} total] ...\n\n"


def head_tail_split(budget: int) -> tuple[int, int]:
    """``(head, tail)`` character budgets for ``budget`` total."""
    head = int(budget * HEAD_RATIO)
    return head, budget - head


def truncate_head_tail(text: str, max_chars: int, *, label: str = "OUTPUT") -> str:
    """``text`` unchanged when it fits ``max_chars``; otherwise head + notice + tail (the kept
    text is exactly ``max_chars`` long, the notice rides on top)."""
    if len(text) <= max_chars:
        return text
    head, tail = head_tail_split(max_chars)
    omitted = len(text) - head - tail
    return text[:head] + truncation_notice(omitted, len(text), label=label) + text[-tail:]


_CLIPPED_STDERR_RE = re.compile(r"\n\n\.\.\. \[OUTPUT TRUNCATED - (\d+) chars of stderr omitted\] \.\.\.\n\Z")


def truncate_middle(text: str, max_chars: int, hide: Hide, *, label: str = "OUTPUT") -> str:
    """``truncate_head_tail`` for text that *hide* goes over afterwards: a secret at a cut is
    left out whole and counted as omitted."""
    if len(text) <= max_chars:
        return text
    from agent.redact import redact_exact_values

    text = redact_exact_values(text)
    if len(text) <= max_chars:
        return text
    head, tail = head_tail_split(max_chars)
    start = len(text) - tail
    secret = hidden_near(text, head, hide) or hidden_near(text, start, hide)
    if secret:
        head, start = clean_cut(text, head, hide, keep="head"), clean_cut(text, start, hide, keep="tail")
    notice = truncation_notice(start - head, len(text), label=label)
    return join_cut(text[:head], notice, text[start:], secret, hide)


def capped_spill(raw: str, total_chars: int, limit: int, hide: Hide) -> str:
    """A saved output's text at its size *limit*. The collector writes a little more, to see a
    secret there whole."""
    if total_chars <= limit:
        return raw
    return raw[:clean_cut(raw, limit, hide, keep="head")] + "\n... [spill capped at 5,000,000 chars] ...\n"


def captured_stream(payload: dict[str, Any], name: str) -> str:
    """A code cell's ``stdout`` or ``stderr``, without the part of a secret the runner's clip
    went through."""
    text, after = str(payload.get(name, "")), str(payload.get(f"{name}_after") or "")
    if not after:
        return text
    notice = _CLIPPED_STDERR_RE.search(text) if name == "stderr" else None
    end = notice.start() if notice else len(text)
    from agent.redact import redact_code_output

    shown = seal("", text[:end], after, redact_code_output)
    if not notice:
        return shown
    return shown + notice.group().replace(notice[1], str(int(notice[1]) + end - len(shown)))
