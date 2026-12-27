"""Previous-day high/low break and retest (A-146)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from app.agents.strategy.engine import CostModel, simulate
from app.agents.strategy.prev_day_break import PrevDayBreak
from app.agents.strategy.strategies import STRATEGIES, PriceData
from app.core.config import UnitRule

P = PrevDayBreak.Params
OPEN = datetime(2024, 1, 8, 22, tzinfo=UTC)  # Monday 17:00 New York
DAY = 96  # 15m bars


def bars(tail: list[tuple[float, float, float]], flip: bool = False) -> PriceData:
    """Two quiet days ranging 98-102 around 100, then (high, low, close) bars."""
    hlc = [(102.0, 98.0, 100.0) if i % DAY == 10 else (100.3, 99.7, 100.0) for i in range(2 * DAY)]
    hlc += tail
    h, low, c = (np.array([x[j] for x in hlc]) for j in range(3))
    if flip:
        h, low, c = 200 - low, 200 - h, 200 - c
    return PriceData.of(
        [OPEN + timedelta(minutes=15 * i) for i in range(len(hlc))], np.r_[c[0], c[:-1]], h, low, c
    )


BREAK = [(102.4, 99.9, 102.2), (102.7, 102.1, 102.5), (102.8, 102.3, 102.6), (102.9, 102.4, 102.7)]
AWAY = [(103.2, 102.6, 103.0), (103.3, 102.8, 103.0)]
RETEST = [(103.0, 101.9, 102.1), (102.6, 102.0, 102.5)]
B = 2 * DAY  # first bar of the third day


@pytest.mark.parametrize("flip", [False, True])
def test_enters_on_the_first_touch_after_two_closes(flip: bool) -> None:
    sig = PrevDayBreak().generate_signals(bars(BREAK + AWAY + RETEST, flip), P(reward_r=2))
    assert np.flatnonzero(sig.entry).tolist() == [B + 6]
    assert sig.entry[B + 6] == (-1 if flip else 1)
    assert sig.stop_distance[B + 6] == pytest.approx(2.1)  # 102.1 to the middle, 100
    assert sig.target_distance is not None
    assert sig.target_distance[B + 6] == pytest.approx(4.2)


def test_waits_for_the_candle_close_and_skips_a_failed_retest() -> None:
    s = PrevDayBreak()
    ok = s.generate_signals(bars(BREAK + AWAY + RETEST), P(entry="close"))
    assert np.flatnonzero(ok.entry).tolist() == [B + 7]  # the 30m candle's last bar
    failed = [(103.0, 101.9, 102.1), (102.2, 101.0, 101.5)]
    assert (
        not s.generate_signals(bars(BREAK + AWAY + failed), P(entry="close")).entry[: B + 8].any()
    )


def test_no_setup_without_two_closes_in_time() -> None:
    s = PrevDayBreak()
    one = [*BREAK[:2], (102.6, 101.7, 101.8), (102.0, 101.5, 101.8), *AWAY[:1], *RETEST]
    assert not s.generate_signals(bars(one), P()).entry.any()
    # the retest comes in the second candle after the break
    assert not s.generate_signals(bars(BREAK + AWAY + RETEST), P(window=1)).entry.any()
    assert s.generate_signals(bars(BREAK + RETEST), P(window=1)).entry[B + 4] == 1
    short = bars(BREAK + AWAY + RETEST, flip=True)
    assert not s.generate_signals(short, P(allow_short=False)).entry.any()


def test_stop_variants() -> None:
    s, d, i = PrevDayBreak(), bars(BREAK + AWAY + RETEST), B + 6
    stops = {
        k: s.generate_signals(d, P(stop=k)).stop_distance[i] for k in ("range25", "atr2", "candles")
    }
    assert stops["range25"] == pytest.approx(1.1)  # 102.1 to 101
    assert stops["candles"] > 102.1 - 99.9  # beyond the low of the first breakout candle
    assert stops["atr2"] > 0


def test_signals_do_not_use_later_bars() -> None:
    d = bars(BREAK + AWAY + RETEST + AWAY * 3)
    for p in (P(), P(entry="close"), P(stop="candles"), P(stop="atr2")):
        full = PrevDayBreak().generate_signals(d, p)
        for cut in range(B + 1, len(d)):
            part = PrevDayBreak().generate_signals(
                PriceData.of(d.ts[:cut], *(x[:cut] for x in (d.open, d.high, d.low, d.close))), p
            )
            np.testing.assert_array_equal(part.entry, full.entry[:cut])
            np.testing.assert_allclose(part.stop_distance, full.stop_distance[:cut])


def test_needs_bars_faster_than_30_minutes() -> None:
    d = bars(BREAK + AWAY + RETEST)
    hourly = PriceData.of(
        [OPEN + timedelta(hours=i) for i in range(len(d))], d.open, d.high, d.low, d.close
    )
    assert not PrevDayBreak().generate_signals(hourly, P()).entry.any()
    assert STRATEGIES["prev_day_break_retest"] is PrevDayBreak


@pytest.mark.parametrize("flip", [False, True])
def test_target_is_exactly_twice_the_risk_from_the_real_entry(flip: bool) -> None:
    """Also when the entry bar opens away from the signal's close, and after costs."""
    assert PrevDayBreak.grid["reward_r"] == [2.0]
    d = bars(BREAK + AWAY + RETEST + AWAY, flip)
    d.open[B + 7] += 0.3
    n = len(d)
    for p in PrevDayBreak.combinations():
        sim = simulate(
            d,
            PrevDayBreak().generate_signals(d, p),
            initial_equity=100_000,
            risk_fraction=0.01,
            quote_to_account=np.ones(n),
            cost=CostModel(0, 0, 0.02, 0.01, 0, 0, 0, 0),
            unit_rule=UnitRule(step=1, min=1),
            rollovers=[0] * n,
            start=0,
            end=n - 1,
            reverse_on_opposite=False,
        )
        (t,) = sim.trades
        assert abs(t.target_price - t.entry_price) == pytest.approx(
            2 * abs(t.entry_price - t.stop_price)
        )
