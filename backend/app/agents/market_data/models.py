"""Pydantic models for Agent 1 (market data)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field, field_validator

from app.agents.base import AgentInput, AgentModel, AgentOutput
from app.core.enums import AssetClass, FxDailyAlignment, Timeframe, VolumeType
from app.core.timeutil import ensure_utc

SCHEMA_VERSION = "1.0"


class RawBar(AgentModel):
    """A bar as delivered by a provider adapter, before validation."""

    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int | None = None
    adj_open: Decimal | None = None
    adj_high: Decimal | None = None
    adj_low: Decimal | None = None
    adj_close: Decimal | None = None
    complete: bool = True

    @field_validator("ts")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class Bar(AgentModel):
    """Public bar representation (one per symbol/timeframe/ts)."""

    symbol: str
    timeframe: Timeframe
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int | None
    volume_type: VolumeType
    adjusted: bool
    source: str

    @field_validator("ts")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class RejectedBar(AgentModel):
    ts: datetime
    reasons: list[str]


class Gap(AgentModel):
    start: datetime = Field(description="Open time of the first missing bar")
    end: datetime = Field(description="Open time of the last missing bar")
    missing_bars: int = Field(ge=1)


class MarketDataInput(AgentInput):
    schema_version: str = SCHEMA_VERSION
    asset_class: AssetClass
    timeframe: Timeframe
    window_start: datetime
    window_end: datetime

    @field_validator("window_start", "window_end")
    @classmethod
    def _utc_window(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class MarketDataSnapshot(AgentModel):
    """Everything Agent 1 reads: provider bars plus already-stored timestamps."""

    source: str
    volume_type: VolumeType
    fx_daily_alignment: FxDailyAlignment = FxDailyAlignment.NY17
    raw_bars: list[RawBar]
    existing_ts: list[datetime] = Field(default_factory=list)
    provider_warnings: list[str] = Field(default_factory=list)


class MarketDataOutput(AgentOutput):
    asset_class: AssetClass
    timeframe: Timeframe
    window_start: datetime
    window_end: datetime
    volume_type: VolumeType
    bars_received: int
    bars_accepted: int
    bars_rejected: int
    bars_incomplete_dropped: int
    duplicates_in_batch: int
    first_ts: datetime | None
    last_ts: datetime | None
    bars_sha256: str = Field(description="sha256 of the canonical accepted-bar list")
    rejected: list[RejectedBar]
    gaps: list[Gap]
