"""News filter: which entries are near releases, and its effect on backtests and signals."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest
from pydantic import ValidationError

from app.agents.strategy.news_filter import near_news, without_news_entries
from app.agents.strategy.signal import SignalAgent
from app.agents.strategy.strategies import Signals
from app.core.config import NewsCalendarConfig, NewsReleaseSeries, get_yaml_config
from app.core.enums import AssetClass, Timeframe
from app.models import Symbol
from app.services.backtests import news_series
from tests.unit.test_backtest import agent, inp, sine_snapshot
from tests.unit.test_forecast_signal import sinp, ssnap

HOUR = timedelta(hours=1)
# one combination, so the filter cannot change which parameters the optimiser picks
GRID = {"fast": [5], "slow": [20], "atr_mult": [3.0]}
T0 = datetime(2024, 6, 7, tzinfo=UTC)  # a jobs-report Friday: 08:30 New York = 12:30 UTC
NFP = datetime(2024, 6, 7, 12, 30, tzinfo=UTC)


def near(bar: timedelta, n: int, news: list[datetime], **kw: int) -> list[int]:
    ts = [T0 + bar * i for i in range(n)]
    before, after = timedelta(minutes=kw.get("before", 60)), timedelta(minutes=kw.get("after", 60))
    return np.flatnonzero(near_news(ts, bar, news, before=before, after=after)).tolist()


def test_near_news_windows_per_timeframe() -> None:
    # 1h: entries at 12:00 (release 30 min later) and 13:00 (30 min earlier): signal bars 11, 12
    assert near(HOUR, 24, [NFP]) == [11, 12]
    # 5m: entries from 11:35 to 13:30 inclusive (the release is within 60 minutes)
    five = near(timedelta(minutes=5), 288, [NFP])
    assert [T0 + timedelta(minutes=5 * (i + 1)) for i in (five[0], five[-1])] == [
        datetime(2024, 6, 7, 11, 35, tzinfo=UTC),
        datetime(2024, 6, 7, 13, 30, tzinfo=UTC),
    ]
    # 4h: the bar holding the release (12:00) cannot be entered on or be the signal bar
    assert near(4 * HOUR, 6, [NFP]) == [2, 3]
    assert near(HOUR, 24, [NFP], before=180, after=0) == [9, 10, 11, 12]
    assert near(HOUR, 24, []) == []


def test_only_entries_are_removed() -> None:
    sig = Signals(
        np.array([1, -1, 1], dtype=np.int8),
        np.array([True, True, False]),
        np.array([False, True, True]),
        np.ones(3),
    )
    out = without_news_entries(sig, np.array([False, True, False]))
    assert out.entry.tolist() == [1, 0, 1]
    assert out.exit_long is sig.exit_long
    assert out.exit_short is sig.exit_short
    assert sig.entry.tolist() == [1, -1, 1]  # the cached original is untouched


def test_calendar_times_follow_daylight_saving_and_currencies() -> None:
    fed = NewsReleaseSeries(
        name="Fed", currency="USD", time="14:00", dates=["2012-01-25 12:30", "2024-07-31"]
    )
    ecb = NewsReleaseSeries(
        name="ECB", currency="EUR", time="14:15", timezone="Europe/Berlin", dates=["2024-06-06"]
    )
    cal = NewsCalendarConfig(
        before_minutes=60,
        after_minutes=60,
        coverage_start=date(2009, 1, 1),
        coverage_end=date(2024, 12, 31),
        releases=[fed, ecb],
    )
    assert cal.times_for({"XAU", "USD"}) == [
        datetime(2012, 1, 25, 17, 30, tzinfo=UTC),
        datetime(2024, 7, 31, 18, 0, tzinfo=UTC),
    ]
    assert cal.times_for({"EUR"}) == [datetime(2024, 6, 6, 12, 15, tzinfo=UTC)]
    with pytest.raises(ValidationError, match="ascending and unique"):
        NewsCalendarConfig.model_validate(
            {
                **cal.model_dump(),
                "releases": [{**fed.model_dump(), "dates": ["2024-07-31", "2024-06-12"]}],
            }
        )


def test_red_folder_list_is_complete_and_on_time() -> None:
    cal = get_yaml_config().news_calendar
    red = set(cal.events)
    assert len(red) == len(cal.events)
    assert cal.events == sorted(cal.events)
    assert cal.events_complete_until == date(2025, 4, 7)
    # the main US releases come from official sources: the list must agree with them
    for r in cal.releases:
        times = [t for t in r.times() if t.date() <= cal.events_complete_until]
        hits = sum(any(t + timedelta(minutes=m) in red for m in range(-10, 11)) for t in times)
        assert hits == len(times), r.name
    # decisions with well-known local times: Bank of England, ECB, RBA, Bank of Canada
    for t in (
        datetime(2016, 8, 4, 11, tzinfo=UTC),
        datetime(2024, 6, 6, 12, 15, tzinfo=UTC),
        datetime(2023, 11, 7, 3, 30, tzinfo=UTC),
        datetime(2024, 6, 5, 13, 45, tzinfo=UTC),
    ):
        assert t in red, t
    assert set(cal.all_times()) >= red | set(cal.times_for({"USD"}))


def test_all_red_news_counts_intraday_and_the_main_releases_on_slow_bars() -> None:
    cfg = get_yaml_config()
    gbpjpy = Symbol(ticker="GBP_JPY", asset_class=AssetClass.FX, base_currency="GBP")
    for tf in (Timeframe.M5, Timeframe.M15, Timeframe.H1):
        fast = news_series(cfg, gbpjpy, tf)
        assert fast["news_ts"] == cfg.news_calendar.all_times()
        assert fast["news_complete_until"].date() == date(2025, 4, 7)
    for tf in (Timeframe.H4, Timeframe.D1):
        slow = news_series(cfg, gbpjpy, tf)
        assert slow["news_ts"] == cfg.news_calendar.times_for({"USD"})
        assert "news_complete_until" not in slow


def test_shipped_calendar_is_plausible() -> None:
    cal = get_yaml_config().news_calendar
    by_name = {r.name: r for r in cal.releases}
    years = range(cal.coverage_start.year + 1, cal.coverage_end.year)
    for name, per_year in (
        ("Employment Situation", {11, 12, 13}),
        ("Consumer Price Index", {11, 12, 13}),
        ("FOMC statement", {7, 8}),
    ):
        days = [date.fromisoformat(d[:10]) for d in by_name[name].dates]
        assert all(d.weekday() < 5 for d in days)
        assert cal.coverage_start <= days[0]
        assert days[-1] <= cal.coverage_end
        for y in years:
            assert sum(d.year == y for d in days) in per_year, (name, y)


def test_backtest_splits_and_filters_news_trades() -> None:
    snap = sine_snapshot()
    base = agent().process(inp(snap, grid=GRID), snap)
    # a release in the signal bar of every other trade, from bar 500 on
    chosen = [t.entry_ts for t in base.trades if t.entry_ts > snap.ts[500]][::2]
    with_news = snap.model_copy(
        update={
            "news_ts": [t - timedelta(hours=2) for t in chosen],
            "news_start": snap.ts[500],
            "news_end": snap.ts[-1],
            "news_complete_until": snap.ts[1000],
        }
    )
    plain = agent().process(inp(with_news, grid=GRID), with_news).output
    groups = {r.regime: r for r in plain.regimes["news"]}
    assert set(groups) == {"NEAR_NEWS", "AWAY_FROM_NEWS", "NOT_COVERED"}
    assert groups["NEAR_NEWS"].trades >= len(chosen)
    assert sum(r.trades for r in groups.values()) == len(base.trades)
    assert plain.metrics_full == base.output.metrics_full  # measuring changes nothing
    assert not plain.avoid_news

    request = inp(with_news, grid=GRID).model_copy(update={"avoid_news": True})
    res = agent().process(request, with_news)
    assert res.output.avoid_news
    assert "NEAR_NEWS" not in {r.regime for r in res.output.regimes["news"]}
    assert not {t.entry_ts for t in res.trades} & set(chosen)
    assert res.output.metrics_full.trade_count < base.output.metrics_full.trade_count
    assert any("news calendar starts" in w for w in res.output.warnings)
    assert any("red-folder news list ends" in w for w in res.output.warnings)

    with pytest.raises(ValueError, match="no releases"):
        agent().process(inp(snap, grid=GRID).model_copy(update={"avoid_news": True}), snap)


def test_live_signal_skips_news_when_validated_without_it() -> None:
    fresh = ssnap([10.0] * 12 + [12.0])  # an entry on the last bar
    news = [fresh.ts[-1] + timedelta(hours=2)]
    snap = fresh.model_copy(update={"news_ts": news, "news_end": fresh.ts[-1] + HOUR})
    assert SignalAgent().run(sinp(snap), snap).state == "FRESH"
    filtered = sinp(snap).model_copy(update={"avoid_news": True})
    out = SignalAgent().run(filtered, snap)
    assert (out.state, out.direction, out.warnings) == ("NONE", "NONE", [])
    assert any("too close to scheduled news" in r for r in out.reasoning)
    stale = snap.model_copy(update={"news_ts": [], "news_end": fresh.ts[0]})
    out = SignalAgent().run(filtered, stale)
    assert out.state == "FRESH"
    assert "out of date" in out.warnings[0]
