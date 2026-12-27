"""Which signals fall around scheduled high-impact news.

Release *times* are published long in advance, so skipping entries around them uses
no future information (the released numbers are never read). Unscheduled events, such
as an emergency rate decision, are not in the calendar for the same reason.

A signal decided on bar ``t``'s close is filled at the end of that bar (``E``). It is
"near news" when a release falls in ``[E - max(after, bar), E + max(before, bar))``:
at least the signal bar itself (the move that made the setup may be the news) and the
bar the trade opens in. ``bar`` is the timeframe's nominal length.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
from numpy.typing import NDArray

from app.agents.strategy.strategies import Signals


def _seconds(ts: list[datetime]) -> NDArray[np.float64]:
    return np.array([t.timestamp() for t in ts], dtype=np.float64)


def near_news(
    ts: list[datetime],
    bar: timedelta,
    news: list[datetime],
    *,
    before: timedelta,
    after: timedelta,
) -> NDArray[np.bool_]:
    """True for each bar whose entry (at the bar's end) is around a release."""
    if not news:
        return np.zeros(len(ts), dtype=bool)
    events = np.sort(_seconds(news))
    entry = _seconds(ts) + bar.total_seconds()
    lo = np.searchsorted(events, entry - max(after, bar).total_seconds(), side="left")
    hi = np.searchsorted(events, entry + max(before, bar).total_seconds(), side="left")
    return np.asarray(hi > lo)


def without_news_entries(sig: Signals, near: NDArray[np.bool_]) -> Signals:
    """The same signals with entries near news removed (exits are kept)."""
    entry = sig.entry.copy()
    entry[near] = 0
    return Signals(entry, sig.exit_long, sig.exit_short, sig.stop_distance, sig.target_distance)
