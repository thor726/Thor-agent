"""Assert a scan is linear-time without betting on a quiet runner.

A fixed ``assert elapsed < 2.0`` on a large adversarial input is a bet that the
runner is idle: on a loaded CI runner the same linear scan takes 3-10x longer
(measured rc.10: ``scan_for_threats`` on 3M ``a``s took 1.5 s quiet, 3.4 s in a
contended local run, 5.9 s in CI), so the bound flakes while the code is fine.
Poll the property instead: time the scan at two input sizes and assert the
cost grows with the input, not with its square. A linear scan costs ~``scale``x
as much on a ``scale``x input; a quadratic one costs ~``scale``**2x.

    from tests.linear_time import assert_scans_linearly

    assert_scans_linearly(
        lambda k: "sqlite3 " * (2000 * k) + home + "/state.db;x",
        detect_dangerous_command,
    )

Each size is timed ``reps`` times, interleaved small/big so both sizes see the
same load window, and the assertion uses the best rep's margin (``t_big -
max_ratio * t_small``): pairing the two sizes from the same rep, instead of the
fastest small run with the fastest big run, so a load spike that lands on the
long big measurement cannot pair with a quiet small one and inflate the ratio.
A rep's margin keeps its sign under uniform load (both sizes slow together), so
only a genuinely superlinear scan fails. ``build`` runs once per rep, so it must
be idempotent (create with ``exist_ok=True``, overwrite files). The ``floor_s``
slack covers fixed per-call overhead (pattern compiles, adapter setup) that
dominates the small input; the ratio still catches the blowups this suite guards
against, which are 10-100x, not marginal. ``max_ratio`` sits between linear
(``scale``) and quadratic (``scale``**2) for the default ``scale=4``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


def assert_scans_linearly(
    build: Callable[[int], object],
    scan: Callable[[object], T],
    *,
    scale: int = 4,
    max_ratio: float = 8.0,
    floor_s: float = 0.5,
    reps: int = 3,
) -> T:
    """Assert ``scan`` is linear-time: ``scan(build(scale))`` must cost less than
    ``max_ratio``x ``scan(build(1))`` plus ``floor_s`` of fixed-overhead slack.

    Returns the scan result on the large input, so the caller can keep its
    functional assertions on the full-size case.
    """
    best: tuple[float, float, float] | None = None  # (margin, t_small, t_big)
    result: T | None = None
    for _ in range(reps):
        started = time.perf_counter()
        scan(build(1))
        t_small = time.perf_counter() - started
        started = time.perf_counter()
        result = scan(build(scale))
        t_big = time.perf_counter() - started
        margin = t_big - max_ratio * t_small
        if best is None or margin < best[0]:
            best = (margin, t_small, t_big)
    assert best is not None
    _, t_small, t_big = best
    assert best[0] < floor_s, (
        f"scan took {t_big:.2f}s on {scale}x input vs {t_small:.2f}s on 1x "
        f"(ratio {t_big / max(t_small, 1e-9):.1f}x; linear would be ~{scale}x, "
        f"quadratic ~{scale * scale}x)"
    )
    return result  # type: ignore[return-value]
