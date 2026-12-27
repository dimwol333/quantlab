"""Pydantic models for Agent 5 (strategy research and backtesting)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field, model_validator

from app.agents.base import AgentInput, AgentModel, AgentOutput
from app.agents.strategy.metrics import Metrics
from app.core.enums import AssetClass, Timeframe

SCHEMA_VERSION = "1.0"


class BacktestInput(AgentInput):
    schema_version: str = SCHEMA_VERSION
    asset_class: AssetClass
    timeframe: Timeframe
    quote_currency: str
    account_currency: str
    strategy: str
    strategy_version: str
    grid: dict[str, list[Any]] | None = Field(default=None, description="Override default grid")
    avoid_news: bool = Field(default=False, description="Skip entries around scheduled news")
    news_before_minutes: int = 60
    news_after_minutes: int = 60


class BacktestSnapshot(AgentModel):
    ts: list[datetime]
    open: list[float]
    high: list[float]
    low: list[float]
    close: list[float]
    quote_to_account: list[float]
    source: str
    adjusted: bool
    companion_symbol: str | None = None
    companion_high: list[float | None] | None = None
    companion_low: list[float | None] | None = None
    companion_close: list[float | None] | None = None
    news_ts: list[datetime] = Field(default=[], description="Scheduled high-impact releases")
    news_start: datetime | None = Field(default=None, description="Calendar covers from here")
    news_end: datetime | None = None
    news_complete_until: datetime | None = Field(
        default=None, description="After this only the main releases are listed"
    )

    @model_validator(mode="after")
    def _lengths(self) -> BacktestSnapshot:
        n = len(self.ts)
        lengths = [len(x) for x in (self.open, self.high, self.low, self.close)]
        lengths.append(len(self.quote_to_account))
        for comp in (self.companion_high, self.companion_low, self.companion_close):
            if comp is not None:
                lengths.append(len(comp))
        if any(m != n for m in lengths):
            raise ValueError("snapshot arrays must have equal length")
        if self.ts != sorted(self.ts):
            raise ValueError("ts must be ascending")
        return self


class Check(AgentModel):
    name: str
    passed: bool
    value: float
    threshold: float
    detail: str


class WalkForwardWindow(AgentModel):
    train_start: datetime
    train_end: datetime
    test_start: datetime
    test_end: datetime
    best_params: dict[str, Any]
    train_cagr: float
    test_cagr: float
    test_total_return: float
    test_trades: int


class MonteCarloSummary(AgentModel):
    runs: int
    seed: int
    trades: int
    reshuffle_max_dd: dict[str, float]
    bootstrap_max_dd: dict[str, float]
    bootstrap_total_return: dict[str, float]


class SensitivityPoint(AgentModel):
    param: str
    value: float
    sharpe: float
    ratio_to_base: float | None


class Sensitivity(AgentModel):
    shift: float
    base_sharpe: float
    points: list[SensitivityPoint]
    collapsed: bool


class Heatmap(AgentModel):
    x_param: str
    y_param: str
    x_values: list[Any]
    y_values: list[Any]
    sharpe: list[list[float | None]] = Field(description="rows = y_values, columns = x_values")


class RegimeStat(AgentModel):
    regime: str
    trades: int
    win_rate: float
    avg_r_multiple: float
    net_pnl: float


class TradeRecord(AgentModel):
    entry_ts: datetime
    exit_ts: datetime
    direction: int
    units: int
    entry_price: float
    exit_price: float
    stop_price: float
    gross_pnl: float
    costs: float
    net_pnl: float
    r_multiple: float
    exit_reason: str
    segment: str  # IN_SAMPLE | OUT_OF_SAMPLE


class BacktestOutput(AgentOutput):
    asset_class: AssetClass
    timeframe: Timeframe
    strategy: str
    strategy_version: str
    status: str = Field(description="VALIDATED | REJECTED")
    reasons: list[str]
    checks: list[Check]
    best_params: dict[str, Any]
    n_trials: int
    data_start: datetime
    data_end: datetime
    holdout_start: datetime
    metrics_in_sample: Metrics
    metrics_out_of_sample: Metrics
    metrics_full: Metrics
    walk_forward: list[WalkForwardWindow]
    walk_forward_efficiency: float
    profitable_window_fraction: float
    monte_carlo: MonteCarloSummary
    sensitivity: Sensitivity
    heatmap: Heatmap | None
    regimes: dict[str, list[RegimeStat]]
    deflated_sharpe: float
    dsr_benchmark_sharpe: float
    avoid_news: bool = False
