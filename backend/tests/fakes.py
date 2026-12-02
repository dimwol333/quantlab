"""In-memory providers and data builders used by tests (no network)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar

from app.agents.market_data.models import RawBar
from app.core.config import YamlConfig
from app.core.enums import AssetClass, FxDailyAlignment, ImpactLevel, Timeframe, VolumeType
from app.core.market_calendar import expected_bar_starts
from app.providers.base import (
    CompanyFacts,
    EarningsCalendarProvider,
    EarningsEventRecord,
    EconomicCalendarProvider,
    EconomicEventRecord,
    FundamentalFactRecord,
    FundamentalsProvider,
    MacroBatch,
    MacroObservationRecord,
    MacroProvider,
    NewsArticleRecord,
    NewsBatch,
    NewsProvider,
    OHLCVBatch,
    OHLCVProvider,
    ProviderUnavailableError,
)
from app.providers.registry import register_provider


def make_bars(
    asset_class: AssetClass,
    timeframe: Timeframe,
    start: datetime,
    end: datetime,
    *,
    base: str = "100",
    adjusted: bool = False,
    alignment: FxDailyAlignment = FxDailyAlignment.NY17,
    step: str = "0",
) -> list[RawBar]:
    """Bars on the trading calendar; ``step`` adds a linear trend per bar."""
    out: list[RawBar] = []
    for i, ts in enumerate(expected_bar_starts(asset_class, timeframe, start, end, alignment)):
        o = Decimal(base) + Decimal(i % 7) / 10 + Decimal(step) * i
        bar = RawBar(
            ts=ts,
            open=o,
            high=o + Decimal("1"),
            low=o - Decimal("1"),
            close=o + Decimal("0.5"),
            volume=1000 + i,
            adj_open=o / 2 if adjusted else None,
            adj_high=(o + 1) / 2 if adjusted else None,
            adj_low=(o - 1) / 2 if adjusted else None,
            adj_close=(o + Decimal("0.5")) / 2 if adjusted else None,
        )
        out.append(bar)
    return out


class _FakeOHLCVBase(OHLCVProvider):
    batches: ClassVar[dict[tuple[str, Timeframe], OHLCVBatch]]
    errors: ClassVar[dict[str, Exception]]
    calls: ClassVar[list[tuple[str, Timeframe, datetime, datetime]]]

    async def fetch_ohlcv(
        self,
        ticker: str,
        asset_class: AssetClass,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> OHLCVBatch:
        type(self).calls.append((ticker, timeframe, start, end))
        if ticker in self.errors:
            raise self.errors[ticker]
        batch = self.batches.get((ticker, timeframe), OHLCVBatch(bars=[]))
        return OHLCVBatch(
            bars=[b for b in batch.bars if start <= b.ts <= end],
            corporate_actions=list(batch.corporate_actions),
            warnings=list(batch.warnings),
        )


@register_provider
class FakeStock(_FakeOHLCVBase):
    name = "fake_stock"
    asset_classes = frozenset({AssetClass.STOCK})
    timeframes = frozenset({Timeframe.H1, Timeframe.H4, Timeframe.D1})
    volume_type = VolumeType.REAL
    batches = {}  # noqa: RUF012
    errors = {}  # noqa: RUF012
    calls = []  # noqa: RUF012


@register_provider
class FakeFx(_FakeOHLCVBase):
    name = "fake_fx"
    asset_classes = frozenset({AssetClass.FX})
    timeframes = frozenset({Timeframe.H1, Timeframe.H4, Timeframe.D1})
    volume_type = VolumeType.TICK
    batches = {}  # noqa: RUF012
    errors = {}  # noqa: RUF012
    calls = []  # noqa: RUF012


@register_provider
class FakeFxDaily(_FakeOHLCVBase):
    name = "fake_fx_daily"
    asset_classes = frozenset({AssetClass.FX})
    timeframes = frozenset({Timeframe.D1})
    volume_type = VolumeType.TICK
    fx_daily_alignment = FxDailyAlignment.UTC00
    batches = {}  # noqa: RUF012
    errors = {}  # noqa: RUF012
    calls = []  # noqa: RUF012


@register_provider
class FakeEconUnavailable(EconomicCalendarProvider):
    name = "fake_econ_premium"

    async def fetch_economic_events(self, start: date, end: date) -> list[EconomicEventRecord]:
        raise ProviderUnavailableError("fake_econ_premium: access denied")


@register_provider
class FakeEcon(EconomicCalendarProvider):
    name = "fake_econ"
    events: ClassVar[list[EconomicEventRecord]] = []

    async def fetch_economic_events(self, start: date, end: date) -> list[EconomicEventRecord]:
        return [e for e in self.events if start <= e.scheduled_at.date() <= end]


@register_provider
class FakeEarnings(EarningsCalendarProvider):
    name = "fake_earnings"
    events: ClassVar[list[EarningsEventRecord]] = []

    async def fetch_earnings(
        self, start: date, end: date, tickers: list[str]
    ) -> list[EarningsEventRecord]:
        return [e for e in self.events if e.ticker in tickers and start <= e.report_date <= end]


@register_provider
class FakeFundamentals(FundamentalsProvider):
    name = "fake_fundamentals"
    facts: ClassVar[dict[str, list[FundamentalFactRecord]]] = {}

    async def fetch_company_facts(self, ticker: str, concepts: set[str]) -> CompanyFacts:
        if ticker not in self.facts:
            raise ProviderUnavailableError(f"fake_fundamentals: no facts for {ticker}")
        return CompanyFacts(
            cik="0000000001",
            entity_name=ticker,
            facts=[f for f in self.facts[ticker] if f.concept in concepts],
        )


@register_provider
class FakeMacro(MacroProvider):
    name = "fake_macro"
    series: ClassVar[dict[str, list[MacroObservationRecord]]] = {}

    async def fetch_series(
        self, series_id: str, observation_start: date, *, vintages: bool, publication_lag_days: int
    ) -> MacroBatch:
        if series_id not in self.series:
            raise ProviderUnavailableError(f"fake_macro: unknown series {series_id}")
        return MacroBatch(observations=list(self.series[series_id]), warnings=[])


@register_provider
class FakeNews(NewsProvider):
    name = "fake_news"
    articles: ClassVar[list[NewsArticleRecord]] = []
    fail: ClassVar[bool] = False

    async def fetch_news(self, start: datetime, end: datetime, tickers: list[str]) -> NewsBatch:
        if self.fail:
            raise ProviderUnavailableError("fake_news: down")
        return NewsBatch(
            articles=[a for a in self.articles if start <= a.published_at <= end],
            warnings=["fake note"],
        )


def article(
    url: str, title: str, published_at: datetime, text: str = "", tickers: list[str] | None = None
) -> NewsArticleRecord:
    return NewsArticleRecord(
        source="fake_news",
        external_id=url,
        url=url,
        title=title,
        publisher="Fake Wire",
        published_at=published_at,
        text=text,
        related_tickers=tickers or [],
    )


def econ_event(
    ts: datetime, name: str = "CPI", impact: ImpactLevel = ImpactLevel.HIGH
) -> EconomicEventRecord:
    return EconomicEventRecord(
        source="fake_econ",
        external_id=f"{name}:{ts.isoformat()}",
        event_name=name,
        country="US",
        currency="USD",
        impact=impact,
        scheduled_at=ts,
    )


def reset() -> None:
    for cls in (FakeStock, FakeFx, FakeFxDaily):
        cls.batches.clear()
        cls.errors.clear()
        cls.calls.clear()
    FakeEcon.events = []
    FakeEarnings.events = []
    FakeFundamentals.facts = {}
    FakeMacro.series = {}
    FakeNews.articles = []
    FakeNews.fail = False


def fake_config(base: YamlConfig) -> YamlConfig:
    providers = base.providers.model_copy(
        update={
            "ohlcv": {
                AssetClass.STOCK: ["fake_stock"],
                AssetClass.FX: ["fake_fx", "fake_fx_daily"],
            },
            "economic_calendar": ["fake_econ_premium", "fake_econ"],
            "earnings_calendar": ["fake_earnings"],
            "fundamentals": ["fake_fundamentals"],
            "macro": ["fake_macro"],
            "news": ["fake_news"],
        }
    )
    return base.model_copy(update={"providers": providers})
