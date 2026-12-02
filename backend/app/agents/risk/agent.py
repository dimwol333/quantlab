"""Agent 7 — Risk Management.

Sizing (fixed-fractional):

* risk budget = equity x risk_per_trade
* stop distance = |entry - stop|; the stop is explicit (e.g. a structure
  level) or ATR x multiple
* units = floor(budget / (stop distance x quote->account rate)), rounded down
  to the unit step (whole shares for stocks, micro lots for FX)

Limits (each reported as a LimitCheck; approved = all pass):

* position_size: units >= minimum
* max_risk_per_trade: actual risk / equity
* max_total_open_risk: (risk still open on positions + new risk) / equity. An
  open position's risk = units x distance from current price to stop on the
  loss side (0 once the stop is in profit)
* max_drawdown: (peak - equity) / peak. When breached, every new
  recommendation must be HOLD (``drawdown_breached``)
* max_sector_exposure (stocks): sector notional incl. the new position / equity
* max_currency_exposure (FX): largest net notional in one non-account currency
  / equity
* correlation: 60-day daily-return correlation with each open position, times
  both directions (so a long and a short in correlated assets offset). Positions
  with effective correlation >= threshold are "correlated"; their open risk plus
  the new risk, over equity, must stay within max_correlated_risk

Take profit: 1R and 2R (configurable) plus the structure level when it lies
beyond the entry. risk_reward_ratio uses the structure target when present
(``rr_basis = structure``), else the largest R target.

No confidence score: Agent 7 approves or rejects with explicit checks.
"""

from __future__ import annotations

import math
from collections import defaultdict
from decimal import ROUND_HALF_EVEN, Decimal

import numpy as np

from app.agents.base import Agent
from app.agents.risk.models import (
    SCHEMA_VERSION,
    DailyClose,
    LimitCheck,
    OpenPosition,
    RiskInput,
    RiskOutput,
    RiskSnapshot,
    TakeProfit,
)
from app.agents.risk.sizing import ConversionError, conversion_rate, pip_size, units_for_risk
from app.core.config import RiskConfig
from app.core.enums import AssetClass

CENT = Decimal("0.01")


def _money(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_EVEN)


def correlation(
    a: list[DailyClose], b: list[DailyClose], lookback: int
) -> tuple[float | None, int]:
    """Pearson correlation of daily returns over the last ``lookback`` common days."""
    pa = {c.day: c.close for c in a}
    pb = {c.day: c.close for c in b}
    days = sorted(set(pa) & set(pb))[-(lookback + 1) :]
    if len(days) < 3:
        return None, 0
    xa = np.array([pa[d] for d in days])
    xb = np.array([pb[d] for d in days])
    ra, rb = np.diff(xa) / xa[:-1], np.diff(xb) / xb[:-1]
    if ra.std() == 0 or rb.std() == 0:
        return None, len(ra)
    return float(np.corrcoef(ra, rb)[0, 1]), len(ra)


class RiskAgent(Agent[RiskInput, RiskSnapshot, RiskOutput]):
    name = "risk"
    version = "1.0.0"
    schema_version = SCHEMA_VERSION

    def __init__(self, config: RiskConfig) -> None:
        self.cfg = config

    def _rate(self, ccy: str, snap: RiskSnapshot) -> Decimal:
        return conversion_rate(ccy, snap.account_currency, snap.fx_rates)

    def _open_risk(self, p: OpenPosition, snap: RiskSnapshot) -> Decimal:
        adverse = (p.current_price - p.stop_price) * p.direction.sign
        return max(Decimal(0), adverse) * p.units * self._rate(p.quote_currency, snap)

    def run(self, inp: RiskInput, snap: RiskSnapshot) -> RiskOutput:
        cfg = self.cfg
        warnings: list[str] = []
        reasoning: list[str] = []
        equity = snap.account_equity
        sign = inp.direction.sign

        if inp.stop_price is not None:
            stop, method = inp.stop_price, "explicit"
        else:
            assert inp.atr is not None
            mult = Decimal(repr(inp.atr_multiple or cfg.default_atr_multiple))
            stop, method = inp.entry_price - sign * inp.atr * mult, "atr"
        distance = abs(inp.entry_price - stop)
        if stop <= 0:
            raise ValueError("stop would be at or below zero")

        try:
            q2a = self._rate(snap.quote_currency, snap)
        except ConversionError as exc:
            raise ValueError(str(exc)) from exc
        budget = equity * Decimal(repr(cfg.risk_per_trade))
        metal = (
            cfg.metals.get(snap.base_currency or "") if inp.asset_class is AssetClass.FX else None
        )
        rule = metal.units if metal else cfg.units[inp.asset_class]
        units = units_for_risk(budget, distance, q2a, rule)
        actual_risk = distance * units * q2a
        notional = inp.entry_price * units * q2a
        risk_frac = float(actual_risk / equity)
        reasoning.append(
            f"Risk budget {cfg.risk_per_trade:.2%} of {_money(equity)} {snap.account_currency} = "
            f"{_money(budget)}; stop {stop} ({method}), distance {distance}; "
            f"{snap.quote_currency}->{snap.account_currency} rate {q2a:.6f} -> {units} units"
        )

        lots: float | None = None
        pip_value: Decimal | None = None
        if inp.asset_class is AssetClass.FX:
            contract = metal.contract_size if metal else 100_000
            pip = Decimal(repr(metal.pip)) if metal else pip_size(snap.quote_currency)
            lots = units / contract
            pip_value = _money(pip * contract * q2a)
            reasoning.append(
                f"{lots:.2f} standard lots of {contract} units; pip {pip} = "
                f"{pip_value} {snap.account_currency} per lot"
            )

        targets = [
            TakeProfit(
                label=f"{r:g}R",
                price=inp.entry_price + sign * distance * Decimal(repr(r)),
                r_multiple=r,
            )
            for r in cfg.take_profit_r
        ]
        rr_basis = "r_multiple"
        rr = max(cfg.take_profit_r) if cfg.take_profit_r else 0.0
        if inp.structure_target is not None:
            gain = (inp.structure_target - inp.entry_price) * sign
            if gain > 0 and distance > 0:
                r_struct = float(gain / distance)
                targets.append(
                    TakeProfit(
                        label="structure", price=inp.structure_target, r_multiple=round(r_struct, 4)
                    )
                )
                rr, rr_basis = r_struct, "structure"
            else:
                warnings.append("structure target is not beyond the entry; ignored")

        checks: list[LimitCheck] = []

        def check(name: str, value: float, limit: float, ok: bool, detail: str) -> None:
            checks.append(
                LimitCheck(name=name, passed=ok, value=round(value, 6), limit=limit, detail=detail)
            )

        check(
            "position_size",
            float(units),
            float(rule.min),
            units >= rule.min,
            f"{units} units (minimum {rule.min}, step {rule.step})",
        )
        check(
            "max_risk_per_trade",
            risk_frac,
            cfg.max_risk_per_trade,
            risk_frac <= cfg.max_risk_per_trade,
            f"risk {_money(actual_risk)}",
        )

        try:
            open_risks = {p.symbol: self._open_risk(p, snap) for p in snap.open_positions}
        except ConversionError as exc:
            raise ValueError(f"open position conversion: {exc}") from exc
        total = float((sum(open_risks.values(), Decimal(0)) + actual_risk) / equity)
        check(
            "max_total_open_risk",
            total,
            cfg.max_total_open_risk,
            total <= cfg.max_total_open_risk,
            f"{len(snap.open_positions)} open position(s) + new",
        )

        dd = (
            float((snap.peak_equity - equity) / snap.peak_equity)
            if snap.peak_equity > equity
            else 0.0
        )
        breached = dd > cfg.max_drawdown
        check(
            "max_drawdown",
            dd,
            cfg.max_drawdown,
            not breached,
            "portfolio drawdown from peak; breach forces HOLD",
        )

        if inp.asset_class is AssetClass.STOCK:
            sector = snap.sector or "UNKNOWN"
            sector_notional = notional + sum(
                (
                    p.current_price * p.units * self._rate(p.quote_currency, snap)
                    for p in snap.open_positions
                    if p.asset_class is AssetClass.STOCK and (p.sector or "UNKNOWN") == sector
                ),
                Decimal(0),
            )
            v = float(sector_notional / equity)
            check(
                "max_sector_exposure",
                v,
                cfg.max_sector_exposure,
                v <= cfg.max_sector_exposure,
                f"sector {sector}",
            )
        else:
            net: dict[str, Decimal] = defaultdict(Decimal)
            fx_positions = [p for p in snap.open_positions if p.asset_class is AssetClass.FX]
            legs = [
                (
                    p.base_currency or "",
                    p.quote_currency,
                    p.units * p.direction.sign,
                    p.current_price,
                )
                for p in fx_positions
            ]
            legs.append(
                (snap.base_currency or "", snap.quote_currency, units * sign, inp.entry_price)
            )
            for base, quote, signed_units, px in legs:
                net[base] += signed_units * self._rate(base, snap)
                net[quote] -= signed_units * px * self._rate(quote, snap)
            exposures = {c: abs(v) / equity for c, v in net.items() if c != snap.account_currency}
            worst = max(exposures.items(), key=lambda kv: kv[1], default=("-", Decimal(0)))
            v = float(worst[1])
            check(
                "max_currency_exposure",
                v,
                cfg.max_currency_exposure,
                v <= cfg.max_currency_exposure,
                f"largest net exposure: {worst[0]}",
            )

        cc = cfg.correlation
        correlated_risk = actual_risk
        names: list[str] = []
        mine = snap.daily_closes.get(inp.symbol, [])
        for p in snap.open_positions:
            corr, n = correlation(mine, snap.daily_closes.get(p.symbol, []), cc.lookback_days)
            if corr is None or n < cc.min_observations:
                warnings.append(f"correlation with {p.symbol}: insufficient data ({n} returns)")
                continue
            effective = corr * sign * p.direction.sign
            reasoning.append(
                f"{cc.lookback_days}d correlation with {p.symbol} ({p.direction.value}) "
                f"= {corr:+.2f}, direction-adjusted {effective:+.2f}"
            )
            if effective >= cc.threshold:
                correlated_risk += open_risks[p.symbol]
                names.append(p.symbol)
        v = float(correlated_risk / equity)
        check(
            "correlated_risk",
            v,
            cc.max_correlated_risk,
            v <= cc.max_correlated_risk,
            f"correlated with: {', '.join(names) or 'none'}",
        )

        approved = all(c.passed for c in checks)
        failed = [c.name for c in checks if not c.passed]
        reasoning.append(
            "APPROVED: all limit checks pass"
            if approved
            else f"NOT APPROVED: failed {', '.join(failed)}"
        )
        if breached:
            reasoning.append(
                f"Drawdown {dd:.2%} exceeds {cfg.max_drawdown:.2%}: new trades must be HOLD"
            )

        return RiskOutput(
            schema_version=SCHEMA_VERSION,
            symbol=inp.symbol,
            as_of=inp.as_of,
            data_sources=["ohlcv", "portfolio"],
            warnings=warnings,
            asset_class=inp.asset_class,
            direction=inp.direction,
            account_currency=snap.account_currency,
            entry_price=inp.entry_price,
            stop_loss=stop,
            stop_loss_distance=distance,
            stop_method=method,
            recommended_position_size=units,
            units=units,
            lots=lots,
            pip_value_per_lot=pip_value,
            max_risk_amount=_money(budget),
            actual_risk_amount=_money(actual_risk),
            actual_risk_fraction=round(risk_frac, 6),
            notional_account=_money(notional),
            take_profit_targets=targets,
            risk_reward_ratio=round(rr, 4) if math.isfinite(rr) else 0.0,
            rr_basis=rr_basis,
            limit_checks=checks,
            drawdown_breached=breached,
            approved=approved,
            reasoning=reasoning,
        )
