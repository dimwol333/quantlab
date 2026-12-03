from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from app.agents.strategy import ict
from app.core.enums import Timeframe


def arr(*v: float) -> np.ndarray:
    return np.array(v, dtype=np.float64)


def test_fvg_bullish_and_bearish_with_break_and_inversion() -> None:
    # candles 0-2: bullish gap between high[0]=10.5 and low[2]=11.0; candle 4 closes below it
    high = arr(10.5, 11.8, 12.0, 11.5, 10.6)
    low = arr(10.0, 10.4, 11.0, 10.9, 10.0)
    close = arr(10.4, 11.7, 11.8, 11.0, 10.2)
    atr = np.full(5, 0.5)
    gaps = ict.fvgs(high, low, close, atr, min_size_atr=0.5)
    gap = next(z for z in gaps if z.direction == 1)
    assert (gap.kind, gap.direction, gap.bottom, gap.top, gap.formed) == ("FVG", 1, 10.5, 11.0, 2)
    # candles 2-4 also leave a bearish gap: low[2]=11.0 above high[4]=10.6
    other = next(z for z in gaps if z.direction == -1)
    assert (other.bottom, other.top, other.formed) == (10.6, 11.0, 4)
    assert gap.invalidated == 4  # a body closed below 10.5
    assert gap.active(3)
    assert not gap.active(4)
    assert not gap.active(1)  # not known before candle 2 closes
    (inv,) = ict.inverse_fvgs([gap], close)
    assert (inv.kind, inv.direction, inv.formed) == ("IFVG", -1, 4)
    # too small for the threshold
    assert ict.fvgs(high, low, close, atr, min_size_atr=2.0) == []
    # bearish gap
    bear = ict.fvgs(
        arr(12, 11.6, 10.4), arr(11.5, 10.2, 10.0), arr(11.6, 10.3, 10.1), np.full(3, 0.1), 0.0
    )
    assert [(z.direction, z.bottom, z.top) for z in bear] == [(-1, 10.4, 11.5)]


def test_swing_points_are_known_only_n_bars_later() -> None:
    high = arr(1, 2, 5, 2, 1, 1)
    low = arr(0.5, 1, 4, 1, 0.2, 0.5)
    highs, lows = ict.swing_points(high, low, 2)
    assert highs == [(2, 4)]
    assert lows == []  # the low at bar 4 needs two later bars; only one exists


def test_order_block_and_breaker() -> None:
    #           0     1     2     3     4     5     6     7     8
    open_ = arr(10.0, 10.4, 10.8, 10.6, 10.2, 10.0, 10.3, 11.0, 11.4)
    close = arr(10.4, 10.8, 10.6, 10.2, 10.0, 10.3, 11.0, 11.4, 9.0)
    high = arr(10.5, 11.0, 11.2, 10.7, 10.3, 10.4, 11.1, 11.5, 11.4)
    low = arr(9.9, 10.3, 10.5, 10.1, 9.8, 9.9, 10.2, 10.9, 8.9)
    obs = ict.order_blocks(open_, high, low, close, swing=1)
    # swing high at bar 2 (11.2, known at 3); swing low at 4 (known at 5);
    # bar 7 closes 11.4 > 11.2: bullish BOS; the last down candle since the low is bar 4
    bull = [z for z in obs if z.direction == 1]
    assert [(z.bottom, z.top, z.formed) for z in bull] == [(9.8, 10.3, 7)]
    assert bull[0].invalidated == 8  # bar 8 closes 9.0 below the OB
    breakers = ict.breaker_blocks(bull, close)
    assert [(z.kind, z.direction, z.formed) for z in breakers] == [("BREAKER", -1, 8)]


def test_equal_lows_form_a_liquidity_pool() -> None:
    low = arr(5, 3, 1.00, 3, 5, 3, 1.02, 3, 5)
    high = low + 1
    pools = ict.equal_levels(high, low, np.full(9, 0.1), swing=2, tol_atr=0.5, lookback=10)
    assert [(p.direction, p.level, p.formed) for p in pools] == [(-1, 1.0, 8)]
    assert ict.equal_levels(high, low, np.full(9, 0.01), swing=2, tol_atr=0.5, lookback=10) == []


def test_cisd() -> None:
    # down run starts at bar 1 (open 10.0); bar 4 closes above 10.0: bullish CISD
    open_ = arr(9.8, 10.0, 9.7, 9.5, 9.4, 10.3)
    close = arr(10.0, 9.7, 9.5, 9.4, 10.2, 10.1)
    bull, bear = ict.cisd(open_, close)
    assert np.flatnonzero(bull).tolist() == [4]
    # bar 0 is an up candle (open 9.8); bar 1 closes 9.7 below it: bearish CISD.
    # Later, the up run from bar 4 (open 9.4) is never closed below.
    assert np.flatnonzero(bear).tolist() == [1]
    _, bear2 = ict.cisd(arr(10, 10.2, 10.4), arr(10.2, 10.4, 9.9))
    assert np.flatnonzero(bear2).tolist() == [2]


def test_smt_divergence() -> None:
    low = arr(10, 9.8, 9.9, 9.5)
    comp_low = arr(20, 19.6, 19.8, 19.7)  # silver holds above its recent low
    bull, bear = ict.smt(low, low + 1, comp_low, comp_low + 1, lookback=3)
    assert np.flatnonzero(bull).tolist() == [3]
    assert not bear.any()
    both, _ = ict.smt(low, low + 1, arr(20, 19.6, 19.8, 19.5), arr(21, 20.6, 20.8, 20.5), 3)
    assert not both.any()  # both made new lows: no divergence
    nan, _ = ict.smt(low, low + 1, np.full(4, np.nan), np.full(4, np.nan), 3)
    assert not nan.any()


def test_higher_timeframe_candles_are_only_seen_once_closed() -> None:
    start = datetime(2024, 6, 3, 13, tzinfo=UTC)  # 09:00 New York (EDT): a 4h candle opens
    ts = [start + timedelta(minutes=15 * k) for k in range(20)]  # 5 hours of 15m bars
    o = np.arange(20, dtype=np.float64)
    h, lo, c = o + 0.5, o - 0.5, o + 0.2
    htf = ict.higher_timeframe(ts, o, h, lo, c, timedelta(minutes=15), Timeframe.H4)
    assert htf.ts[0] == start
    assert htf.open[0] == 0.0
    assert htf.high[0] == 15.5  # 16 bars of the 09:00-13:00 candle
    assert htf.close[0] == pytest.approx(15.2)
    assert htf.current[:16].tolist() == [0] * 16
    assert htf.current[16] == 1
    # the 09:00 candle is complete only at the close of its last 15m bar (index 15)
    assert htf.closed[14] == -1
    assert htf.closed[15] == 0
    assert htf.closed[19] == 0


def test_everything_is_causal() -> None:
    rng = np.random.default_rng(9)
    n = 600
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    o = np.concatenate([[c[0]], c[:-1]])
    h, lo = np.maximum(o, c) * 1.002, np.minimum(o, c) * 0.998
    atr = np.full(n, float(np.mean(h - lo)))
    comp = c * (1 + rng.normal(0, 0.003, n))

    def zones(m: int) -> list[ict.Zone]:
        gaps = ict.fvgs(h[:m], lo[:m], c[:m], atr[:m], 0.1)
        obs = ict.order_blocks(o[:m], h[:m], lo[:m], c[:m], 2)
        return gaps + ict.inverse_fvgs(gaps, c[:m]) + obs + ict.breaker_blocks(obs, c[:m])

    full = zones(n)
    assert len(full) > 20
    for cut in (150, 333, 480):
        expected = {
            (
                z.kind,
                z.direction,
                z.bottom,
                z.top,
                z.formed,
                z.invalidated if z.invalidated is not None and z.invalidated < cut else None,
            )
            for z in full
            if z.formed < cut
        }
        got = {(z.kind, z.direction, z.bottom, z.top, z.formed, z.invalidated) for z in zones(cut)}
        assert got == expected
        b_full, s_full = ict.cisd(o, c)
        b_cut, s_cut = ict.cisd(o[:cut], c[:cut])
        assert (b_full[:cut] == b_cut).all()
        assert (s_full[:cut] == s_cut).all()
        m_full, _ = ict.smt(lo, h, comp * 0.998, comp * 1.002, 10)
        m_cut, _ = ict.smt(lo[:cut], h[:cut], comp[:cut] * 0.998, comp[:cut] * 1.002, 10)
        assert (m_full[:cut] == m_cut).all()
