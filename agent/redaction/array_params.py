"""Array-style query parameters (``token[]=v``, ``token[0]=v``, ``filter[api_key]=v``)
for the strict URL redaction pass.

``agent.redact``'s scalar pattern stops at a literal bracket, so these keys get a pass of
their own. Only bracketed keys after ``?``, ``#`` or ``&`` (also HTML-escaped, ``&amp;``)
count: ``;token[]=0`` and ``token[0]===42`` are statements in program text. Brackets may
also arrive percent-encoded (``filter%5Bapi_key%5D=v``).
"""

import re
from collections.abc import Callable

_SEGMENT = r"[A-Za-z0-9_.~+%-]*"
_KEY_RE = re.compile(
    r"(?:&(?:[Aa][Mm][Pp]|#0*38|#[Xx]0*26);|[?#&])"
    rf"([A-Za-z0-9_.~+%-]+(?:\[(?:{_SEGMENT})\]|%5[Bb](?:{_SEGMENT})%5[Dd])+)=")
_BRACKET_RE = re.compile(rf"\[(?P<plain>{_SEGMENT})\]|%5[Bb](?P<encoded>{_SEGMENT})%5[Dd]")
# The scalar pattern's value rule: an apostrophe followed by a token character belongs to the value,
# any other one closes a quoted URL. Possessive, so a long value stores no state per character.
_VALUE_RE = re.compile(r"[^#&;\s\"'<>]*(?:'[A-Za-z0-9_~+%-][^#&;\s\"'<>]*)*+")


def _key_segments(key: str) -> list[str]:
    """``filter[api_key]`` -> ``[filter, api_key]``; empty and numeric segments name no field."""
    base = _BRACKET_RE.split(key, maxsplit=1)[0]
    segments = [base]
    for match in _BRACKET_RE.finditer(key):
        segment = match.group("plain")
        if segment is None:
            segment = match.group("encoded")
        if segment and not segment.isdigit():
            segments.append(segment)
    return segments


def mask_array_params(text: str, is_sensitive: Callable[[str], bool]) -> str:
    """Replace the value of each array parameter whose key ``is_sensitive`` with ``***``.

    Any segment may name the credential: the base (``api_key[]``, ``token[0]``) or a nested
    field (``filter[api_key]``). A public parameter's value is not consumed: it can be a URL
    with a credential of its own. The key policy is agent.redact's, passed in so this module
    never imports the facade back.
    """
    parts, pos = [], 0
    while key := _KEY_RE.search(text, pos):
        end = key.end()
        parts.append(text[pos:end])
        if any(is_sensitive(segment) for segment in _key_segments(key.group(1))) \
                and (value := _VALUE_RE.match(text, end)):
            parts.append("***")
            end = value.end()
        pos = end
    return "".join(parts) + text[pos:]
