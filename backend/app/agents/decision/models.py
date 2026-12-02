"""Pydantic models for Agent 8 (master decision)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from app.agents.base import AgentInput, AgentModel, AgentOutput
from app.agents.forecast.models import ForecastOutput
from app.agents.fundamental.models import FundamentalOutput
from app.agents.news.models import NewsSentimentOutput
from app.agents.risk.models import RiskOutput, TakeProfit
from app.agents.strategy.signal import SignalOutput
from app.agents.technical.models import TechnicalOutput
from app.core.enums import AssetClass, ImpactLevel, Timeframe

SCHEMA_VERSION = "1.0"


class UpcomingEvent(AgentModel):
    kind: str  # ECONOMIC | EARNINGS
    name: str
    at: datetime
    impact: ImpactLevel
    key: str  # currency (economic) or ticker (earnings)


class DecisionInput(AgentInput):
    schema_version: str = SCHEMA_VERSION
    asset_class: AssetClass
    timeframe: Timeframe
    base_currency: str | None = None
    quote_currency: str | None = None


class DecisionSnapshot(AgentModel):
    """Stored agent outputs (by id) plus calendar events and data freshness."""

    technical: TechnicalOutput | None
    fundamental: FundamentalOutput | None
    news: NewsSentimentOutput | None
    forecast: ForecastOutput | None
    signal: SignalOutput | None
    risk: RiskOutput | None
    validated_backtest_exists: bool
    events: list[UpcomingEvent]
    last_bar_close: datetime | None
    output_ids: dict[str, str]


class Gate(AgentModel):
    name: str
    passed: bool
    effect: str | None = Field(description="Action forced when failed: HOLD | WATCHLIST")
    detail: str


class ScoreComponent(AgentModel):
    agent: str
    value: float = Field(ge=-1, le=1, description="Directional value in [-1, 1]")
    weight: float
    contribution: float
    output_id: str | None
    fact: str


class TradeSetup(AgentModel):
    """Agent 7's sized trade for the current direction, shown on every recommendation.

    ``validated`` is true only when a VALIDATED strategy's current signal points
    the same way; otherwise the setup follows the technical bias alone and is
    for study, not a recommendation to trade.
    """

    direction: str = Field(description="LONG | SHORT")
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: list[TakeProfit]
    position_size: int
    risk_amount: Decimal
    risk_reward_ratio: float
    approved: bool = Field(description="Agent 7 limit checks passed")
    validated: bool
    basis: str


class DecisionOutput(AgentOutput):
    asset_class: AssetClass
    timeframe: Timeframe
    action: str = Field(description="LONG | SHORT | WATCHLIST | HOLD")
    entry_price: Decimal | None
    entry_type: str | None = Field(description="MARKET | LIMIT")
    stop_loss: Decimal | None
    take_profit: list[TakeProfit]
    position_size: int | None
    confidence_score: float = Field(ge=0, le=1)
    score: float = Field(ge=-1, le=1)
    score_breakdown: list[ScoreComponent]
    gates: list[Gate]
    reasoning: list[str]
    agent_output_ids: dict[str, str]
    disclaimer: str
    setup: TradeSetup | None = Field(
        default=None, description="Sized setup for the current direction (validated or not)"
    )
