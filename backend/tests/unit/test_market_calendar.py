from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.enums import AssetClass, FxDailyAlignment, Timeframe
from app.core.market_calendar import (
    bar_end_time,
    expected_bar_starts,
    fx_market_open,
    nyse_session,
    nyse_sessions_between,
)

S, F = AssetClass.STOCK, AssetClass.FX


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def test_stock_hourly_regular_session() -> None:
    # 2024-01-03 (EST): session 14:30-21:00 UTC -> 7 hourly bars, last truncated
    bars = expected_bar_starts(S, Timeframe.H1, utc(2024, 1, 3), utc(2024, 1, 3, 23))
    assert bars[0] == utc(2024, 1, 3, 14, 30)
    assert bars[-1] == utc(2024, 1, 3, 20, 30)
    assert len(bars) == 7


def test_stock_hourly_dst_shifts_utc_open() -> None:
    bars = expected_bar_starts(S, Timeframe.H1, utc(2024, 3, 11), utc(2024, 3, 11, 23))
    assert bars[0] == utc(2024, 3, 11, 13, 30)


def test_stock_early_close_and_holiday() -> None:
    # 2024-11-29 closes at 13:00 ET (18:00 UTC)
    h1 = expected_bar_starts(S, Timeframe.H1, utc(2024, 11, 29), utc(2024, 11, 29, 23))
    assert len(h1) == 4
    h4 = expected_bar_starts(S, Timeframe.H4, utc(2024, 11, 29), utc(2024, 11, 29, 23))
    assert h4 == [utc(2024, 11, 29, 14, 30)]
    assert expected_bar_starts(S, Timeframe.D1, utc(2024, 12, 25), utc(2024, 12, 25, 23)) == []
    assert nyse_session(datetime(2024, 12, 25).date()) is None


def test_stock_4h_and_daily() -> None:
    h4 = expected_bar_starts(S, Timeframe.H4, utc(2024, 1, 3), utc(2024, 1, 3, 23))
    assert h4 == [utc(2024, 1, 3, 14, 30), utc(2024, 1, 3, 18, 30)]
    d1 = expected_bar_starts(S, Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 7, 23))
    assert len(d1) == 4  # Jan 1 holiday, weekend
    assert d1[0] == utc(2024, 1, 2, 14, 30)


def test_nyse_sessions_between_and_empty_range() -> None:
    assert len(nyse_sessions_between(utc(2024, 1, 2), utc(2024, 1, 5, 23))) == 4
    assert expected_bar_starts(S, Timeframe.D1, utc(2024, 1, 5), utc(2024, 1, 1)) == []


def test_fx_market_hours() -> None:
    assert fx_market_open(utc(2024, 1, 5, 21))  # Fri 16:00 NY
    assert not fx_market_open(utc(2024, 1, 5, 22))  # Fri 17:00 NY
    assert not fx_market_open(utc(2024, 1, 6, 12))  # Saturday
    assert not fx_market_open(utc(2024, 1, 7, 21))  # Sun 16:00 NY
    assert fx_market_open(utc(2024, 1, 7, 22))  # Sun 17:00 NY


def test_fx_hourly_skips_weekend() -> None:
    bars = expected_bar_starts(F, Timeframe.H1, utc(2024, 1, 5, 20), utc(2024, 1, 7, 23))
    assert bars == [
        utc(2024, 1, 5, 20),
        utc(2024, 1, 5, 21),
        utc(2024, 1, 7, 22),
        utc(2024, 1, 7, 23),
    ]


def test_fx_hourly_unaligned_start() -> None:
    bars = expected_bar_starts(F, Timeframe.H1, utc(2024, 1, 8, 10, 30), utc(2024, 1, 8, 12))
    assert bars == [utc(2024, 1, 8, 11), utc(2024, 1, 8, 12)]


def test_fx_4h_ny17_alignment_winter_and_summer() -> None:
    winter = expected_bar_starts(F, Timeframe.H4, utc(2024, 1, 8), utc(2024, 1, 8, 23, 59))
    assert [t.hour for t in winter] == [2, 6, 10, 14, 18, 22]
    summer = expected_bar_starts(F, Timeframe.H4, utc(2024, 7, 8), utc(2024, 7, 8, 23, 59))
    assert [t.hour for t in summer] == [1, 5, 9, 13, 17, 21]


def test_fx_daily_ny17_week() -> None:
    bars = expected_bar_starts(F, Timeframe.D1, utc(2024, 1, 6), utc(2024, 1, 13))
    # Sun..Thu 17:00 NY = 22:00 UTC in winter
    assert [t.weekday() for t in bars] == [6, 0, 1, 2, 3]
    assert all(t.hour == 22 for t in bars)


def test_fx_daily_utc00() -> None:
    bars = expected_bar_starts(
        F, Timeframe.D1, utc(2024, 1, 6), utc(2024, 1, 13), FxDailyAlignment.UTC00
    )
    assert [t.weekday() for t in bars] == [0, 1, 2, 3, 4]
    assert all(t.hour == 0 for t in bars)


def test_fx_4h_utc00_grid() -> None:
    bars = expected_bar_starts(
        F, Timeframe.H4, utc(2024, 1, 8, 1), utc(2024, 1, 8, 23), FxDailyAlignment.UTC00
    )
    assert [t.hour for t in bars] == [4, 8, 12, 16, 20]


def test_bar_end_times() -> None:
    assert bar_end_time(S, Timeframe.H1, utc(2024, 1, 3, 20, 30)) == utc(2024, 1, 3, 21)
    assert bar_end_time(S, Timeframe.H1, utc(2024, 1, 3, 14, 30)) == utc(2024, 1, 3, 15, 30)
    assert bar_end_time(S, Timeframe.D1, utc(2024, 11, 29, 14, 30)) == utc(2024, 11, 29, 18)
    assert bar_end_time(S, Timeframe.H4, utc(2024, 11, 29, 14, 30)) == utc(2024, 11, 29, 18)
    # outside a session -> nominal duration
    assert bar_end_time(S, Timeframe.H1, utc(2024, 1, 6, 12)) == utc(2024, 1, 6, 13)
    assert bar_end_time(F, Timeframe.H1, utc(2024, 1, 8, 5)) == utc(2024, 1, 8, 6)
    assert bar_end_time(F, Timeframe.D1, utc(2024, 1, 8, 22)) == utc(2024, 1, 9, 22)
    assert bar_end_time(F, Timeframe.D1, utc(2024, 1, 8), FxDailyAlignment.UTC00) == utc(
        2024, 1, 8
    ) + timedelta(days=1)


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError, match="naive"):
        expected_bar_starts(F, Timeframe.H1, datetime(2024, 1, 1), utc(2024, 1, 2))


def test_fx_minute_bars_follow_the_fx_week() -> None:
    # one full FX week in summer: Sunday 17:00 to Friday 17:00 New York (21:00 UTC)
    week_open = datetime(2024, 6, 2, 21, tzinfo=UTC)
    week_close = datetime(2024, 6, 7, 21, tzinfo=UTC)
    m5 = expected_bar_starts(AssetClass.FX, Timeframe.M5, week_open, week_close)
    assert m5[0] == week_open
    assert m5[-1] == week_close - timedelta(minutes=5)  # last bar 16:55 New York Friday
    assert len(m5) == 120 * 12
    m15 = expected_bar_starts(AssetClass.FX, Timeframe.M15, week_open, week_close)
    assert len(m15) == 120 * 4
    # an unaligned start rounds up to the next quarter hour
    odd = expected_bar_starts(
        AssetClass.FX,
        Timeframe.M15,
        week_open + timedelta(minutes=7),
        week_open + timedelta(hours=1),
    )
    assert odd[0] == week_open + timedelta(minutes=15)
    assert expected_bar_starts(AssetClass.FX, Timeframe.M5, week_close, week_close) == []
    ts = datetime(2024, 6, 4, 13, 55, tzinfo=UTC)
    assert bar_end_time(AssetClass.FX, Timeframe.M5, ts) == ts + timedelta(minutes=5)
    assert bar_end_time(AssetClass.FX, Timeframe.M15, ts) == ts + timedelta(minutes=15)
    assert Timeframe.M5.intraday_fixed
    assert not Timeframe.H4.intraday_fixed
