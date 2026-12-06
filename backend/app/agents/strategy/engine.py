"""Bar-by-bar backtest engine.

Realism rules:

* Signals are decided on bar ``t``'s close and filled at bar ``t+1``'s open.
* Fills pay half the spread plus slippage against the trader, on both sides,
  and on stop exits.
* Stops are checked intrabar from the entry bar on. A long is stopped when the
  low <= stop, at ``min(open, stop)`` (gaps fill at the open); shorts mirror.
* Optional take-profit targets (``Signals.target_distance``) are checked
  intrabar after the stop: a long exits at ``max(open, target)`` when the high
  reaches it (exit reason TARGET). If one bar touches both, the stop is assumed
  to have filled first (the conservative reading of an OHLC bar).
* Commission per side = max(min_commission, per_unit x units), in quote
  currency.
* FX swap: each New York 17:00 rollover a position is held through costs
  units x close x annual_rate / 365 (rate < 0 is a cost). Weekends accrue as
  calendar days.
* Sizing uses Agent 7's fixed-fractional rule (``units_for_risk``) on equity at
  the signal bar's close.
* P&L converts quote to account currency with the per-bar rate series.

With ``reverse_on_opposite`` (default) an opposite entry signal closes and
reverses an open position; bracket strategies turn it off so only the stop or
target (or an explicit exit signal) ends a trade.

Only bars in [start, end] trade. Indicators may use earlier bars (warm-up)
because signals are causal. A position still open at ``end`` is closed at that
bar's close (exit reason END).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

import numpy as np

from app.agents.risk.sizing import units_for_risk
from app.agents.strategy.strategies import PriceData, Signals
from app.agents.technical.indicators import FloatArray
from app.core.config import CostConfig, MetalSpec, UnitRule
from app.core.enums import AssetClass
from app.core.timeutil import NEW_YORK


@dataclass(frozen=True, slots=True)
class CostModel:
    half_spread_bps: float
    slippage_bps: float
    half_spread_abs: float
    slippage_abs: float
    commission_per_unit: float
    min_commission: float
    swap_long_annual: float
    swap_short_annual: float

    @classmethod
    def from_config(
        cls,
        cfg: CostConfig,
        asset_class: AssetClass,
        quote_currency: str,
        metal: MetalSpec | None = None,
    ) -> CostModel:
        """``metal`` replaces the FX pip size, spread and slippage (XAU_USD etc.)."""
        pip = 0.01 if quote_currency == "JPY" else 0.0001
        spread, slip = cfg.spread_pips, cfg.slippage_pips
        if metal is not None:
            pip, spread, slip = metal.pip, metal.spread_pips, metal.slippage_pips
        fx = asset_class is AssetClass.FX
        return cls(
            half_spread_bps=0.0 if fx else cfg.spread_bps / 2,
            slippage_bps=0.0 if fx else cfg.slippage_bps,
            half_spread_abs=spread * pip / 2 if fx else 0.0,
            slippage_abs=slip * pip if fx else 0.0,
            commission_per_unit=cfg.commission_per_unit,
            min_commission=cfg.min_commission,
            swap_long_annual=cfg.swap_long_annual if fx else 0.0,
            swap_short_annual=cfg.swap_short_annual if fx else 0.0,
        )

    def impact(self, price: float) -> float:
        """Price disadvantage per side (half spread + slippage)."""
        return (
            price * (self.half_spread_bps + self.slippage_bps) / 1e4
            + self.half_spread_abs
            + self.slippage_abs
        )

    def commission(self, units: int) -> float:
        return max(self.min_commission, self.commission_per_unit * units) if units else 0.0


@dataclass(frozen=True, slots=True)
class Trade:
    entry_index: int
    exit_index: int
    direction: int
    units: int
    entry_price: float
    exit_price: float
    stop_price: float
    gross_pnl: float
    costs: float
    net_pnl: float
    risk_amount: float
    equity_at_entry: float
    exit_reason: str
    target_price: float = math.nan  # NaN: no fixed take-profit

    @property
    def r_multiple(self) -> float:
        return self.net_pnl / self.risk_amount if self.risk_amount > 0 else 0.0


@dataclass(frozen=True, slots=True)
class SimResult:
    trades: list[Trade]
    equity: FloatArray  # marked to close, one value per bar in [start, end]
    in_position: np.ndarray
    start: int
    end: int


def rollover_counts(ts: list[datetime], asset_class: AssetClass) -> list[int]:
    """Number of New York 17:00 rollovers in (ts[i-1], ts[i]] (FX only)."""
    if asset_class is not AssetClass.FX:
        return [0] * len(ts)
    days = [(t.astimezone(NEW_YORK) - timedelta(hours=17)).date() for t in ts]
    return [0] + [max(0, (days[i] - days[i - 1]).days) for i in range(1, len(ts))]


def simulate(
    data: PriceData,
    sig: Signals,
    *,
    cost: CostModel,
    unit_rule: UnitRule,
    risk_fraction: float,
    initial_equity: float,
    quote_to_account: FloatArray,
    rollovers: list[int],
    start: int,
    end: int,
    reverse_on_opposite: bool = True,
) -> SimResult:
    o, h, lo, c = (a.tolist() for a in (data.open, data.high, data.low, data.close))
    q2a = quote_to_account.tolist()
    entry_sig = sig.entry.tolist()
    xl, xs, sd = sig.exit_long.tolist(), sig.exit_short.tolist(), sig.stop_distance.tolist()
    td = sig.target_distance.tolist() if sig.target_distance is not None else [math.nan] * len(c)

    cash = initial_equity
    pos = 0  # +1 long, -1 short
    units = 0
    entry_px = stop = risk_amt = eq_entry = 0.0
    target = math.nan
    entry_i = 0
    costs_open = 0.0
    trades: list[Trade] = []
    equity = np.empty(end - start + 1)
    inpos = np.zeros(end - start + 1, dtype=bool)
    pending_exit = False
    pending_entry = 0
    pending_stop = 0.0
    pending_target = math.nan
    last_equity = cash

    def close(i: int, price: float, reason: str) -> None:
        nonlocal cash, pos, units, costs_open
        fill = price - pos * cost.impact(price)
        gross = (fill - entry_px) * units * pos * q2a[i]
        commission = cost.commission(units) * q2a[i]
        total_costs = costs_open + commission
        cash += gross - commission
        trades.append(
            Trade(
                entry_i,
                i,
                pos,
                units,
                entry_px,
                fill,
                stop,
                gross,
                total_costs,
                gross - total_costs,
                risk_amt,
                eq_entry,
                reason,
                target,
            )
        )
        pos, units, costs_open = 0, 0, 0.0

    for t in range(start, end + 1):
        # 1) execute orders decided at the previous close
        if t > start:
            if pending_exit and pos:
                close(t, o[t], "SIGNAL")
            if pending_entry and not pos:
                raw = o[t] + pending_entry * cost.impact(o[t])
                budget = Decimal(repr(last_equity * risk_fraction))
                n = units_for_risk(
                    budget, Decimal(repr(pending_stop)), Decimal(repr(q2a[t])), unit_rule
                )
                if n > 0:
                    pos, units, entry_px, entry_i = pending_entry, n, raw, t
                    stop = raw - pos * pending_stop
                    target = raw + pos * pending_target  # NaN when there is no target
                    risk_amt = pending_stop * n * q2a[t]
                    eq_entry = last_equity
                    commission = cost.commission(n) * q2a[t]
                    cash -= commission
                    costs_open = commission
        pending_exit, pending_entry = False, 0

        # 2) intrabar stop, then target (if both are touched in one bar, assume the stop)
        if pos == 1 and lo[t] <= stop:
            close(t, min(o[t], stop), "STOP")
        elif pos == -1 and h[t] >= stop:
            close(t, max(o[t], stop), "STOP")
        elif pos == 1 and h[t] >= target:
            close(t, max(o[t], target), "TARGET")
        elif pos == -1 and lo[t] <= target:
            close(t, min(o[t], target), "TARGET")

        # 3) swap for positions held through a rollover
        if pos and rollovers[t] and t > entry_i:
            rate = cost.swap_long_annual if pos == 1 else cost.swap_short_annual
            swap = units * c[t] * q2a[t] * rate / 365.0 * rollovers[t]
            cash += swap
            costs_open -= swap

        # 4) mark to close
        unreal = (c[t] - entry_px) * units * pos * q2a[t] if pos else 0.0
        last_equity = cash + unreal
        equity[t - start] = last_equity
        inpos[t - start] = pos != 0

        # 5) decide on this close (only if a next bar exists inside the window)
        if t < end:
            want = entry_sig[t]
            stop_ok = sd[t] == sd[t] and sd[t] > 0  # not NaN, positive
            flip = reverse_on_opposite and want == -pos
            if (pos == 1 and (xl[t] or flip)) or (pos == -1 and (xs[t] or flip)):
                pending_exit = True
            if want and stop_ok and (pos == 0 or (pending_exit and want == -pos)):
                pending_entry, pending_stop = want, sd[t]
                pending_target = td[t] if td[t] == td[t] and td[t] > 0 else math.nan

    if pos:
        close(end, c[end], "END")
        equity[-1] = cash
        inpos[-1] = False
    return SimResult(trades, equity, inpos, start, end)
