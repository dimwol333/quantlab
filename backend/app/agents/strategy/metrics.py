"""Performance metrics and the Deflated Sharpe Ratio.

Returns are per bar, from the close-marked equity curve. Annualisation uses
the observed bars per year of the segment (bars / years spanned), which
handles 1h, 4h, 1d, stock sessions and the FX week alike.
"""

from __future__ import annotations

import math
from datetime import datetime
from statistics import NormalDist

import numpy as np
from pydantic import BaseModel, ConfigDict

from app.agents.strategy.engine import SimResult
from app.agents.technical.indicators import FloatArray

EULER_GAMMA = 0.5772156649015329


class Metrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    start: datetime
    end: datetime
    total_return: float
    cagr: float
    sharpe: float
    sortino: float
    max_drawdown: float
    profit_factor: float | None  # None when there are no losing trades
    expectancy: float  # mean net P&L per trade, account currency
    win_rate: float
    avg_r_multiple: float
    trade_count: int
    exposure_pct: float
    bars: int
    periods_per_year: float


def _finite(x: float) -> float:
    return x if math.isfinite(x) else 0.0


def bar_returns(equity: FloatArray) -> FloatArray:
    if len(equity) < 2:
        return np.zeros(0)
    prev = equity[:-1]
    out: FloatArray = np.where(prev > 0, np.diff(equity) / np.where(prev > 0, prev, 1.0), 0.0)
    return out


def max_drawdown(equity: FloatArray) -> float:
    if len(equity) == 0:
        return 0.0
    peak = np.maximum.accumulate(equity)
    return float(np.max(np.where(peak > 0, 1 - equity / peak, 0.0)))


def compute_metrics(sim: SimResult, ts: list[datetime]) -> Metrics:
    eq = sim.equity
    start, end = ts[sim.start], ts[sim.end]
    years = max((end - start).total_seconds() / (365.25 * 86400), 1e-9)
    r = bar_returns(eq)
    ppy = len(r) / years if len(r) else 0.0
    total = float(eq[-1] / eq[0] - 1) if eq[0] > 0 else 0.0
    cagr = (1 + total) ** (1 / years) - 1 if total > -1 and years > 1e-6 else -1.0
    sd = float(np.std(r, ddof=1)) if len(r) > 1 else 0.0
    sharpe = float(np.mean(r)) / sd * math.sqrt(ppy) if sd > 0 else 0.0
    downside = float(np.sqrt(np.mean(np.minimum(r, 0.0) ** 2))) if len(r) else 0.0
    sortino = float(np.mean(r)) / downside * math.sqrt(ppy) if downside > 0 else 0.0
    pnl = [t.net_pnl for t in sim.trades]
    wins = sum(p for p in pnl if p > 0)
    losses = -sum(p for p in pnl if p < 0)
    n = len(pnl)
    return Metrics(
        start=start,
        end=end,
        total_return=_finite(total),
        cagr=_finite(cagr),
        sharpe=_finite(sharpe),
        sortino=_finite(sortino),
        max_drawdown=max_drawdown(eq),
        profit_factor=(wins / losses) if losses > 0 else None,
        expectancy=sum(pnl) / n if n else 0.0,
        win_rate=sum(1 for p in pnl if p > 0) / n if n else 0.0,
        avg_r_multiple=sum(t.r_multiple for t in sim.trades) / n if n else 0.0,
        trade_count=n,
        exposure_pct=float(np.mean(sim.in_position)) if len(eq) else 0.0,
        bars=len(eq),
        periods_per_year=ppy,
    )


def per_period_sharpe(returns: FloatArray) -> float:
    if len(returns) < 2:
        return 0.0
    sd = float(np.std(returns, ddof=1))
    return float(np.mean(returns)) / sd if sd > 0 else 0.0


def deflated_sharpe_ratio(returns: FloatArray, trial_sharpes: list[float]) -> tuple[float, float]:
    """Bailey & Lopez de Prado (2014). Returns (DSR, SR0 benchmark).

    SR0 = sqrt(V[SR_trials]) x ((1 - g) Z(1 - 1/N) + g Z(1 - 1/(N e)))
    DSR = Phi((SR - SR0) sqrt(T - 1) / sqrt(1 - skew SR + (kurt - 1)/4 SR^2))
    with per-period (non-annualised) Sharpe ratios, N trials, T returns, raw kurtosis.
    """
    t = len(returns)
    if t < 3:
        return 0.0, 0.0
    sr = per_period_sharpe(returns)
    nd = NormalDist()
    n = len(trial_sharpes)
    if n > 1:
        var = float(np.var(trial_sharpes, ddof=1))
        sr0 = math.sqrt(max(var, 0.0)) * (
            (1 - EULER_GAMMA) * nd.inv_cdf(1 - 1 / n)
            + EULER_GAMMA * nd.inv_cdf(1 - 1 / (n * math.e))
        )
    else:
        sr0 = 0.0
    x = returns - returns.mean()
    m2 = float(np.mean(x**2))
    skew = float(np.mean(x**3)) / m2**1.5 if m2 > 0 else 0.0
    kurt = float(np.mean(x**4)) / m2**2 if m2 > 0 else 3.0
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr**2
    if denom <= 0:
        return 0.0, sr0
    z = (sr - sr0) * math.sqrt(t - 1) / math.sqrt(denom)
    return nd.cdf(z), sr0
