"""Gap detection: compare expected bar timestamps with the ones we have."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from app.agents.market_data.models import Gap


def detect_gaps(expected: Sequence[datetime], present: Iterable[datetime]) -> list[Gap]:
    """Group missing expected timestamps into runs of consecutive missing bars.

    Only the span between the first and last *present* timestamp is checked:
    history before the first bar is "not loaded", not a gap.
    """
    have = set(present)
    if not have:
        return []
    lo, hi = min(have), max(have)
    gaps: list[Gap] = []
    run: list[datetime] = []
    for ts in expected:
        if ts < lo or ts > hi:
            continue
        if ts in have:
            if run:
                gaps.append(Gap(start=run[0], end=run[-1], missing_bars=len(run)))
                run = []
        else:
            run.append(ts)
    if run:  # possible when the last present timestamp is off the expected grid
        gaps.append(Gap(start=run[0], end=run[-1], missing_bars=len(run)))
    return gaps
