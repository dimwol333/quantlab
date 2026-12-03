"""Live liquidity-sweep setups: recent sweeps on every symbol, with entry, stop and target.

For each active symbol this runs a sweep strategy (``liquidity_sweep`` or
``session_sweep``) on the latest completed bars and reports the most recent
sweep within ``within`` bars. Parameters come from the symbol's latest backtest
of that strategy on the timeframe (its best parameters), or the strategy
defaults if it was never backtested; the backtest status is reported so a setup
is never mistaken for a validated one.

Levels are absolute prices on raw (unadjusted) bars, i.e. what a broker shows:

* entry: the open after the sweep bar (pending until that bar exists)
* stop: beyond the sweep wick plus the ATR buffer
* target: the liquidity on the other side (or the range midpoint)
* status: PENDING (no fill yet), ACTIVE, TARGET_HIT or STOPPED (if one bar
  touches both, STOPPED, as in the backtest engine)
* rr_below_min: the R:R at the actual entry is below the strategy's minimum
  (it is checked at the sweep close; a gap at the next open can shrink it)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.strategy.strategies import PriceData, SweepParamsBase, SweepStrategy, get_strategy
from app.core.config import YamlConfig
from app.core.enums import AssetClass, FxDailyAlignment, Timeframe
from app.core.market_calendar import bar_end_time
from app.core.timeutil import ensure_utc
from app.models import OHLCV, Backtest, Strategy, StrategyVersion, Symbol
from app.providers.base import OHLCVProvider
from app.providers.registry import ProviderRegistry
from app.services.symbols import active_symbols

SWEEP_STRATEGIES = (
    "asia_sweep",
    "asia_sweep_trend",
    "london_sweep",
    "london_sweep_trend",
    "session_sweep",
    "session_sweep_trend",
    "liquidity_sweep",
    "liquidity_sweep_trend",
)
HISTORY_BARS = 400  # enough for the longest range, ATR warm-up and the lookback


class SetupError(ValueError):
    """Bad request for sweep setups (unknown strategy, etc.)."""


@dataclass(frozen=True, slots=True)
class _Latest:
    params: dict[str, Any]
    status: str
    backtest_id: str | None


class SweepSetupService:
    def __init__(
        self, session: AsyncSession, registry: ProviderRegistry, config: YamlConfig
    ) -> None:
        self.session = session
        self.registry = registry
        self.config = config

    def _alignment(self, source: str) -> FxDailyAlignment:
        try:
            provider = self.registry.get(source)
        except KeyError:
            return FxDailyAlignment.NY17
        return (
            provider.fx_daily_alignment
            if isinstance(provider, OHLCVProvider)
            else FxDailyAlignment.NY17
        )

    async def _bars(self, sym: Symbol, tf: Timeframe, as_of: datetime) -> list[OHLCV]:
        stmt = (
            select(OHLCV)
            .where(OHLCV.symbol_id == sym.id, OHLCV.timeframe == tf, OHLCV.ts <= as_of)
            .order_by(OHLCV.ts.desc())
            .limit(HISTORY_BARS)
        )
        rows = list(await self.session.scalars(stmt))[::-1]
        if not rows:
            return rows
        align = self._alignment(rows[-1].source)
        return [r for r in rows if bar_end_time(sym.asset_class, tf, r.ts, align) <= as_of]

    async def _latest_backtest(self, sym: Symbol, strategy: str, tf: Timeframe) -> _Latest:
        row = (
            await self.session.execute(
                select(Backtest)
                .join(StrategyVersion, StrategyVersion.id == Backtest.strategy_version_id)
                .join(Strategy, Strategy.id == StrategyVersion.strategy_id)
                .where(
                    Backtest.symbol_id == sym.id,
                    Backtest.timeframe == tf,
                    Strategy.name == strategy,
                )
                .order_by(Backtest.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            return _Latest({}, "NOT_TESTED", None)
        return _Latest(dict(row.params), row.status, str(row.id))

    async def setups(
        self,
        *,
        strategy: str,
        timeframe: Timeframe,
        as_of: datetime,
        asset_class: AssetClass | None = None,
        within: int = 10,
    ) -> list[dict[str, Any]]:
        if strategy not in SWEEP_STRATEGIES:
            raise SetupError(f"strategy must be one of {list(SWEEP_STRATEGIES)}")
        as_of = ensure_utc(as_of)
        strat = get_strategy(strategy)
        assert isinstance(strat, SweepStrategy)
        out: list[dict[str, Any]] = []
        for sym in await active_symbols(self.session):
            if asset_class is not None and sym.asset_class is not asset_class:
                continue
            rows = await self._bars(sym, timeframe, as_of)
            if len(rows) < 30:
                continue
            latest = await self._latest_backtest(sym, strategy, timeframe)
            params = type(strat).Params(**latest.params)
            found = self._latest_sweep(strat, params, rows, within)
            if found is not None:
                out.append(
                    {
                        "symbol": sym.ticker,
                        "asset_class": sym.asset_class,
                        "strategy": strategy,
                        "timeframe": timeframe,
                        "params": params.model_dump(),
                        "backtest_status": latest.status,
                        "backtest_id": latest.backtest_id,
                        **found,
                    }
                )
        out.sort(key=lambda s: (s["status"] not in ("PENDING", "ACTIVE"), s["bars_ago"]))
        return out

    @staticmethod
    def _latest_sweep(
        strat: SweepStrategy, params: Any, rows: list[OHLCV], within: int
    ) -> dict[str, Any] | None:
        assert isinstance(params, SweepParamsBase)

        def col(f: str) -> list[float]:
            return [float(getattr(r, f)) for r in rows]

        data = PriceData.of(
            [r.ts for r in rows], col("open"), col("high"), col("low"), col("close")
        )
        sig = strat.generate_signals(data, params)
        lv = strat.liquidity(data, params)
        n = len(rows)
        recent = [i for i in np.flatnonzero(sig.entry) if i >= n - within]
        if not recent:
            return None
        i = int(recent[-1])
        d = int(sig.entry[i])
        assert sig.target_distance is not None
        close = float(data.close[i])
        stop = close + d * -1 * float(sig.stop_distance[i])
        target = close + d * float(sig.target_distance[i])
        swept = float(lv.sellside[i] if d > 0 else lv.buyside[i])
        status, entry, filled_at = "PENDING", close, None
        if i + 1 < n:
            entry, filled_at = float(data.open[i + 1]), rows[i + 1].ts
            status = "ACTIVE"
            for k in range(i + 1, n):
                hit_stop = data.low[k] <= stop if d > 0 else data.high[k] >= stop
                hit_target = data.high[k] >= target if d > 0 else data.low[k] <= target
                if hit_stop:
                    status = "STOPPED"
                    break
                if hit_target:
                    status = "TARGET_HIT"
                    break
        risk = abs(entry - stop)
        rr = abs(target - entry) / risk if risk > 0 else None
        return {
            "direction": "LONG" if d > 0 else "SHORT",
            "sweep_ts": rows[i].ts,
            "swept_side": "SELLSIDE" if d > 0 else "BUYSIDE",
            "swept_level": swept,
            "range_high": float(lv.buyside[i]),
            "range_low": float(lv.sellside[i]),
            "sweep_extreme": float(data.low[i] if d > 0 else data.high[i]),
            "entry": entry,
            "entry_basis": "next open" if filled_at else "pending: next open (shown: sweep close)",
            "filled_at": filled_at,
            "stop": stop,
            "target": target,
            "risk_reward": rr,
            # the minimum is checked at the sweep close; a gap at the open can shrink it
            "rr_below_min": rr is None or rr < params.min_rr,
            "status": status,
            "bars_ago": n - 1 - i,
            "last_close": float(data.close[-1]),
        }
