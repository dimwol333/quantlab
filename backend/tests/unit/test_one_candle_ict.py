from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from app.agents.strategy import ict
from app.agents.strategy.one_candle_ict import OneCandleIct, OneCandleIctSmt, _Levels
from app.agents.strategy.strategies import STRATEGIES, CompanionData, PriceData
from app.core.enums import AssetClass, Timeframe
from app.core.market_calendar import expected_bar_starts
from app.core.timeutil import NEW_YORK

P = OneCandleIct.Params


def a(*v: float) -> np.ndarray:
    return np.array(v, dtype=np.float64)


def htf(
    ts: list[datetime],
    o: np.ndarray,
    h: np.ndarray,
    lo: np.ndarray,
    c: np.ndarray,
    closed: list[int],
) -> ict.HigherTimeframe:
    return ict.HigherTimeframe(
        ts, o, h, lo, c, np.array(closed, dtype=np.int64), np.zeros(len(closed), dtype=np.int64)
    )


def levels(*zones: tuple[int, float, float]) -> _Levels:
    return _Levels(
        np.array([z[0] for z in zones], dtype=np.int64),
        np.array([z[1] for z in zones]),
        np.array([z[2] for z in zones]),
        np.zeros(len(zones), dtype=np.int64),
        np.full(len(zones), 10**6, dtype=np.int64),
    )


NY = NEW_YORK
DAY = datetime(2024, 6, 4, tzinfo=NY)
H4 = htf(
    [DAY.replace(hour=1), DAY.replace(hour=5), DAY.replace(hour=9)],
    a(100.0, 100.4, 101.0),
    a(100.6, 101.2, 101.5),
    a(99.2, 100.2, 100.5),
    a(100.4, 101.0, 101.2),
    [0, 1, 1],
)
H1_TS = [DAY.replace(hour=hr) for hr in range(1, 9)]
FLAT_H1 = htf(
    H1_TS,
    np.full(8, 100.5),
    np.full(8, 101.0),
    np.full(8, 100.2),
    np.full(8, 100.6),
    list(range(8)),
)


def bias(p: P, lv: _Levels, h1: ict.HigherTimeframe = FLAT_H1, lows=(), highs=(), pools=()) -> int:
    # s = LTF index of the 01:00 candle (1), c = the bar before 09:00 (8): levels known at 0
    return OneCandleIct._bias(
        p, H4, 0, 1, 1, 7, lv, h1, list(h1.ts), list(highs), list(lows), list(pools)
    )


def test_type1_needs_a_key_level_touch_and_a_body_close() -> None:
    zone = levels((1, 99.0, 99.5))  # bullish level under the 01:00 candle's low (99.2)
    assert bias(P(bias_mode="type1"), zone) == 1
    assert bias(P(bias_mode="type1"), levels((1, 97.0, 98.0))) == 0  # never traded into
    assert bias(P(bias_mode="type1"), levels((-1, 99.0, 99.5))) == 0  # wrong polarity
    # bearish: resistance touched and the 05:00 close below the 01:00 body
    bear_h4 = htf(
        H4.ts,
        a(100.4, 100.0, 99.0),
        a(101.4, 100.3, 99.5),
        a(100.0, 98.8, 98.6),
        a(100.0, 99.0, 98.8),
        [0, 1, 1],
    )
    got = OneCandleIct._bias(
        P(bias_mode="type1"),
        bear_h4,
        0,
        1,
        1,
        7,
        levels((-1, 101.3, 101.6)),
        FLAT_H1,
        H1_TS,
        [],
        [],
        [],
    )
    assert got == -1


def test_type2_swing_at_a_key_level_or_an_equal_lows_sweep() -> None:
    lv = levels((1, 99.0, 99.5))
    lows_h1 = FLAT_H1.low.copy()
    lows_h1[3] = 99.3  # 04:00 swing low inside the bullish level
    h1 = htf(H1_TS, FLAT_H1.open, FLAT_H1.high, lows_h1, FLAT_H1.close, list(range(8)))
    assert bias(P(bias_mode="type2"), lv, h1, lows=[(3, 5)]) == 1
    assert bias(P(bias_mode="type2"), lv, h1, lows=[(3, 9)]) == 0  # not confirmed by 09:00
    # equal lows at 100.3 formed before the window, swept at 02:00 and closed back above
    sweep_low = FLAT_H1.low.copy()
    sweep_low[1] = 100.1
    h1s = htf(H1_TS, FLAT_H1.open, FLAT_H1.high, sweep_low, FLAT_H1.close, list(range(8)))
    pool = ict.Pool(-1, 100.15, -1)
    assert bias(P(bias_mode="type2"), levels((1, 0, 0)), h1s, pools=[pool]) == 1
    # Type 1 bullish but Type 2 bearish (equal highs swept): conflicting, no bias
    high_sweep = FLAT_H1.high.copy()
    high_sweep[2] = 101.2
    h1b = htf(H1_TS, FLAT_H1.open, high_sweep, FLAT_H1.low, FLAT_H1.close, list(range(8)))
    assert bias(P(bias_mode="either"), lv, h1b, pools=[ict.Pool(1, 101.1, -1)]) == 0
    assert bias(P(bias_mode="type1"), lv, h1b, pools=[ict.Pool(1, 101.1, -1)]) == 1


# ----------------------------------------------------------------- the 09:00 candle trigger

T0 = datetime(2024, 6, 4, 13, tzinfo=UTC)  # 09:00 New York


def candle(rows: list[tuple[float, float, float, float]]) -> PriceData:
    ts = [T0 + timedelta(minutes=15 * k) for k in range(len(rows))]
    o, h, lo, c = (np.array([r[i] for r in rows]) for i in range(4))
    return PriceData(ts, o, h, lo, c)


# 16 bars of 15m: opens 100, dips to 99.0 (down run from bar 1), CISD at bar 4, rallies
ROWS = [
    (100.0, 100.1, 99.95, 100.05),  # up candle
    (99.9, 99.95, 99.5, 99.6),  # down run starts: open 99.9
    (99.6, 99.65, 99.0, 99.2),
    (99.2, 99.4, 99.1, 99.3),
    (99.3, 100.0, 99.25, 99.95),  # closes above 99.9: bullish CISD
    *[(99.95 + 0.05 * k, 100.1 + 0.05 * k, 99.9 + 0.05 * k, 100.0 + 0.05 * k) for k in range(11)],
]


def run_trade(p: P, rows: list[tuple[float, float, float, float]], smt: np.ndarray | None = None):
    d = candle(rows)
    n = len(d)
    entry, stop, target = np.zeros(n, dtype=np.int8), np.full(n, np.nan), np.full(n, np.nan)
    h1 = htf([T0], a(0), a(0), a(0), a(0), [0] * n)
    bull, bear = ict.cisd(d.open, d.close)
    s = smt if smt is not None else np.zeros(n, dtype=np.bool_)
    OneCandleIct._trade(
        p,
        d,
        np.arange(n),
        1,
        timedelta(minutes=15),
        a(0.8),
        h1,
        bull,
        bear,
        s,
        np.zeros(n, dtype=np.bool_),
        entry,
        stop,
        target,
    )
    return entry, stop, target


def test_cisd_trigger_after_the_manipulation_leg() -> None:
    entry, stop, target = run_trade(P(), ROWS)
    assert np.flatnonzero(entry).tolist() == [4]
    leg = 100.0 - 99.0
    assert stop[4] == pytest.approx(99.95 - 99.0 + 0.1 * 0.8)
    assert target[4] == pytest.approx(100.0 + 2 * leg - 99.95)
    # leg too small for the threshold (needs 2 x 0.8)
    assert not run_trade(P(min_manip_atr=2.0), ROWS)[0].any()


def test_ifvg_trigger_and_smt_gate() -> None:
    rows = list(ROWS)
    # a bearish FVG on the way down: low[1]=99.5 above high[3]=99.4, closed through at bar 4
    entry, _, _ = run_trade(P(trigger="ifvg"), rows)
    assert np.flatnonzero(entry).tolist() == [4]
    smt_p = OneCandleIctSmt.Params()
    assert not run_trade(smt_p, rows)[0].any()  # no divergence seen
    div = np.zeros(len(rows), dtype=np.bool_)
    div[2] = True  # SMT at the manipulation low
    assert np.flatnonzero(run_trade(smt_p, rows, div)[0]).tolist() == [4]


def test_registered_and_needs_companion() -> None:
    assert STRATEGIES["one_candle_ict"] is OneCandleIct
    assert STRATEGIES["one_candle_ict_smt"] is OneCandleIctSmt
    assert OneCandleIctSmt.needs_companion
    assert not OneCandleIct.needs_companion
    assert OneCandleIctSmt.grid == OneCandleIct.grid


def _random_fx_15m(days: int, seed: int) -> PriceData:
    start = datetime(2024, 1, 7, 22, tzinfo=UTC)  # Sunday 17:00 New York (EST)
    ts = expected_bar_starts(AssetClass.FX, Timeframe.M15, start, start + timedelta(days=days))
    rng = np.random.default_rng(seed)
    c = 2000 * np.exp(np.cumsum(rng.normal(0, 0.0015, len(ts))))
    o = np.concatenate([[c[0]], c[:-1]])
    h, lo = np.maximum(o, c) * 1.0008, np.minimum(o, c) * 0.9992
    comp = 25 * np.exp(np.cumsum(rng.normal(0, 0.002, len(ts))))
    return PriceData(ts, o, h, lo, c, CompanionData(comp * 1.001, comp * 0.999, comp))


def test_full_model_is_causal_and_trades_on_random_data() -> None:
    d = _random_fx_15m(90, 3)
    loose = dict(min_manip_atr=0.0, min_rr=0.0, htf_fvg_min_atr=0.0, eq_tol_atr=1.0)
    for cls in (OneCandleIct, OneCandleIctSmt):
        p = cls.Params(**loose)
        full = cls().generate_signals(d, p)
        assert np.count_nonzero(full.entry) >= 3, cls.name
        n = len(d)
        for cut in (n // 2, (2 * n) // 3 + 7):
            part = cls().generate_signals(
                PriceData(
                    d.ts[:cut],
                    d.open[:cut],
                    d.high[:cut],
                    d.low[:cut],
                    d.close[:cut],
                    CompanionData(
                        d.companion.high[:cut], d.companion.low[:cut], d.companion.close[:cut]
                    )
                    if d.companion
                    else None,
                ),
                p,
            )
            assert (full.entry[:cut] == part.entry).all(), cls.name
            assert (full.exit_long[:cut] == part.exit_long).all(), cls.name
            np.testing.assert_array_equal(full.stop_distance[:cut], part.stop_distance)
    # the SMT version without a companion series cannot trade
    bare = PriceData(d.ts, d.open, d.high, d.low, d.close)
    assert not OneCandleIctSmt().generate_signals(bare, OneCandleIctSmt.Params(**loose)).entry.any()
    # hourly bars: the model needs 5m/15m bars
    hourly = PriceData(
        [d.ts[0] + timedelta(hours=k) for k in range(500)],
        d.open[:500],
        d.high[:500],
        d.low[:500],
        d.close[:500],
    )
    assert not OneCandleIct().generate_signals(hourly, OneCandleIct.Params(**loose)).entry.any()
