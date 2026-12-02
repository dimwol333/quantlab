"""Aggregate 1h stock bars into session-anchored 4h bars.

yfinance has no 4h interval. 4h stock bars are built from 1h bars grouped by
session: [open, open+4h) and [open+4h, close). A 4h bar is only emitted when
every expected 1h bar of its group is present, so missing data shows up as a
gap instead of a silently thinner bar.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from app.agents.market_data.models import RawBar
from app.core.enums import AssetClass, Timeframe
from app.core.market_calendar import expected_bar_starts, nyse_session
from app.core.timeutil import NEW_YORK


def _sum_opt(values: list[int | None]) -> int | None:
    if any(v is None for v in values):
        return None
    return sum(v for v in values if v is not None)


def stock_1h_to_4h(bars: list[RawBar]) -> list[RawBar]:
    groups: dict[datetime, list[RawBar]] = defaultdict(list)
    for bar in bars:
        session = nyse_session(bar.ts.astimezone(NEW_YORK).date())
        if session is None or not (session[0] <= bar.ts < session[1]):
            continue
        offset = (bar.ts - session[0]) // timedelta(hours=4)
        groups[session[0] + offset * timedelta(hours=4)].append(bar)

    out: list[RawBar] = []
    for start in sorted(groups):
        members = sorted(groups[start], key=lambda b: b.ts)
        session = nyse_session(start.astimezone(NEW_YORK).date())
        assert session is not None
        group_end = min(start + timedelta(hours=4), session[1])
        expected = [
            t
            for t in expected_bar_starts(AssetClass.STOCK, Timeframe.H1, start, group_end)
            if t < group_end
        ]
        if [b.ts for b in members] != expected:
            continue
        has_adj = all(b.adj_close is not None for b in members)
        out.append(
            RawBar(
                ts=start,
                open=members[0].open,
                high=max(b.high for b in members),
                low=min(b.low for b in members),
                close=members[-1].close,
                volume=_sum_opt([b.volume for b in members]),
                adj_open=members[0].adj_open if has_adj else None,
                adj_high=max(b.adj_high for b in members if b.adj_high is not None)
                if has_adj
                else None,
                adj_low=min(b.adj_low for b in members if b.adj_low is not None)
                if has_adj
                else None,
                adj_close=members[-1].adj_close if has_adj else None,
                complete=all(b.complete for b in members),
            )
        )
    return out
