"""Engine (hand-computed cases and a vectorbt cross-check), strategies, metrics, Agent 5."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
import vectorbt as vbt

from app.agents.strategy.agent import BacktestAgent, InsufficientHistoryError
from app.agents.strategy.engine import CostModel, rollover_counts, simulate
from app.agents.strategy.metrics import compute_metrics, deflated_sharpe_ratio, max_drawdown
from app.agents.strategy.models import BacktestInput, BacktestSnapshot
from app.agents.strategy.strategies import (
    STRATEGIES,
    AsiaSweep,
    AsiaSweepTrend,
    BollingerReversion,
    DonchianBreakout,
    LiquiditySweep,
    LiquiditySweepTrend,
    LondonSweep,
    LondonSweepTrend,
    MacdTrend,
    MaCrossoverAtr,
    OneCandle,
    PriceData,
    RsiMeanReversion,
    SessionSweep,
    SessionSweepTrend,
    Signals,
    TrendPullback,
    daily_trend,
    get_strategy,
)
from app.agents.technical import indicators as ind
from app.core.config import UnitRule, get_yaml_config
from app.core.enums import AssetClass

CFG = get_yaml_config()
ZERO = CostModel(0, 0, 0, 0, 0, 0, 0, 0)
T0 = datetime(2020, 1, 1, tzinfo=UTC)


def data(
    o: list[float], h: list[float], lo: list[float], c: list[float], hours: int = 24
) -> PriceData:
    ts = [T0 + timedelta(hours=hours * i) for i in range(len(c))]
    return PriceData(ts, *(np.array(x, dtype=float) for x in (o, h, lo, c)))


def signals(
    n: int, entries: dict[int, int], stop: float, xl: tuple[int, ...] = (), xs: tuple[int, ...] = ()
) -> Signals:
    e = np.zeros(n, dtype=np.int8)
    for i, v in entries.items():
        e[i] = v
    exit_long = np.zeros(n, dtype=bool)
    exit_short = np.zeros(n, dtype=bool)
    exit_long[list(xl)] = True
    exit_short[list(xs)] = True
    return Signals(e, exit_long, exit_short, np.full(n, stop))


def run(
    d: PriceData,
    s: Signals,
    cost: CostModel = ZERO,
    rule: UnitRule | None = None,
    rollovers: list[int] | None = None,
    q2a: float = 1.0,
):  # type: ignore[no-untyped-def]
    n = len(d)
    return simulate(
        d,
        s,
        cost=cost,
        unit_rule=rule or UnitRule(step=1, min=1),
        risk_fraction=0.01,
        initial_equity=10_000,
        quote_to_account=np.full(n, q2a),
        rollovers=rollovers or [0] * n,
        start=0,
        end=n - 1,
    )


D1 = data(
    o=[10, 10, 11, 12, 11, 13],
    h=[10.5, 10.5, 12, 12.5, 11.5, 13.5],
    lo=[9.5, 9.5, 10.5, 11.5, 8, 12.5],
    c=[10, 10.5, 11.5, 12, 9, 13],
)


def test_next_open_fill_risk_sizing_and_stop() -> None:
    sim = run(D1, signals(6, {1: 1}, 2.0))
    (t,) = sim.trades
    assert (t.entry_index, t.entry_price, t.units, t.stop_price) == (2, 11.0, 50, 9.0)
    assert (t.exit_index, t.exit_price, t.exit_reason) == (4, 9.0, "STOP")
    assert t.net_pnl == pytest.approx(-100)
    assert t.r_multiple == pytest.approx(-1)
    assert sim.equity.tolist() == pytest.approx([10_000, 10_000, 10_025, 10_050, 9_900, 9_900])
    assert sim.in_position.tolist() == [False, False, True, True, False, False]


def test_gap_through_stop_fills_at_open_and_short_side() -> None:
    d = data(
        o=[10, 10, 10, 13],
        h=[10.2, 10.2, 10.5, 13.5],
        lo=[9.8, 9.8, 9.5, 12.5],
        c=[10, 10, 10.2, 13],
    )
    sim = run(d, signals(4, {1: -1}, 1.0))
    (t,) = sim.trades
    assert t.direction == -1
    assert t.stop_price == 11.0
    assert t.exit_price == 13.0
    assert t.exit_reason == "STOP"
    assert t.r_multiple == pytest.approx(-3.0)


def with_target(s: Signals, target: float) -> Signals:
    return Signals(
        s.entry, s.exit_long, s.exit_short, s.stop_distance, np.full(len(s.entry), target)
    )


def test_take_profit_target_exits_intrabar() -> None:
    # long at bar 2 open 11, stop 9, target 12: bar 2's high reaches 12
    (t,) = run(D1, with_target(signals(6, {1: 1}, 2.0), 1.0)).trades
    assert (t.entry_index, t.exit_index, t.exit_price, t.exit_reason) == (2, 2, 12.0, "TARGET")
    assert t.r_multiple == pytest.approx(0.5)

    # short: a gap below the target fills at the (better) open
    d = data(
        o=[10, 10, 10, 8.5],
        h=[10.2, 10.2, 10.3, 8.8],
        lo=[9.8, 9.8, 9.6, 8.2],
        c=[10, 10, 9.9, 8.5],
    )
    (s,) = run(d, with_target(signals(4, {1: -1}, 1.0), 1.0)).trades
    assert (s.exit_index, s.exit_price, s.exit_reason) == (3, 8.5, "TARGET")

    # stop and target touched in the same bar: the stop is assumed first
    wide = data(o=[10, 10, 10], h=[10.1, 10.1, 12], lo=[9.9, 9.9, 8], c=[10, 10, 10])
    (w,) = run(wide, with_target(signals(3, {1: 1}, 1.0), 1.0)).trades
    assert w.exit_reason == "STOP"

    # NaN / non-positive targets mean no target
    (n,) = run(D1, with_target(signals(6, {1: 1}, 2.0), float("nan"))).trades
    assert n.exit_reason == "STOP"
    (z,) = run(D1, with_target(signals(6, {1: 1}, 2.0), 0.0)).trades
    assert z.exit_reason == "STOP"


def test_exit_signal_reversal_costs_and_end() -> None:
    d = data(o=[100] * 6, h=[101] * 6, lo=[99] * 6, c=[100, 100, 100, 100, 100, 100])
    cost = CostModel(
        half_spread_bps=5,
        slippage_bps=5,
        half_spread_abs=0,
        slippage_abs=0,
        commission_per_unit=0.01,
        min_commission=1.0,
        swap_long_annual=0,
        swap_short_annual=0,
    )
    sim = run(d, signals(6, {0: 1, 2: -1}, 10.0), cost=cost)
    first, second = sim.trades
    assert first.entry_price == pytest.approx(100.1)
    assert first.exit_price == pytest.approx(99.9)
    assert first.exit_reason == "SIGNAL"
    assert first.exit_index == 3
    assert second.direction == -1
    assert second.entry_index == 3
    assert second.exit_reason == "END"
    # units 10 (budget 100 / stop 10); commission max(1, 0.01 x 10) = 1 per side
    assert first.units == 10
    assert first.costs == pytest.approx(2.0)
    assert first.net_pnl == pytest.approx(-0.2 * 10 - 2)
    assert sim.equity[-1] == pytest.approx(10_000 + first.net_pnl + second.net_pnl)
    exits = run(d, signals(6, {0: 1}, 10.0, xl=(1,)))
    assert exits.trades[0].exit_index == 2
    assert exits.trades[0].exit_reason == "SIGNAL"
    nan_stop = run(
        d,
        Signals(
            np.array([1, 0, 0, 0, 0, 0], dtype=np.int8),
            np.zeros(6, bool),
            np.zeros(6, bool),
            np.full(6, np.nan),
        ),
    )
    assert nan_stop.trades == []
    too_small = run(d, signals(6, {0: 1}, 10.0), rule=UnitRule(step=1000, min=1000))
    assert too_small.trades == []


def test_fx_swap_and_conversion() -> None:
    d = data(o=[1.0] * 4, h=[1.001] * 4, lo=[0.999] * 4, c=[1.0] * 4)
    cost = CostModel(0, 0, 0, 0, 0, 0, swap_long_annual=-0.0365, swap_short_annual=0)
    sim = run(
        d,
        signals(4, {0: 1}, 0.005),
        cost=cost,
        rule=UnitRule(step=1000, min=1000),
        rollovers=[0, 1, 1, 1],
        q2a=2.0,
    )
    (t,) = sim.trades
    assert t.units == 10_000  # budget 100 / (0.005 x 2.0)
    # held through rollovers at bars 2 and 3: 10,000 x 1.0 x 2.0 x 0.0365/365 x 2
    assert t.costs == pytest.approx(4.0)
    assert t.net_pnl == pytest.approx(-4.0)
    assert t.risk_amount == pytest.approx(100.0)


def test_rollover_counts_and_cost_model() -> None:
    ts = [
        datetime(2024, 1, 8, 21, tzinfo=UTC),
        datetime(2024, 1, 8, 23, tzinfo=UTC),
        datetime(2024, 1, 12, 21, tzinfo=UTC),
        datetime(2024, 1, 14, 23, tzinfo=UTC),
    ]
    assert rollover_counts(ts, AssetClass.FX) == [0, 1, 3, 3]  # Fri->Sun accrues 3 days
    assert rollover_counts(ts, AssetClass.STOCK) == [0, 0, 0, 0]
    fx = CostModel.from_config(CFG.backtest.costs[AssetClass.FX], AssetClass.FX, "JPY")
    assert fx.impact(150.0) == pytest.approx(0.8 * 0.01 / 2 + 0.2 * 0.01)
    gold = CostModel.from_config(
        CFG.backtest.costs[AssetClass.FX], AssetClass.FX, "USD", CFG.risk.metals["XAU"]
    )
    assert gold.impact(2400.0) == pytest.approx(30 * 0.01 / 2 + 10 * 0.01)
    st = CostModel.from_config(CFG.backtest.costs[AssetClass.STOCK], AssetClass.STOCK, "USD")
    assert st.impact(100.0) == pytest.approx(100 * 3 / 1e4)
    assert st.swap_long_annual == 0
    assert st.commission(0) == 0
    assert st.commission(10) == 1.0
    assert st.commission(1000) == 5.0


def random_walk(n: int, seed: int) -> PriceData:
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    o = np.concatenate([[c[0]], c[:-1]])
    return PriceData(
        [T0 + timedelta(days=i) for i in range(n)],
        o,
        np.maximum(o, c) * 1.002,
        np.minimum(o, c) * 0.998,
        c,
    )


def test_engine_matches_vectorbt_on_long_only_trades() -> None:
    d = random_walk(800, 7)
    p = MaCrossoverAtr.Params(fast=10, slow=30, atr_mult=1000.0, allow_short=False)
    sig = MaCrossoverAtr().generate_signals(d, p)
    sim = simulate(
        d,
        sig,
        cost=ZERO,
        unit_rule=UnitRule(step=1, min=1),
        risk_fraction=0.5,
        initial_equity=1e9,
        quote_to_account=np.ones(800),
        rollovers=[0] * 800,
        start=0,
        end=799,
    )
    assert len(sim.trades) > 10
    price = d.open.copy()
    entries, exits, size = np.zeros(800, bool), np.zeros(800, bool), np.full(800, np.nan)
    for t in sim.trades:
        entries[t.entry_index], size[t.entry_index] = True, t.units
        exits[t.exit_index] = True
        if t.exit_reason == "END":
            price[t.exit_index] = d.close[t.exit_index]
    pf = vbt.Portfolio.from_signals(
        pd.Series(price),
        entries=pd.Series(entries),
        exits=pd.Series(exits),
        size=pd.Series(size),
        size_type="amount",
        init_cash=1e12,
        fees=0.0,
    )
    vbt_pnl = pf.trades.records_readable["PnL"].to_numpy()
    ours = np.array([t.net_pnl for t in sim.trades])
    np.testing.assert_allclose(ours, vbt_pnl, rtol=1e-9)


# ----------------------------------------------------------------- strategies


def test_strategy_signals_are_causal_and_correct() -> None:
    d = random_walk(400, 11)
    for name in STRATEGIES:
        strat = get_strategy(name)
        p = type(strat).Params()
        full = strat.generate_signals(d, p)
        cut = PriceData(d.ts[:300], d.open[:300], d.high[:300], d.low[:300], d.close[:300])
        part = strat.generate_signals(cut, p)
        assert (full.entry[:300] == part.entry).all(), name
        assert (full.exit_long[:300] == part.exit_long).all(), name
    c = np.array([10.0] * 25 + [12.0] + [10.0] * 5)
    don = DonchianBreakout().generate_signals(
        data(c.tolist(), (c + 0.1).tolist(), (c - 0.1).tolist(), c.tolist()),
        DonchianBreakout.Params(allow_short=False),
    )
    assert np.flatnonzero(don.entry).tolist() == [25]
    with pytest.raises(KeyError):
        get_strategy("nope")


def test_ma_and_rsi_signals() -> None:
    c = np.array([10.0] * 10 + [11, 12, 13, 14, 15] + [14, 13, 12, 11, 10, 9, 8])
    d = data(c.tolist(), (c + 0.5).tolist(), (c - 0.5).tolist(), c.tolist())
    ma = MaCrossoverAtr().generate_signals(d, MaCrossoverAtr.Params(fast=2, slow=5, atr_period=3))
    ups, downs = np.flatnonzero(ma.entry == 1), np.flatnonzero(ma.entry == -1)
    assert ups.tolist() == [10]
    assert len(downs) == 1
    assert ma.exit_long[downs[0]]
    rsi = RsiMeanReversion().generate_signals(
        d, RsiMeanReversion.Params(period=3, band=30.0, atr_period=3)
    )
    assert (rsi.entry == -1).any()
    assert rsi.exit_short.any()


def test_trend_pullback_buys_dips_only_with_the_trend() -> None:
    d = random_walk(600, 5)
    p = TrendPullback.Params(trend_period=50, rsi_period=2, pullback=20.0)
    sig = TrendPullback().generate_signals(d, p)
    trend, r = ind.ema(d.close, 50), ind.rsi(d.close, 2)
    longs, shorts = np.flatnonzero(sig.entry == 1), np.flatnonzero(sig.entry == -1)
    assert len(longs) > 0
    assert len(shorts) > 0
    for i in longs:
        assert d.close[i] > trend[i]
        assert r[i] < 20.0 <= r[i - 1]
    for i in shorts:
        assert d.close[i] < trend[i]
        assert r[i] > 80.0 >= r[i - 1]
    below = ~np.isnan(trend) & (d.close < trend)
    assert sig.exit_long[below].all()
    no_short = TrendPullback().generate_signals(d, p.model_copy(update={"allow_short": False}))
    assert not (no_short.entry == -1).any()


def test_macd_trend_crosses_and_filter() -> None:
    d = random_walk(600, 7)
    free = MacdTrend.Params(fast=8, slow=21, trend_filter=False)
    sig = MacdTrend().generate_signals(d, free)
    m = ind.macd(d.close, 8, 21, 9)
    ups = np.flatnonzero(sig.entry == 1)
    assert len(ups) > 0
    for i in ups:
        assert m.macd[i] > m.signal[i]
        assert m.macd[i - 1] <= m.signal[i - 1]
        assert sig.exit_short[i]
    filtered = MacdTrend().generate_signals(d, free.model_copy(update={"trend_filter": True}))
    ema200 = ind.ema(d.close, 200)
    assert all(d.close[i] > ema200[i] for i in np.flatnonzero(filtered.entry == 1))
    assert (np.abs(filtered.entry) <= np.abs(sig.entry)).all()
    with pytest.raises(ValueError, match="fast must be < slow"):
        MacdTrend.Params(fast=26, slow=12)


def test_bollinger_reversion_enters_outside_and_exits_at_middle() -> None:
    c = np.array([10.0, 10.1] * 15 + [9.0, 9.5, 10.2, 11.5, 10.0])
    d = data(c.tolist(), (c + 0.05).tolist(), (c - 0.05).tolist(), c.tolist())
    sig = BollingerReversion().generate_signals(
        d, BollingerReversion.Params(period=20, k=2.0, atr_period=3)
    )
    assert np.flatnonzero(sig.entry == 1).tolist() == [30]
    assert not sig.exit_long[30]
    assert sig.exit_long[32]
    assert np.flatnonzero(sig.entry == -1).tolist() == [33]
    assert sig.exit_short[34]


def _oscillating(n: int = 70) -> tuple[list[float], list[float], list[float], list[float]]:
    c = [100 + 5 * math.sin(2 * math.pi * k / 20) for k in range(n)]
    o = [c[0], *c[:-1]]
    h = [max(a, b) + 0.3 for a, b in zip(o, c, strict=True)]
    lo = [min(a, b) - 0.3 for a, b in zip(o, c, strict=True)]
    return o, h, lo, c


def test_liquidity_sweep_fades_a_sweep_of_the_range_high() -> None:
    o, h, lo, c = _oscillating()
    # bar 70 wicks above the range high and closes back inside: a buyside sweep
    o, h, lo, c = [*o, 104.0, 103.0], [*h, 106.5, 103.5], [*lo, 103.5, 102.0], [*c, 104.0, 102.5]
    d = data(o, h, lo, c)
    strat, p = LiquiditySweep(), LiquiditySweep.Params(range_period=40, swing=2)
    lv = strat.liquidity(d, p)
    i = 70
    assert lv.buyside[i] == pytest.approx(max(h[i - 40 : i - 2]))  # highest confirmed swing high
    assert lv.sellside[i] == pytest.approx(min(lo[i - 40 : i - 2]))
    assert lv.valid[i]
    assert lv.buyside_intact[i]
    sig = strat.generate_signals(d, p)
    assert np.flatnonzero(sig.entry).tolist() == [i]
    assert sig.entry[i] == -1
    assert sig.stop_distance[i] == pytest.approx(106.5 - 104.0 + 0.25 * lv.atr[i])
    assert sig.target_distance is not None
    assert sig.target_distance[i] == pytest.approx(104.0 - lv.sellside[i])
    assert sig.exit_long[i]
    half = strat.generate_signals(d, p.model_copy(update={"target_frac": 0.5}))
    assert half.target_distance is not None
    mid = (lv.buyside[i] + lv.sellside[i]) / 2
    assert half.target_distance[i] == pytest.approx(104.0 - mid)
    no_short = strat.generate_signals(d, p.model_copy(update={"allow_short": False}))
    assert not no_short.entry.any()


def test_liquidity_sweep_long_side_and_filters() -> None:
    o, h, lo, c = _oscillating()
    o, h, lo, c = [*o, 96.0], [*h, 96.5], [*lo, 93.5], [*c, 96.0]
    d = data(o, h, lo, c)
    p = LiquiditySweep.Params(range_period=40, swing=2)
    sig = LiquiditySweep().generate_signals(d, p)
    assert sig.entry[70] == 1
    assert sig.exit_short[70]
    # a close beyond the level earlier in the range means the liquidity is gone
    o2, h2, lo2, c2 = _oscillating()
    c2[60] = 93.0
    lo2[60] = 92.8
    o2, h2, lo2, c2 = [*o2, 96.0], [*h2, 96.5], [*lo2, 93.5], [*c2, 96.0]
    assert not LiquiditySweep().generate_signals(data(o2, h2, lo2, c2), p).entry[70]
    # a range narrower than min_range_atr x ATR is not traded
    wide = p.model_copy(update={"min_range_atr": 50.0})
    assert not LiquiditySweep().generate_signals(d, wide).entry.any()
    # reward below min_rr x risk is skipped
    picky = p.model_copy(update={"min_rr": 100.0})
    assert not LiquiditySweep().generate_signals(d, picky).entry.any()


def test_session_sweep_uses_the_previous_new_york_day() -> None:
    def bars(
        day: int, hl: list[tuple[float, float, float]]
    ) -> list[tuple[datetime, float, float, float]]:
        # 14:00 UTC onwards = New York morning, same New York date
        return [
            (datetime(2024, 6, day, 14 + k, tzinfo=UTC), hi, lw, cl)
            for k, (hi, lw, cl) in enumerate(hl)
        ]

    day1 = bars(
        3,
        [(101.0, 100.0, 100.5), (102.2, 100.4, 101.8), (101.9, 99.8, 100.2), (101.0, 100.0, 100.8)],
    )
    day2 = bars(4, [(101.2, 100.6, 101.0), (102.6, 100.9, 101.8), (101.9, 100.5, 100.7)])
    rows = day1 + day2
    ts = [r[0] for r in rows]
    cl = np.array([r[3] for r in rows])
    op = np.concatenate([[cl[0]], cl[:-1]])
    d = PriceData(ts, op, np.array([r[1] for r in rows]), np.array([r[2] for r in rows]), cl)
    p = SessionSweep.Params(atr_period=3)
    strat = SessionSweep()
    lv = strat.liquidity(d, p)
    assert np.isnan(lv.buyside[:4]).all()  # no previous day yet
    assert (lv.buyside[4], lv.sellside[4]) == (102.2, 99.8)
    sig = strat.generate_signals(d, p)
    assert np.flatnonzero(sig.entry).tolist() == [5]
    assert sig.entry[5] == -1
    assert sig.target_distance is not None
    assert sig.target_distance[5] == pytest.approx(101.8 - 99.8)
    # a close above the previous high earlier today: that liquidity was already taken
    broken = PriceData(ts, op, d.high, d.low, cl.copy())
    broken.close[4] = 102.4
    assert not strat.generate_signals(broken, p).entry[5]


def _hourly(start_ny_utc: datetime, rows: list[tuple[float, float, float]]) -> PriceData:
    ts = [start_ny_utc + timedelta(hours=k) for k in range(len(rows))]
    c = np.array([r[2] for r in rows])
    o = np.concatenate([[c[0]], c[:-1]])
    return PriceData(ts, o, np.array([r[0] for r in rows]), np.array([r[1] for r in rows]), c)


QUIET = (100.6, 99.6, 100.1)


def _asia_day(sweep_hour_ny: int, winter: bool = False) -> tuple[PriceData, int]:
    # starts 19:00 New York: 23:00 UTC in summer (EDT), 00:00 UTC next day in winter (EST)
    start = datetime(2024, 1, 8, 0, tzinfo=UTC) if winter else datetime(2024, 6, 3, 23, tzinfo=UTC)
    asia = [(101.0, 99.5, 100.2), (100.8, 99.0, 99.6), *[QUIET] * 5]  # 19:00-01:00 NY
    after = [QUIET] * 14  # 02:00-15:00 NY
    k = sweep_hour_ny - 2
    after[k] = (101.5, 100.4, 100.7)  # wick above the Asia high (101), close back inside
    return _hourly(start, asia + after), 7 + k


def test_asia_sweep_trades_sweeps_of_the_asia_range_in_the_london_window() -> None:
    strat, p = AsiaSweep(), AsiaSweep.Params(atr_period=3)
    d, i = _asia_day(sweep_hour_ny=3)
    lv = strat.liquidity(d, p)
    assert np.isnan(lv.buyside[:7]).all()  # still building the range
    assert (lv.buyside[i], lv.sellside[i]) == (101.0, 99.0)
    sig = strat.generate_signals(d, p)
    assert np.flatnonzero(sig.entry).tolist() == [i]
    assert sig.entry[i] == -1
    assert sig.target_distance is not None
    assert sig.target_distance[i] == pytest.approx(100.7 - 99.0)
    # the same sweep at 12:00 New York is outside the trade window: no trade
    late, j = _asia_day(sweep_hour_ny=12)
    assert np.isnan(strat.liquidity(late, p).buyside[j])
    assert not strat.generate_signals(late, p).entry.any()
    # winter time: the session is still 19:00-02:00 New York (one hour later in UTC)
    winter, w = _asia_day(sweep_hour_ny=3, winter=True)
    assert strat.generate_signals(winter, p).entry[w] == -1


def test_london_sweep_uses_the_london_range() -> None:
    start = datetime(2024, 6, 4, 6, tzinfo=UTC)  # 02:00 New York (EDT)
    london = [(101.5, 99.5, 100.2), (100.8, 99.0, 99.6), *[QUIET] * 3]  # 02:00-06:00 NY
    ny = [QUIET, (100.4, 98.6, 99.4), QUIET, QUIET]  # 08:00 NY sweeps the London low
    d = _hourly(start, london + ny)
    sig = LondonSweep().generate_signals(d, LondonSweep.Params(atr_period=3))
    assert np.flatnonzero(sig.entry).tolist() == [6]
    assert sig.entry[6] == 1
    assert sig.target_distance is not None
    assert sig.target_distance[6] == pytest.approx(101.5 - 99.4)  # the London high
    with pytest.raises(ValueError, match="different start and end"):
        LondonSweep.Params(trade_start=7, trade_end=7)


def _trending_days(start: datetime, days: int, first: float, last: float) -> PriceData:
    n = days * 24
    c = np.linspace(first, last, n)
    return _hourly(start, [(x + 0.2, x - 0.2, x) for x in c])


def test_daily_trend_uses_the_previous_completed_new_york_day() -> None:
    # hourly bars from 17:00 New York (21:00 UTC, EDT), one trading day = 24 bars
    up = _trending_days(datetime(2024, 6, 2, 21, tzinfo=UTC), 6, 90.0, 100.0)
    t = daily_trend(up, 3)
    # EMA(3) of daily closes exists from day 2; a bar sees only the day before it
    assert (t[: 3 * 24] == 0).all()
    assert (t[3 * 24 :] == 1).all()
    down = _trending_days(datetime(2024, 6, 2, 21, tzinfo=UTC), 6, 100.0, 90.0)
    assert (daily_trend(down, 3)[3 * 24 :] == -1).all()
    assert not daily_trend(up, 0).any()


def _with_history(first: float, last: float) -> tuple[PriceData, int]:
    day, i = _asia_day(sweep_hour_ny=3)
    hist = _trending_days(day.ts[0] - timedelta(days=4), 4, first, last)
    joined = PriceData(
        hist.ts + day.ts,
        np.concatenate([hist.open, day.open]),
        np.concatenate([hist.high, day.high]),
        np.concatenate([hist.low, day.low]),
        np.concatenate([hist.close, day.close]),
    )
    return joined, len(hist) + i


def test_trend_filter_keeps_only_trend_aligned_sweeps() -> None:
    p = AsiaSweepTrend.Params(atr_period=3, trend_days=3)
    # the sweep is a SHORT (buyside sweep of the Asia high)
    uptrend, i = _with_history(85.0, 99.9)
    assert AsiaSweepTrend().generate_signals(uptrend, p).entry[i] == 0  # against the trend
    assert AsiaSweep().generate_signals(uptrend, AsiaSweep.Params(atr_period=3)).entry[i] == -1
    downtrend, j = _with_history(115.0, 100.1)
    assert AsiaSweepTrend().generate_signals(downtrend, p).entry[j] == -1  # with the trend


def test_trend_variants_mirror_their_plain_versions() -> None:
    pairs = [
        (AsiaSweep, AsiaSweepTrend),
        (LondonSweep, LondonSweepTrend),
        (SessionSweep, SessionSweepTrend),
        (LiquiditySweep, LiquiditySweepTrend),
    ]
    for plain, trend in pairs:
        assert trend.grid == plain.grid
        assert trend.Params().trend_days == 50
        assert plain.Params().trend_days == 0
        assert trend.name == f"{plain.name}_trend"
        assert trend.name in STRATEGIES


# New York hours 20-23 (previous day) then 0-13, summer time: NY 20:00 = 00:00 UTC
OC_START = datetime(2024, 6, 4, 0, tzinfo=UTC)
OC_WARMUP = [(100.3, 99.7, 100.0), (100.4, 99.8, 100.1), (100.3, 99.7, 100.0), (100.4, 99.8, 100.1)]
OC_DAY = [
    (100.3, 99.8, 100.0),  # 00
    (100.4, 99.9, 100.2),  # 01  <- 01:00 candle opens 100.0
    (100.6, 100.1, 100.4),  # 02
    (100.8, 100.3, 100.6),  # 03
    (100.8, 100.4, 100.5),  # 04  <- closes 100.5: body 100.0-100.5
    (100.9, 100.4, 100.7),  # 05
    (101.1, 100.6, 100.9),  # 06
    (101.2, 100.8, 101.0),  # 07
    (101.4, 100.9, 101.2),  # 08  <- 05:00 candle closes 101.2 above the body: bullish
    (101.3, 100.6, 101.0),  # 09  <- 9:00 candle opens 101.2, trades down to 100.6
    (101.5, 100.9, 101.4),  # 10  <- first close back above the open: enter
    (101.9, 101.3, 101.8),  # 11
    (102.1, 101.7, 102.0),  # 12  <- last hour of the candle: time exit
    (102.2, 101.9, 102.1),  # 13
]


def _one_candle_day(rows: list[tuple[float, float, float]]) -> PriceData:
    return _hourly(OC_START, OC_WARMUP + rows)


def _mirror(rows: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    return [(200 - lo, 200 - h, 200 - c) for h, lo, c in rows]


def test_one_candle_bullish_day() -> None:
    d = _one_candle_day(OC_DAY)
    p = OneCandle.Params(atr_period=3)
    sig = OneCandle().generate_signals(d, p)
    k = len(OC_WARMUP) + 10  # the 10:00 bar
    assert np.flatnonzero(sig.entry).tolist() == [k]
    assert sig.entry[k] == 1
    atr = ind.atr(d.high, d.low, d.close, 3)
    assert sig.stop_distance[k] == pytest.approx(101.4 - 100.6 + 0.1 * atr[k])
    assert sig.target_distance is not None
    assert sig.target_distance[k] == pytest.approx(101.2 + 2 * 0.6 - 101.4)
    last = len(OC_WARMUP) + 12
    assert sig.exit_long[last]
    assert sig.exit_short[last]
    assert not sig.exit_long[k]


def test_one_candle_bearish_mirror_and_no_trade_cases() -> None:
    p = OneCandle.Params(atr_period=3)
    k = len(OC_WARMUP) + 10
    bear = OneCandle().generate_signals(_one_candle_day(_mirror(OC_DAY)), p)
    assert np.flatnonzero(bear.entry).tolist() == [k]
    assert bear.entry[k] == -1
    no_short = p.model_copy(update={"allow_short": False})
    assert not OneCandle().generate_signals(_one_candle_day(_mirror(OC_DAY)), no_short).entry.any()

    # 05:00 candle closes inside the 01:00 body: no bias, no trade
    inside = list(OC_DAY)
    inside[8] = (100.6, 100.2, 100.3)
    assert not OneCandle().generate_signals(_one_candle_day(inside), p).entry.any()
    # manipulation leg too small (needs 0.5 ATR here)
    shallow = p.model_copy(update={"min_manip_atr": 5.0})
    assert not OneCandle().generate_signals(_one_candle_day(OC_DAY), shallow).entry.any()
    # target too close for min_rr
    picky = p.model_copy(update={"min_rr": 10.0})
    assert not OneCandle().generate_signals(_one_candle_day(OC_DAY), picky).entry.any()
    # the reclaim only in the last hour leaves no time: no trade
    late = list(OC_DAY)
    late[10] = (101.1, 100.9, 101.0)
    late[11] = (101.1, 100.7, 100.9)
    late[12] = (101.6, 100.9, 101.5)
    assert not OneCandle().generate_signals(_one_candle_day(late), p).entry.any()
    # daily bars: the model needs 1h bars
    daily = data([1.0] * 30, [1.1] * 30, [0.9] * 30, [1.0] * 30)
    assert not OneCandle().generate_signals(daily, p).entry.any()


def test_one_candle_is_causal_on_hourly_data() -> None:
    rng = np.random.default_rng(4)
    n = 24 * 60
    c = 2000 * np.exp(np.cumsum(rng.normal(0, 0.002, n)))
    o = np.concatenate([[c[0]], c[:-1]])
    h, lo = np.maximum(o, c) * 1.001, np.minimum(o, c) * 0.999
    ts = [OC_START + timedelta(hours=k) for k in range(n)]
    p = OneCandle.Params(min_manip_atr=0.0, min_rr=0.0)
    full = OneCandle().generate_signals(PriceData(ts, o, h, lo, c), p)
    assert np.count_nonzero(full.entry) > 10
    for cut in (500, 777, 999, 1000, 1001):  # 999/1000 end inside a 9:00 candle
        part = OneCandle().generate_signals(
            PriceData(ts[:cut], o[:cut], h[:cut], lo[:cut], c[:cut]), p
        )
        assert (full.entry[:cut] == part.entry).all()
        assert (full.exit_long[:cut] == part.exit_long).all()
        assert (full.exit_short[:cut] == part.exit_short).all()
        np.testing.assert_array_equal(full.stop_distance[:cut], part.stop_distance)


def test_structural_params_are_not_shifted_by_the_sensitivity_check() -> None:
    assert AsiaSweep.structural_params == {"range_start", "range_end", "trade_start", "trade_end"}
    assert OneCandle.structural_params == {"candle_hour"}
    assert MaCrossoverAtr.structural_params == frozenset()
    rng = np.random.default_rng(2)
    n = 24 * 200
    c = 2000 * np.exp(np.cumsum(rng.normal(0, 0.002, n)))
    o = np.concatenate([[c[0]], c[:-1]])
    snap = BacktestSnapshot(
        ts=[OC_START + timedelta(hours=k) for k in range(n)],
        open=o.tolist(),
        high=(np.maximum(o, c) * 1.001).tolist(),
        low=(np.minimum(o, c) * 0.999).tolist(),
        close=c.tolist(),
        quote_to_account=[1.0] * n,
        source="syn",
        adjusted=False,
    )
    out = agent().run(inp(snap, "one_candle_4h"), snap)
    shifted = {pt.param for pt in out.sensitivity.points}
    assert "candle_hour" not in shifted
    assert "target_mult" in shifted


def test_combinations_skip_invalid_and_hash() -> None:
    combos = MaCrossoverAtr.combinations({"fast": [10, 60], "slow": [50], "atr_mult": [2.0]})
    assert [(p.fast, p.slow) for p in combos] == [(10, 50)]  # type: ignore[attr-defined]
    assert len(MaCrossoverAtr.code_hash()) == 16
    assert len(DonchianBreakout.combinations()) == 12


# ----------------------------------------------------------------- metrics


def test_metrics_and_drawdown() -> None:
    sim = run(D1, signals(6, {1: 1}, 2.0))
    m = compute_metrics(sim, D1.ts)
    assert m.total_return == pytest.approx(-0.01)
    assert m.max_drawdown == pytest.approx(150 / 10_050)
    assert m.trade_count == 1
    assert m.win_rate == 0
    assert m.profit_factor == 0.0
    assert m.avg_r_multiple == pytest.approx(-1)
    assert m.exposure_pct == pytest.approx(2 / 6)
    assert max_drawdown(np.array([])) == 0.0
    flat = run(D1, signals(6, {}, 2.0))
    fm = compute_metrics(flat, D1.ts)
    assert fm.sharpe == 0
    assert fm.profit_factor is None
    assert fm.expectancy == 0


def test_deflated_sharpe_properties() -> None:
    rng = np.random.default_rng(0)
    good = rng.normal(0.002, 0.01, 1000)
    one, sr0 = deflated_sharpe_ratio(good, [0.2])
    assert sr0 == 0.0
    assert one > 0.99
    many, sr0_many = deflated_sharpe_ratio(good, list(rng.normal(0, 0.1, 50)))
    assert sr0_many > 0
    assert many < one
    noise, _ = deflated_sharpe_ratio(rng.normal(0, 0.01, 1000), list(rng.normal(0, 0.05, 20)))
    assert noise < 0.95
    assert deflated_sharpe_ratio(good[:2], [0.1]) == (0.0, 0.0)
    # manual formula check, single trial
    sr = good.mean() / good.std(ddof=1)
    x = good - good.mean()
    skew = (x**3).mean() / (x**2).mean() ** 1.5
    kurt = (x**4).mean() / (x**2).mean() ** 2
    z = sr * math.sqrt(999) / math.sqrt(1 - skew * sr + (kurt - 1) / 4 * sr**2)
    from statistics import NormalDist

    assert one == pytest.approx(NormalDist().cdf(z))


# ----------------------------------------------------------------- agent


def sine_snapshot(n: int = 3000, noise: float = 0.4) -> BacktestSnapshot:
    rng = np.random.default_rng(3)
    t = np.arange(n)
    c = 100 + 15 * np.sin(2 * np.pi * t / 80) + rng.normal(0, noise, n)
    o = np.concatenate([[c[0]], c[:-1]])
    ts = [T0 + timedelta(days=int(i)) for i in t]
    return BacktestSnapshot(
        ts=ts,
        open=o.tolist(),
        high=(np.maximum(o, c) + 0.2).tolist(),
        low=(np.minimum(o, c) - 0.2).tolist(),
        close=c.tolist(),
        quote_to_account=[1.0] * n,
        source="syn",
        adjusted=True,
    )


def agent(min_is: int = 40, min_oos: int = 10) -> BacktestAgent:
    rej = CFG.backtest.rejection.model_copy(
        update={"min_trades_in_sample": min_is, "min_trades_out_of_sample": min_oos}
    )
    return BacktestAgent(
        CFG.backtest.model_copy(update={"rejection": rej}), CFG.risk, CFG.technical
    )


def inp(
    snap: BacktestSnapshot, strategy: str = "ma_crossover_atr", grid: dict | None = None
) -> BacktestInput:  # type: ignore[type-arg]
    return BacktestInput(
        symbol="SYN",
        as_of=snap.ts[-1] + timedelta(days=1),
        asset_class=AssetClass.STOCK,
        timeframe="1d",
        quote_currency="USD",
        account_currency="USD",
        strategy=strategy,
        strategy_version="1.0.0+test",
        grid=grid,
    )


GRID = {"fast": [5, 10], "slow": [20, 30], "atr_mult": [3.0, 4.0]}


def test_agent_validates_a_real_edge() -> None:
    snap = sine_snapshot()
    res = agent().process(inp(snap, grid=GRID), snap)
    out = res.output
    assert out.status == "VALIDATED"
    assert out.reasons == []
    assert out.n_trials == 8
    assert len(out.walk_forward) == 5
    assert out.holdout_start == snap.ts[int(3000 * 0.8)]
    assert out.metrics_out_of_sample.trade_count >= 10
    assert out.deflated_sharpe > 0.95
    assert out.heatmap is not None
    assert len(out.heatmap.sharpe) == len(out.heatmap.y_values)
    assert {"trend", "volatility"} == set(out.regimes)
    assert len(res.equity_curve) == 3000
    assert res.trades
    assert {t.segment for t in res.trades} == {"IN_SAMPLE", "OUT_OF_SAMPLE"}
    assert agent().run(inp(snap, grid=GRID), snap).model_dump_json() == out.model_dump_json()


def test_agent_rejects_noise_with_reasons() -> None:
    d = random_walk(1500, 5)
    snap = BacktestSnapshot(
        ts=d.ts,
        open=d.open.tolist(),
        high=d.high.tolist(),
        low=d.low.tolist(),
        close=d.close.tolist(),
        quote_to_account=[1.0] * 1500,
        source="syn",
        adjusted=False,
    )
    out = BacktestAgent(CFG.backtest, CFG.risk, CFG.technical).run(
        inp(snap, "donchian_breakout"), snap
    )
    assert out.status == "REJECTED"
    assert any(r.startswith("min_trades_in_sample") for r in out.reasons)
    assert len(out.checks) == 8


def test_agent_guards() -> None:
    small = sine_snapshot(n=200)
    with pytest.raises(InsufficientHistoryError):
        agent().run(inp(small), small)
    snap = sine_snapshot(n=400)
    late = inp(snap).model_copy(update={"as_of": snap.ts[10]})
    with pytest.raises(ValueError, match="after as_of"):
        agent().run(late, snap)
    with pytest.raises(ValueError, match="no valid combination"):
        agent().run(inp(snap, grid={"fast": [50], "slow": [20]}), snap)
    with pytest.raises(ValueError, match="equal length"):
        BacktestSnapshot(
            ts=snap.ts,
            open=[1.0],
            high=[1.0],
            low=[1.0],
            close=[1.0],
            quote_to_account=[1.0],
            source="x",
            adjusted=False,
        )
    short = agent().run(inp(snap, grid={"fast": [5], "slow": [20], "atr_mult": [3.0]}), snap)
    assert short.heatmap is None
    tiny_cfg = CFG.backtest.model_copy(
        update={"walk_forward": CFG.backtest.walk_forward.model_copy(update={"windows": 20})}
    )
    no_wf = BacktestAgent(tiny_cfg, CFG.risk, CFG.technical).run(inp(snap, grid=GRID), snap)
    assert no_wf.walk_forward == []
    assert any("walk-forward" in w for w in no_wf.warnings)
    for metric in ("cagr", "profit_factor"):
        cfg = CFG.backtest.model_copy(update={"optimization_metric": metric})
        assert (
            BacktestAgent(cfg, CFG.risk, CFG.technical).run(inp(snap, grid=GRID), snap).best_params
        )
