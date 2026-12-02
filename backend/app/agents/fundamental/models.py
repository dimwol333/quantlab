"""Pydantic models for Agent 3 (fundamental analysis)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import Field, field_validator

from app.agents.base import AgentInput, AgentModel, AgentOutput
from app.core.enums import AssetClass, Bias
from app.core.timeutil import ensure_utc

SCHEMA_VERSION = "1.0"


class FactPoint(AgentModel):
    """One XBRL fact as filed. ``filed_at`` is the point-in-time publication time."""

    concept: str
    unit: str
    period_start: date | None
    period_end: date
    form: str
    value: Decimal
    accession: str
    filed_at: datetime

    @field_validator("filed_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class PricePoint(AgentModel):
    ts: datetime
    close: Decimal


class MacroPoint(AgentModel):
    """One observation vintage. ``published_at`` = when this value became known."""

    series_id: str
    observation_date: date
    value: Decimal
    published_at: datetime

    @field_validator("published_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class FundamentalInput(AgentInput):
    schema_version: str = SCHEMA_VERSION
    asset_class: AssetClass


class StockFundamentalSnapshot(AgentModel):
    facts: list[FactPoint]
    prices: list[PricePoint] = Field(description="Raw daily closes up to as_of")
    source: str = "sec_edgar"


class FxFundamentalSnapshot(AgentModel):
    base: str
    quote: str
    observations: dict[str, list[MacroPoint]] = Field(description="By FRED series id")
    source: str = "fred_macro"


class Factor(AgentModel):
    metric: str
    value: float
    as_of: datetime
    source: str
    detail: str


class StanceLabel(StrEnum):
    TIGHTENING = "TIGHTENING"
    EASING = "EASING"
    HOLD = "HOLD"


class RateDecision(AgentModel):
    effective_date: date
    previous: float
    new: float
    direction: str  # HIKE | CUT


class CurrencyMacro(AgentModel):
    currency: str
    policy_rate: float | None
    cpi_yoy: float | None
    gdp_growth: float | None
    unemployment: float | None
    unemployment_3m_change: float | None
    yield_2y: float | None
    observation_dates: dict[str, date]
    central_bank_stance: StanceLabel | None
    recent_rate_decisions: list[RateDecision]


class FundamentalOutput(AgentOutput):
    asset_class: AssetClass
    bullish_factors: list[Factor]
    bearish_factors: list[Factor]
    neutral_factors: list[Factor]
    metrics: dict[str, float | None]
    score: float = Field(ge=-1, le=1)
    coverage: float = Field(ge=0, le=1)
    fundamental_bias: Bias
    confidence_score: float = Field(ge=0, le=1)
    fiscal_period_end: date | None = None
    latest_filing: str | None = None
    currencies: dict[str, CurrencyMacro] | None = None
    reasoning: list[str]
