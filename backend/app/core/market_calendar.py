"""Trading calendars and bar alignment.

Conventions (see ASSUMPTIONS.md):

* A bar's ``ts`` is the bar's **open** time in UTC.
* Stocks follow the NYSE (XNYS) calendar from ``exchange_calendars``; holidays
  and early closes are respected. Intraday bars are anchored at the session
  open (09:30 ET): 1h bars at 09:30, 10:30, ... ; 4h bars at 09:30 and 13:30.
  The last bar of a session is truncated at the close. Daily bars start at
  the session open.
* FX trades from Sunday 17:00 to Friday 17:00 America/New_York. 5m, 15m and
  1h bars start on every multiple of their length (UTC clock) while it is open. With
  ``NY17`` alignment, 4h bars start at 17/21/01/05/09/13 New York time and
  daily bars at 17:00 New York time (OANDA ``dailyAlignment=17``). ``UTC00``
  alignment (Alpha Vantage daily) starts daily bars at 00:00 UTC, Mon-Fri.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache

import exchange_calendars as xcals
import pandas as pd

from app.core.enums import AssetClass, FxDailyAlignment, Timeframe
from app.core.timeutil import NEW_YORK, ensure_utc

_NY_4H_HOURS = (1, 5, 9, 13, 17, 21)
_CAL_START = "1990-01-01"


@lru_cache(maxsize=1)
def _nyse_schedule() -> dict[date, tuple[datetime, datetime]]:
    cal = xcals.get_calendar("XNYS", start=_CAL_START)
    out: dict[date, tuple[datetime, datetime]] = {}
    for session, row in cal.schedule.iterrows():
        open_ = row["open"].to_pydatetime().astimezone(UTC)
        close = row["close"].to_pydatetime().astimezone(UTC)
        out[session.date()] = (open_, close)
    return out


def nyse_session(day: date) -> tuple[datetime, datetime] | None:
    """(open, close) in UTC for a NYSE session date, or None if closed."""
    return _nyse_schedule().get(day)


def nyse_sessions_between(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """Sessions whose open lies in [start, end]."""
    start, end = ensure_utc(start), ensure_utc(end)
    sched = _nyse_schedule()
    day = start.astimezone(NEW_YORK).date()
    last = end.astimezone(NEW_YORK).date()
    out: list[tuple[datetime, datetime]] = []
    while day <= last:
        session = sched.get(day)
        if session is not None and start <= session[0] <= end:
            out.append(session)
        day += timedelta(days=1)
    return out


def fx_market_open(ts: datetime) -> bool:
    """True if the FX market is open at ``ts`` (Sun 17:00 - Fri 17:00 New York)."""
    local = ensure_utc(ts).astimezone(NEW_YORK)
    wd = local.weekday()  # Mon=0 .. Sun=6
    if wd == 5:
        return False
    if wd == 4 and local.hour >= 17:
        return False
    return not (wd == 6 and local.hour < 17)


def _ny_wall(day: date, hour: int) -> datetime:
    return datetime.combine(day, time(hour), tzinfo=NEW_YORK).astimezone(UTC)


def _wall_add(ts: datetime, delta: timedelta) -> datetime:
    naive_local = ts.astimezone(NEW_YORK).replace(tzinfo=None) + delta
    return naive_local.replace(tzinfo=NEW_YORK).astimezone(UTC)


def expected_bar_starts(
    asset_class: AssetClass,
    timeframe: Timeframe,
    start: datetime,
    end: datetime,
    fx_daily_alignment: FxDailyAlignment = FxDailyAlignment.NY17,
) -> list[datetime]:
    """All bar open times in [start, end] (inclusive) that should exist."""
    start, end = ensure_utc(start), ensure_utc(end)
    if end < start:
        return []
    if asset_class is AssetClass.STOCK:
        return _stock_bar_starts(timeframe, start, end)
    return _fx_bar_starts(timeframe, start, end, fx_daily_alignment)


def _stock_bar_starts(timeframe: Timeframe, start: datetime, end: datetime) -> list[datetime]:
    # Widen by a day so intraday bars of a session that opened before ``start`` count.
    sessions = nyse_sessions_between(start - timedelta(days=1), end)
    out: list[datetime] = []
    for open_, close in sessions:
        if timeframe is Timeframe.D1:
            candidates = [open_]
        else:
            step = timeframe.duration
            candidates = []
            t = open_
            while t < close:
                candidates.append(t)
                t += step
        out.extend(t for t in candidates if start <= t <= end)
    return out


def _fx_bar_starts(
    timeframe: Timeframe, start: datetime, end: datetime, alignment: FxDailyAlignment
) -> list[datetime]:
    out: list[datetime] = []
    if timeframe.intraday_fixed:
        return _fx_clock_bar_starts(timeframe, start, end)

    if alignment is FxDailyAlignment.UTC00:
        if timeframe is Timeframe.D1:
            day = start.date()
            while day <= end.date():
                t = datetime.combine(day, time(0), tzinfo=UTC)
                if day.weekday() < 5 and start <= t <= end:
                    out.append(t)
                day += timedelta(days=1)
            return out
        t = start.replace(minute=0, second=0, microsecond=0)
        while t.hour % 4:
            t += timedelta(hours=1)
        if t < start:
            t += timedelta(hours=4)
        while t <= end:
            if fx_market_open(t):
                out.append(t)
            t += timedelta(hours=4)
        return out

    hours = _NY_4H_HOURS if timeframe is Timeframe.H4 else (17,)
    day = start.astimezone(NEW_YORK).date() - timedelta(days=1)
    last = end.astimezone(NEW_YORK).date() + timedelta(days=1)
    while day <= last:
        for hour in hours:
            t = _ny_wall(day, hour)
            if start <= t <= end and fx_market_open(t):
                out.append(t)
        day += timedelta(days=1)
    return sorted(set(out))


def _fx_clock_bar_starts(timeframe: Timeframe, start: datetime, end: datetime) -> list[datetime]:
    """5m / 15m / 1h FX bars: every multiple of the bar length while the market is open.

    Vectorised (17 years of 5-minute bars is ~1.9 million candidates).
    """
    step = timeframe.duration
    first = pd.Timestamp(start).ceil(step)
    if first > pd.Timestamp(end):
        return []
    grid = pd.date_range(first, pd.Timestamp(end), freq=step)
    local = grid.tz_convert(NEW_YORK)
    wd, hour = local.day_of_week, local.hour
    open_ = ~((wd == 5) | ((wd == 4) & (hour >= 17)) | ((wd == 6) & (hour < 17)))
    return [t.to_pydatetime() for t in grid[open_]]


def bar_end_time(
    asset_class: AssetClass,
    timeframe: Timeframe,
    ts: datetime,
    fx_daily_alignment: FxDailyAlignment = FxDailyAlignment.NY17,
) -> datetime:
    """Time at which the bar opening at ``ts`` is complete."""
    ts = ensure_utc(ts)
    if asset_class is AssetClass.STOCK:
        session = nyse_session(ts.astimezone(NEW_YORK).date())
        if session is None or not (session[0] <= ts < session[1]):
            return ts + timeframe.duration
        if timeframe is Timeframe.D1:
            return session[1]
        return min(ts + timeframe.duration, session[1])
    if timeframe.intraday_fixed or fx_daily_alignment is FxDailyAlignment.UTC00:
        return ts + timeframe.duration
    return _wall_add(ts, timeframe.duration)
