"""API request/response models (with OpenAPI examples)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.enums import (
    AgentRunStatus,
    AssetClass,
    CorporateActionType,
    EarningsHour,
    ImpactLevel,
    JobStatus,
    Timeframe,
)
from app.core.symbols import parse_symbol

T = TypeVar("T")


class Page[T](BaseModel):
    items: list[T]
    total: int = Field(examples=[1250])
    limit: int = Field(examples=[500])
    offset: int = Field(examples=[0])


class _ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth2 token type, not a secret
    expires_in: int = Field(examples=[3600])


class UserOut(_ORM):
    username: str = Field(examples=["admin"])
    is_admin: bool


class SymbolOut(_ORM):
    ticker: str = Field(examples=["EUR_USD"])
    asset_class: AssetClass
    name: str | None = Field(examples=["EUR_USD"])
    exchange: str | None
    currency: str | None = Field(examples=["USD"])
    base_currency: str | None = Field(examples=["EUR"])
    quote_currency: str | None = Field(examples=["USD"])
    sector: str | None
    is_active: bool


class SymbolCreate(BaseModel):
    ticker: str = Field(examples=["NVDA"])
    asset_class: AssetClass = Field(examples=["STOCK"])
    name: str | None = Field(default=None, examples=["NVIDIA Corp."])
    exchange: str | None = Field(default=None, examples=["NASDAQ"])
    currency: str | None = Field(default=None, examples=["USD"])
    sector: str | None = Field(default=None, examples=["Information Technology"])

    @model_validator(mode="after")
    def _check(self) -> SymbolCreate:
        parse_symbol(self.ticker, self.asset_class)
        return self


class GapOut(_ORM):
    timeframe: Timeframe
    gap_start: datetime
    gap_end: datetime
    missing_bars: int
    source: str
    detected_at: datetime
    resolved_at: datetime | None


class CorporateActionOut(_ORM):
    ex_date: datetime
    action_type: CorporateActionType
    value: Decimal
    source: str


class EconomicEventOut(_ORM):
    source: str
    event_name: str = Field(examples=["Consumer Price Index"])
    country: str = Field(examples=["US"])
    currency: str | None = Field(examples=["USD"])
    impact: ImpactLevel
    scheduled_at: datetime
    actual: Decimal | None
    forecast: Decimal | None
    previous: Decimal | None
    unit: str | None
    published_at: datetime | None
    retrieved_at: datetime


class EarningsEventOut(_ORM):
    source: str
    ticker: str = Field(examples=["AAPL"])
    report_date: date
    hour: EarningsHour
    scheduled_at: datetime
    fiscal_year: int | None
    fiscal_quarter: int | None
    eps_estimate: Decimal | None
    eps_actual: Decimal | None
    revenue_estimate: Decimal | None
    revenue_actual: Decimal | None
    published_at: datetime | None


class ProviderStatusOut(BaseModel):
    name: str = Field(examples=["oanda"])
    capability: str = Field(examples=["ohlcv"])
    enabled: bool
    reason: str | None = Field(examples=["missing OANDA_API_TOKEN"])


class BackfillRequest(BaseModel):
    symbol: str = Field(examples=["EUR_USD"])
    timeframe: Timeframe = Field(examples=["1h"])
    start: datetime | None = Field(
        default=None,
        description="UTC start; default = incremental from last bar, or configured lookback",
        examples=["2024-01-01T00:00:00Z"],
    )
    end: datetime | None = Field(default=None, examples=[None])

    @model_validator(mode="after")
    def _tz(self) -> BackfillRequest:
        for v in (self.start, self.end):
            if v is not None and v.tzinfo is None:
                raise ValueError("timestamps must include a timezone (use Z for UTC)")
        return self


class JobAccepted(BaseModel):
    job_id: uuid.UUID
    status: JobStatus = JobStatus.PENDING
    poll_url: str = Field(examples=["/api/v1/jobs/2f0c..."])


class JobOut(_ORM):
    id: uuid.UUID
    job_type: str = Field(examples=["ohlcv_ingest"])
    status: JobStatus
    params: dict[str, Any]
    result: dict[str, Any] | None
    error: str | None
    created_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class AgentRunOut(_ORM):
    id: uuid.UUID
    agent_name: str = Field(examples=["market_data"])
    agent_version: str
    schema_version: str
    symbol: str | None
    timeframe: Timeframe | None
    as_of: datetime
    status: AgentRunStatus
    input_payload: dict[str, Any]
    input_hash: str
    output_payload: dict[str, Any] | None
    output_hash: str | None
    warnings: list[str]
    error: str | None
    git_commit: str
    job_id: uuid.UUID | None
    started_at: datetime
    finished_at: datetime
