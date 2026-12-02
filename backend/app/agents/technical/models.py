"""Pydantic models for Agent 2 (technical analysis)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import Field, field_validator

from app.agents.base import AgentInput, AgentModel, AgentOutput
from app.agents.technical.analysis import StructureLabel, Trend, VolatilityRegime
from app.core.enums import AssetClass, Bias, Timeframe, VolumeType
from app.core.timeutil import ensure_utc

SCHEMA_VERSION = "1.0"


class PriceBar(AgentModel):
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int | None

    @field_validator("ts")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class TechnicalInput(AgentInput):
    schema_version: str = SCHEMA_VERSION
    asset_class: AssetClass
    timeframe: Timeframe
    market_data_run_id: uuid.UUID | None = Field(
        default=None, description="Agent 1 run that last updated this series (traceability)"
    )


class TechnicalSnapshot(AgentModel):
    """Bars completed at as_of (stocks: split/dividend-adjusted prices)."""

    bars: list[PriceBar]
    source: str
    volume_type: VolumeType
    adjusted: bool
    price_decimals: int = Field(ge=0, le=10)
    missing_bars_in_window: int = Field(ge=0)
    session_keys: list[str] = Field(description="Trading-session id per bar (for VWAP)")


class PriceLevel(AgentModel):
    price: Decimal
    touches: int
    last_touch: datetime
    strength: float = Field(ge=0, le=1)


class SwingPoint(AgentModel):
    ts: datetime
    price: Decimal


class MarketStructure(AgentModel):
    label: StructureLabel
    high_pattern: str | None
    low_pattern: str | None
    last_swing_high: SwingPoint | None
    prev_swing_high: SwingPoint | None
    last_swing_low: SwingPoint | None
    prev_swing_low: SwingPoint | None


class VolumeAnalysis(AgentModel):
    relative_volume: float | None = Field(description="Last volume / mean of previous N")
    vwap: Decimal | None
    close_vs_vwap: str | None  # ABOVE | BELOW | AT
    obv_slope_sign: int = Field(ge=-1, le=1, description="Sign of OBV change over N bars")


class TechnicalOutput(AgentOutput):
    asset_class: AssetClass
    timeframe: Timeframe
    last_bar_ts: datetime
    last_close: Decimal
    bars_used: int
    trend: Trend
    trend_strength: float = Field(ge=0, le=1, description="ADX / 50, capped at 1")
    momentum_score: float = Field(ge=0, le=1)
    volatility_score: float = Field(ge=0, le=1, description="ATR% percentile")
    volatility_regime: VolatilityRegime
    support_levels: list[PriceLevel]
    resistance_levels: list[PriceLevel]
    market_structure: MarketStructure
    volume_analysis: VolumeAnalysis | None
    technical_bias: Bias
    confidence: float = Field(ge=0, le=1)
    directional_score: float = Field(ge=-1, le=1)
    score_components: dict[str, float]
    indicators: dict[str, float | None]
    reasoning: list[str]
