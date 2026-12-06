from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from app.agents.strategy import ict
from app.agents.strategy.engine import CostModel, simulate
from app.agents.strategy.strategies import STRATEGIES, CandleRangeSweep, PriceData, Signals
from app.agents.technical import indicators as ind
from app.core.config import UnitRule
from app.core.enums import AssetClass, Timeframe
from app.core.market_calendar import expected_bar_starts

P = CandleRangeSweep.Params
START = datetime(2024, 6, 3, 21, tzinfo=UTC)  # Monday 17:00 New York (EDT): a 4h candle opens
WARMUP = [(100.0, 100.6, 99.6, 100.2), (100.2, 100.8, 99.8, 100.4), (100.4, 100.9, 99.9, 100.3)]


def four_hour(rows: list[tuple[float, float, float, float]]) -> PriceData:
    ts = [START + timedelta(hours=4 * k) for k in range(len(rows))]
    return PriceData.of(ts, *(np.array([r[i] for r in rows]) for i in range(4)))


def test_long_after_a_sweep_of_the_previous_low() -> None:
    rows = [
        *WARMUP,
        (100.3, 102.0, 100.0, 101.5),  # candle 1: range 100.0-102.0
        (101.5, 101.8, 99.4, 100.8),  # candle 2: wick to 99.4, closes 100.8 back inside
        (100.8, 101.6, 100.5, 101.4),  # candle 3: entry at its open
    ]
    d = four_hour(rows)
    sig = CandleRangeSweep().generate_signals(d, P(atr_period=3))
    assert np.flatnonzero(sig.entry).tolist() == [4]  # decided at candle 2's close
    assert sig.entry[4] == 1
    atr = ind.atr(d.high, d.low, d.close, 3)
    assert sig.stop_distance[4] == pytest.approx(100.8 - 99.4 + 0.1 * atr[4])
    assert sig.target_distance is not None
    assert sig.target_distance[4] == pytest.approx(2 * sig.stop_distance[4])
    assert not sig.exit_long.any()
    assert not sig.exit_short.any()


def test_short_both_sides_and_close_outside() -> None:
    short = [
        *WARMUP,
        (100.3, 102.0, 100.0, 101.5),
        (101.5, 102.6, 101.0, 101.2),
        (101.2, 101.3, 100.5, 100.6),
    ]
    assert CandleRangeSweep().generate_signals(four_hour(short), P(atr_period=3)).entry[4] == -1
    both = [
        *WARMUP,
        (100.3, 102.0, 100.0, 101.5),
        (101.5, 102.6, 99.4, 101.2),
        (101.2, 101.3, 100.5, 100.6),
    ]
    assert not CandleRangeSweep().generate_signals(four_hour(both), P(atr_period=3)).entry.any()
    outside = [
        *WARMUP,
        (100.3, 102.0, 100.0, 101.5),
        (101.5, 101.8, 99.4, 99.8),
        (99.8, 100.0, 99.0, 99.2),
    ]
    assert not CandleRangeSweep().generate_signals(four_hour(outside), P(atr_period=3)).entry.any()
    no_short = P(atr_period=3, allow_short=False)
    assert not CandleRangeSweep().generate_signals(four_hour(short), no_short).entry.any()


def _random_15m(days: int, seed: int) -> PriceData:
    start = datetime(2024, 1, 7, 22, tzinfo=UTC)  # Sunday 17:00 New York (EST)
    ts = expected_bar_starts(AssetClass.FX, Timeframe.M15, start, start + timedelta(days=days))
    rng = np.random.default_rng(seed)
    c = 2000 * np.exp(np.cumsum(rng.normal(0, 0.0015, len(ts))))
    o = np.concatenate([[c[0]], c[:-1]])
    return PriceData.of(ts, o, np.maximum(o, c) * 1.0007, np.minimum(o, c) * 0.9993, c)


def test_on_15m_bars_matches_the_4h_rule_and_is_causal() -> None:
    d = _random_15m(120, 5)
    p = P()
    sig = CandleRangeSweep().generate_signals(d, p)
    entries = np.flatnonzero(sig.entry)
    assert len(entries) > 30
    h4 = ict.higher_timeframe(
        d.ts, d.open, d.high, d.low, d.close, timedelta(minutes=15), Timeframe.H4
    )
    for i in entries:
        k = int(h4.current[i])
        assert d.ts[i] + timedelta(minutes=15) == h4.ts[k] + timedelta(
            hours=4
        )  # last bar of candle 2
        swept_low = h4.low[k] < h4.low[k - 1]
        assert sig.entry[i] == (1 if swept_low else -1)
        assert h4.low[k - 1] < h4.close[k] < h4.high[k - 1]
    for cut in (len(d) // 3, len(d) // 2 + 5):
        part = CandleRangeSweep().generate_signals(
            PriceData(d.ts[:cut], d.open[:cut], d.high[:cut], d.low[:cut], d.close[:cut]), p
        )
        assert (part.entry == sig.entry[:cut]).all()
        np.testing.assert_array_equal(part.stop_distance, sig.stop_distance[:cut])
    daily = PriceData.of([START + timedelta(days=k) for k in range(30)], *([1.0] * 30,) * 4)
    assert not CandleRangeSweep().generate_signals(daily, p).entry.any()
    assert STRATEGIES["candle_range_4h"] is CandleRangeSweep
    assert CandleRangeSweep.reverse_on_opposite is False


def test_bracket_mode_ignores_opposite_signals() -> None:
    ts = [START + timedelta(hours=k) for k in range(6)]
    d = PriceData.of(ts, [100] * 6, [100.5] * 6, [99.5] * 6, [100] * 6)
    entry = np.array([1, 0, -1, 0, 0, 0], dtype=np.int8)
    none = np.zeros(6, dtype=bool)
    sig = Signals(entry, none, none, np.full(6, 5.0))
    zero = CostModel(0, 0, 0, 0, 0, 0, 0, 0)
    kw = dict(
        cost=zero,
        unit_rule=UnitRule(step=1, min=1),
        risk_fraction=0.01,
        initial_equity=10_000,
        quote_to_account=np.ones(6),
        rollovers=[0] * 6,
        start=0,
        end=5,
    )
    flip = simulate(d, sig, **kw)  # type: ignore[arg-type]
    assert [t.exit_reason for t in flip.trades] == ["SIGNAL", "END"]
    bracket = simulate(d, sig, reverse_on_opposite=False, **kw)  # type: ignore[arg-type]
    assert [(t.direction, t.exit_reason) for t in bracket.trades] == [(1, "END")]
