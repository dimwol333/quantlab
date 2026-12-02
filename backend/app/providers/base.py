"""DataProvider interface.

Adding a data source = one adapter class decorated with ``@register_provider``
plus its name in ``config/providers.yaml``. Adapters declare which secrets
they need; a missing secret disables the adapter (logged warning, no crash).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, field_validator

from app.agents.market_data.models import RawBar
from app.core.config import Settings, YamlConfig
from app.core.enums import (
    AssetClass,
    CorporateActionType,
    EarningsHour,
    FxDailyAlignment,
    ImpactLevel,
    Timeframe,
    VolumeType,
)
from app.core.timeutil import ensure_utc
from app.providers.http import HttpClient


class ProviderError(Exception):
    """Base class for provider failures."""


class ProviderUnavailableError(ProviderError):
    """Provider cannot serve this request (disabled, no access, plan limit)."""


class ProviderRequestError(ProviderError):
    """The provider was reachable but the request failed."""


@dataclass(frozen=True, slots=True)
class ProviderStatus:
    name: str
    capability: str
    enabled: bool
    reason: str | None


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CorporateActionRecord(_Record):
    ex_date: datetime
    action_type: CorporateActionType
    value: Decimal

    @field_validator("ex_date")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class EconomicEventRecord(_Record):
    source: str
    external_id: str
    event_name: str
    country: str
    currency: str | None
    impact: ImpactLevel
    scheduled_at: datetime
    actual: Decimal | None = None
    forecast: Decimal | None = None
    previous: Decimal | None = None
    unit: str | None = None
    published_at: datetime | None = None

    @field_validator("scheduled_at", "published_at")
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        return None if v is None else ensure_utc(v)


class EarningsEventRecord(_Record):
    source: str
    ticker: str
    report_date: date
    hour: EarningsHour
    scheduled_at: datetime
    fiscal_year: int | None = None
    fiscal_quarter: int | None = None
    eps_estimate: Decimal | None = None
    eps_actual: Decimal | None = None
    revenue_estimate: Decimal | None = None
    revenue_actual: Decimal | None = None
    published_at: datetime | None = None

    @field_validator("scheduled_at", "published_at")
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        return None if v is None else ensure_utc(v)


class FundamentalFactRecord(_Record):
    concept: str  # "us-gaap:Revenues"
    unit: str
    period_start: date | None
    period_end: date
    fiscal_year: int | None
    fiscal_period: str | None
    form: str
    value: Decimal
    accession: str
    published_at: datetime

    @field_validator("published_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class CompanyFacts(_Record):
    cik: str
    entity_name: str | None
    facts: list[FundamentalFactRecord]


class MacroObservationRecord(_Record):
    series_id: str
    observation_date: date
    value: Decimal
    published_at: datetime
    vintage_end: datetime | None = None

    @field_validator("published_at", "vintage_end")
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        return None if v is None else ensure_utc(v)


class NewsArticleRecord(_Record):
    source: str
    external_id: str
    url: str
    title: str
    publisher: str
    published_at: datetime
    text: str
    category: str | None = None
    related_tickers: list[str] = []

    @field_validator("published_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


@dataclass(slots=True)
class NewsBatch:
    articles: list[NewsArticleRecord]
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class MacroBatch:
    observations: list[MacroObservationRecord]
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class OHLCVBatch:
    bars: list[RawBar]
    corporate_actions: list[CorporateActionRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class DataProvider(ABC):
    name: ClassVar[str]
    capability: ClassVar[str]
    required_secrets: ClassVar[tuple[str, ...]] = ()

    def __init__(self, settings: Settings, config: YamlConfig, http: HttpClient) -> None:
        self.settings = settings
        self.config = config
        self.http = http

    def status(self) -> ProviderStatus:
        missing = [s for s in self.required_secrets if self.settings.secret(s) is None]
        if missing:
            reason = "missing " + ", ".join(m.upper() for m in missing)
            return ProviderStatus(self.name, self.capability, False, reason)
        return ProviderStatus(self.name, self.capability, True, None)

    def _secret(self, name: str) -> str:
        value = self.settings.secret(name)
        if value is None:
            raise ProviderUnavailableError(f"{self.name}: {name.upper()} not configured")
        return value


class OHLCVProvider(DataProvider):
    capability = "ohlcv"
    asset_classes: ClassVar[frozenset[AssetClass]]
    timeframes: ClassVar[frozenset[Timeframe]]
    volume_type: ClassVar[VolumeType]
    fx_daily_alignment: ClassVar[FxDailyAlignment] = FxDailyAlignment.NY17

    def supports(self, asset_class: AssetClass, timeframe: Timeframe) -> bool:
        return asset_class in self.asset_classes and timeframe in self.timeframes

    @abstractmethod
    async def fetch_ohlcv(
        self,
        ticker: str,
        asset_class: AssetClass,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> OHLCVBatch:
        """Return bars with open time in [start, end] (UTC). May include incomplete bars."""


class EconomicCalendarProvider(DataProvider):
    capability = "economic_calendar"

    @abstractmethod
    async def fetch_economic_events(self, start: date, end: date) -> list[EconomicEventRecord]:
        """Economic events scheduled between start and end (inclusive dates)."""


class EarningsCalendarProvider(DataProvider):
    capability = "earnings_calendar"

    @abstractmethod
    async def fetch_earnings(
        self, start: date, end: date, tickers: list[str]
    ) -> list[EarningsEventRecord]:
        """Earnings reports between start and end for the given tickers."""


class FundamentalsProvider(DataProvider):
    capability = "fundamentals"

    @abstractmethod
    async def fetch_company_facts(self, ticker: str, concepts: set[str]) -> CompanyFacts:
        """Every filed fact for ``concepts`` (qualified, e.g. ``us-gaap:Revenues``)."""


class MacroProvider(DataProvider):
    capability = "macro"

    @abstractmethod
    async def fetch_series(
        self, series_id: str, observation_start: date, *, vintages: bool, publication_lag_days: int
    ) -> MacroBatch:
        """All observations (and vintages when requested) of one series."""


class NewsProvider(DataProvider):
    capability = "news"

    @abstractmethod
    async def fetch_news(self, start: datetime, end: datetime, tickers: list[str]) -> NewsBatch:
        """Articles published in [start, end]; ``tickers`` are the stocks in the universe."""
