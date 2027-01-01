"""Hide secrets in the lines a patch quotes back.

``read_file`` hides credentials, but a patch returns lines of the same file
to the model in three places: the "Did you mean" hint after a miss, the list
of locations when several matches make an edit ambiguous, and the diff after
an edit. Those lines go through ``read_file``'s redactor with the same
settings for that file, before any line number or diff marker goes in front:
a marker there would defeat a rule anchored at the line start. Matching and
writing still use the real content, and a file without secrets gets the same
output as before.
"""

import difflib
import logging
import re
from collections.abc import Callable, Iterable
from functools import partial
from itertools import groupby

logger = logging.getLogger(__name__)

# Only a file holding one of these is hidden whole: lines from the middle of
# a key block show no marker of their own.
_KEY_CUES = ("PRIVATE KEY", "Private-Lines:")
_ALL_HIDDEN = "***"
_HUNK_RE = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_ROW_ENDS = "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"


def _redactor():
    # Lazy: agent.redact reads security.redact_secrets when first imported,
    # and fuzzy_match stays importable without the redaction chain.
    from agent import redact

    return redact


def _file_view(path: str) -> Callable[[str], str]:
    """What ``read_file`` does to the text of ``path``."""
    redact = _redactor()
    return partial(
        redact.redact_sensitive_text,
        file_read=True,
        secret_file=redact._is_secret_file_arg(path),
    )


def _in_place(lines: list[str], hide: Callable[[str], str]) -> list[str]:
    """``lines`` hidden together, one shown line for each: a block the view
    folds into one line shows that line in every place it covers, so line
    numbers and diff hunks stay true."""
    text = "\n".join(lines)
    view = hide(text)
    if view == text:
        return lines
    shown = view.split("\n")
    if len(shown) == len(lines):
        return shown
    # Only the part between the same head and tail is aligned: that costs the
    # square of the repeated lines, so a long repetitive file must not pay it
    # for the part that did not change.
    head = _same_start(lines, shown)
    tail = _same_start(lines[head:][::-1], shown[head:][::-1])
    middle, whole = lines[head : len(lines) - tail], lines
    shown = shown[head : len(shown) - tail]
    placed = list(middle)
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, middle, shown
    ).get_opcodes():
        if tag != "equal" and i2 - i1 == j2 - j1:
            placed[i1:i2] = shown[j1:j2]
        elif tag != "equal":
            placed[i1:i2] = [shown[j1] if j2 - j1 == 1 else _ALL_HIDDEN] * (i2 - i1)
    return whole[:head] + placed + whole[len(whole) - tail :]


def _same_start(a: list[str], b: list[str]) -> int:
    return next(
        (i for i, (left, right) in enumerate(zip(a, b)) if left != right),
        min(len(a), len(b)),
    )


class ShownLines:
    """The lines of one file as a patch may quote them. Only the runs asked
    for are hidden, unless the file holds a private key block. Raises when
    hiding fails: the caller then shows nothing."""

    def __init__(
        self, lines: list[str], path: str, content: str, *, ends: bool = False
    ):
        """``ends``: each line still carries its line end, which is left out
        of what is shown."""
        self._lines, self._hide, self._ends = lines, _file_view(path), ends
        self._whole = (
            _in_place(self._raw(0, len(lines)), self._hide)
            if any(cue in content for cue in _KEY_CUES)
            else None
        )

    def _raw(self, start: int, end: int) -> list[str]:
        if self._ends:
            return [_split_end(row)[0] for row in self._lines[start:end]]
        return self._lines[start:end]

    def run(self, start: int, end: int) -> list[str]:
        """Lines ``start`` to ``end`` (exclusive), hidden."""
        if self._whole is not None:
            return self._whole[start:end]
        return _in_place(self._raw(start, end), self._hide)

    def some(self, numbers: Iterable[int]) -> dict[int, str]:
        """The lines at ``numbers``, neighbours hidden together."""
        shown: dict[int, str] = {}
        for _, group in groupby(
            enumerate(sorted(set(numbers))), key=lambda pair: pair[1] - pair[0]
        ):
            run = [number for _, number in group]
            shown.update(zip(run, self.run(run[0], run[-1] + 1), strict=True))
        return shown


def _split_end(row: str) -> tuple[str, str]:
    at = len(row) - (2 if row.endswith("\r\n") else int(bool(row) and row[-1] in _ROW_ENDS))
    return row[:at], row[at:]


def _hunk_start(start: str, count: str | None) -> int:
    return int(start) - (0 if count == "0" else 1)  # an empty side names the line before it


def _hide_rows(
    rows: list[str], old: list[str], new: list[str], path: str
) -> list[str]:
    """``rows`` of a unified diff with the text behind each marker hidden."""
    sides = {
        side: ShownLines(lines, path, "".join(lines), ends=True)
        for side, lines in (("-", old), ("+", new))
    }
    out, starts = rows[:2], {"-": 0, "+": 0}
    for is_header, group in groupby(rows[2:], key=lambda row: row.startswith("@@")):
        group = list(group)
        if is_header:
            old_at, old_count, new_at, new_count = _HUNK_RE.findall(group[-1])[0]
            starts = {
                "-": _hunk_start(old_at, old_count),
                "+": _hunk_start(new_at, new_count),
            }
            out += group
            continue
        views = {}
        for side, other in (("-", "+"), ("+", "-")):
            size = sum(row[0] != other for row in group)
            views[side] = iter(sides[side].run(starts[side], starts[side] + size))
        for row in group:
            body, end = _split_end(row[1:])
            seen = [
                next(views[side])
                for side, other in (("-", "+"), ("+", "-"))
                if row[0] != other
            ]
            out.append(row[0] + next((line for line in seen if line != body), body) + end)
    return out


def shown_diff(
    old: list[str], new: list[str], fromfile: str, tofile: str, path: str
) -> str:
    """The unified diff of two files' lines (with their ends), its secrets
    hidden. The real lines are compared, so a changed secret still shows as
    a change. When hiding fails every line is hidden: the edit has landed,
    and an empty diff would have the display build its own from the raw
    files."""
    rows = list(difflib.unified_diff(old, new, fromfile=fromfile, tofile=tofile))
    if not rows:
        return ""
    try:
        return "".join(_hide_rows(rows, old, new, path))
    except Exception:
        logger.exception("patch: could not hide secrets in the diff")
        return "".join(
            row
            if i < 2 or row.startswith("@@")
            else row[0] + _ALL_HIDDEN + _split_end(row)[1]
            for i, row in enumerate(rows)
        )


def shown_new_lines(lines: list[str], path: str) -> list[str]:
    """The lines of a file a patch created, as its diff may show them."""
    try:
        return ShownLines(lines, path, "\n".join(lines)).run(0, len(lines))
    except Exception:
        logger.exception("patch: could not hide secrets in the diff")
        return [_ALL_HIDDEN] * len(lines)
