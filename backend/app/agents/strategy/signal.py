"""Current signal of a VALIDATED strategy (part of Agent 5).

The validated parameters run through the backtest engine on the latest bars
(zero costs, stops active). Then:

* FRESH: an entry was signalled on the last bar's close, to fill at the next open
* ACTIVE: a position opened by the strategy is still open (not exited or
  stopped); ``age_bars`` counts bars since its signal bar
* NONE: the strategy is flat

Only data up to ``as_of`` is used.
"""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from pydantic import Field

from app.agents.base import Agent, AgentInput, AgentModel, AgentOutput
from app.agents.strategy.engine import CostModel, simulate
from app.agents.strategy.news_filter import near_news, without_news_entries
from app.agents.strategy.strategies import CompanionData, PriceData, get_strategy
from app.core.config import UnitRule
from app.core.enums import AssetClass, Timeframe

SCHEMA_VERSION = "1.0"
_ZERO = CostModel(0, 0, 0, 0, 0, 0, 0, 0)


class SignalInput(AgentInput):
    schema_version: str = SCHEMA_VERSION
    asset_class: AssetClass
    timeframe: Timeframe
    strategy: str
    params: dict[str, Any]
    backtest_id: uuid.UUID
    backtest_status: str
    deflated_sharpe: float
    avoid_news: bool = False
    news_before_minutes: int = 60
    news_after_minutes: int = 60


class SignalSnapshot(AgentModel):
    ts: list[datetime]
    open: list[float]
    high: list[float]
    low: list[float]
    close: list[float]
    companion_symbol: str | None = None
    companion_high: list[float | None] | None = None
    companion_low: list[float | None] | None = None
    companion_close: list[float | None] | None = None
    news_ts: list[datetime] = Field(default=[])
    news_end: datetime | None = None


class SignalOutput(AgentOutput):
    asset_class: AssetClass
    timeframe: Timeframe
    strategy: str
    params: dict[str, Any]
    backtest_id: uuid.UUID
    backtest_status: str
    deflated_sharpe: float
    direction: str = Field(description="LONG | SHORT | NONE")
    state: str = Field(description="FRESH | ACTIVE | NONE")
    age_bars: int | None
    signal_bar_ts: datetime | None
    stop_distance: float | None
    target_distance: float | None = Field(
        default=None, description="Take-profit distance for strategies with fixed targets"
    )
    reference_price: float
    last_bar_ts: datetime
    reasoning: list[str]


class SignalAgent(Agent[SignalInput, SignalSnapshot, SignalOutput]):
    name = "strategy_signal"
    version = "1.0.0"
    schema_version = SCHEMA_VERSION

    def run(self, inp: SignalInput, snap: SignalSnapshot) -> SignalOutput:
        n = len(snap.ts)
        if n < 3:
            raise ValueError("not enough bars for a signal")
        if snap.ts[-1] > inp.as_of:
            raise ValueError("snapshot contains bars after as_of")
        strat = get_strategy(inp.strategy)
        params = type(strat).Params(**inp.params)
        data = PriceData.of(
            snap.ts, snap.open, snap.high, snap.low, snap.close, companion_from(snap)
        )
        sig = strat.generate_signals(data, params)
        warnings: list[str] = []
        raw_want = int(sig.entry[n - 1])
        if inp.avoid_news:
            # validated without news entries, so its live signals skip them too
            near = near_news(
                snap.ts,
                inp.timeframe.duration,
                snap.news_ts,
                before=timedelta(minutes=inp.news_before_minutes),
                after=timedelta(minutes=inp.news_after_minutes),
            )
            sig = without_news_entries(sig, near)
            if snap.news_end is None or snap.ts[-1] > snap.news_end:
                warnings.append("news calendar is out of date: recent entries are not filtered")
        sim = simulate(
            data,
            sig,
            cost=_ZERO,
            unit_rule=UnitRule(step=1, min=1),
            risk_fraction=0.01,
            initial_equity=1e12,
            quote_to_account=np.ones(n),
            rollovers=[0] * n,
            start=0,
            end=n - 1,
            reverse_on_opposite=type(strat).reverse_on_opposite,
        )
        last = n - 1
        open_trade = sim.trades[-1] if sim.trades and sim.trades[-1].exit_reason == "END" else None
        want = int(sig.entry[last])
        stop = float(sig.stop_distance[last])
        target = float(sig.target_distance[last]) if sig.target_distance is not None else math.nan
        direction, state, age, bar_ts, stop_d = "NONE", "NONE", None, None, None
        target_d: float | None = None
        reasoning: list[str] = []
        reversing = open_trade is not None and want == -open_trade.direction
        if want and np.isfinite(stop) and stop > 0 and (open_trade is None or reversing):
            direction = "LONG" if want > 0 else "SHORT"
            state, age, bar_ts, stop_d = "FRESH", 0, snap.ts[last], stop
            target_d = target if math.isfinite(target) and target > 0 else None
            reasoning.append(
                f"{inp.strategy} signalled {direction} on the {snap.ts[last]:%Y-%m-%d %H:%M}Z "
                f"close; fills at the next open"
            )
        elif open_trade is not None:
            direction = "LONG" if open_trade.direction > 0 else "SHORT"
            sig_bar = open_trade.entry_index - 1
            state, age, bar_ts = "ACTIVE", last - sig_bar, snap.ts[sig_bar]
            stop_d = abs(open_trade.entry_price - open_trade.stop_price)
            if math.isfinite(open_trade.target_price):
                target_d = abs(open_trade.target_price - open_trade.entry_price)
            reasoning.append(
                f"{inp.strategy} {direction} position open since signal bar "
                f"{bar_ts:%Y-%m-%d %H:%M}Z ({age} bars ago), stop {open_trade.stop_price:.6g}"
            )
        else:
            reasoning.append(f"{inp.strategy} is flat at the last bar")
        if raw_want and not want:
            reasoning.append("The latest entry signal was skipped: too close to scheduled news")
        reasoning.append(
            f"Backtest {inp.backtest_id} status {inp.backtest_status}, "
            f"deflated Sharpe {inp.deflated_sharpe:.3f}, params {params.model_dump()}"
        )
        return SignalOutput(
            schema_version=SCHEMA_VERSION,
            symbol=inp.symbol,
            as_of=inp.as_of,
            data_sources=["ohlcv", f"backtest:{inp.backtest_id}"],
            warnings=warnings,
            asset_class=inp.asset_class,
            timeframe=inp.timeframe,
            strategy=inp.strategy,
            params=params.model_dump(),
            backtest_id=inp.backtest_id,
            backtest_status=inp.backtest_status,
            deflated_sharpe=inp.deflated_sharpe,
            direction=direction,
            state=state,
            age_bars=age,
            signal_bar_ts=bar_ts,
            stop_distance=stop_d,
            target_distance=target_d,
            reference_price=float(snap.close[last]),
            last_bar_ts=snap.ts[last],
            reasoning=reasoning,
        )


def companion_from(snap: Any) -> CompanionData | None:
    """Companion arrays of a Backtest/Signal snapshot, if it carries them."""
    if snap.companion_high is None or snap.companion_low is None or snap.companion_close is None:
        return None
    return CompanionData.from_lists(snap.companion_high, snap.companion_low, snap.companion_close)
