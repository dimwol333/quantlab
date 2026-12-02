"""Pydantic models for Agent 6 (forecasting)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field, model_validator

from app.agents.base import AgentInput, AgentModel, AgentOutput
from app.core.enums import AssetClass, Timeframe

SCHEMA_VERSION = "1.0"


class ForecastInput(AgentInput):
    schema_version: str = SCHEMA_VERSION
    asset_class: AssetClass
    timeframe: Timeframe
    horizon: int = Field(ge=1)


class ForecastSnapshot(AgentModel):
    ts: list[datetime]
    high: list[float]
    low: list[float]
    close: list[float]
    price_decimals: int = Field(ge=0, le=10)
    source: str


class ClassProbs(AgentModel):
    bullish: float = Field(ge=0, le=1)
    bearish: float = Field(ge=0, le=1)
    neutral: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _sum(self) -> ClassProbs:
        if abs(self.bullish + self.bearish + self.neutral - 1.0) > 1e-6:
            raise ValueError("probabilities must sum to 1")
        return self


class ModelResult(AgentModel):
    name: str
    probabilities: ClassProbs
    expected_range_returns: dict[str, float] = Field(description="p10/p50/p90 horizon returns")
    brier_score: float | None
    kept: bool
    note: str


class ReliabilityBin(AgentModel):
    bin_low: float
    bin_high: float
    mean_predicted: float | None
    observed_frequency: float | None
    count: int


class ForecastOutput(AgentOutput):
    asset_class: AssetClass
    timeframe: Timeframe
    horizon: int
    last_bar_ts: datetime
    last_close: Decimal
    neutral_band: Decimal = Field(description="k x ATR in price units")
    bullish_probability: float = Field(ge=0, le=1)
    bearish_probability: float = Field(ge=0, le=1)
    neutral_probability: float = Field(ge=0, le=1)
    expected_range: dict[str, Decimal] = Field(
        description="p10/p50/p90 price levels at the horizon"
    )
    confidence: float = Field(ge=0, le=1)
    calibrated: bool
    brier_score: float | None
    brier_reference: float | None = Field(description="Climatology (historical frequency) Brier")
    expected_calibration_error: float | None
    evaluation_origins: int
    reliability_curve: list[ReliabilityBin]
    models: list[ModelResult]
    current_regime: str
    statements: list[str]
