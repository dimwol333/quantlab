"""Economic and earnings calendar ingestion (part of Agent 1)."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.base import AgentOutput
from app.core.config import YamlConfig
from app.core.enums import AgentRunStatus, AssetClass, ImpactLevel
from app.core.timeutil import ensure_utc, utcnow
from app.models import EarningsEvent, EconomicEvent, Symbol
from app.providers.base import (
    EarningsEventRecord,
    EconomicEventRecord,
    ProviderError,
)
from app.providers.registry import ProviderRegistry
from app.services.agent_runs import record_agent_run

logger = logging.getLogger(__name__)

AGENT_NAME = "market_data.calendars"
AGENT_VERSION = "1.0.0"
SCHEMA_VERSION = "1.0"
UNIVERSE = "ALL"


class CalendarRunOutput(AgentOutput):
    window_start: datetime
    window_end: datetime
    economic_source: str | None
    economic_events: int
    high_impact_events: int
    earnings_source: str | None
    earnings_events: int


class CalendarRefreshResult(BaseModel):
    agent_run_id: uuid.UUID
    economic_source: str | None
    economic_events: int
    earnings_source: str | None
    earnings_events: int
    warnings: list[str]


class CalendarService:
    def __init__(
        self, session: AsyncSession, registry: ProviderRegistry, config: YamlConfig
    ) -> None:
        self.session = session
        self.registry = registry
        self.config = config

    async def refresh(
        self, *, as_of: datetime, job_id: uuid.UUID | None = None
    ) -> CalendarRefreshResult:
        as_of = ensure_utc(as_of)
        md = self.config.market_data
        start = (as_of - timedelta(days=md.calendar_lookback_days)).date()
        end = (as_of + timedelta(days=md.calendar_lookahead_days)).date()
        started = utcnow()
        warnings: list[str] = []

        econ: list[EconomicEventRecord] = []
        econ_source: str | None = None
        econ_providers = self.registry.economic_calendar_providers()
        if not econ_providers:
            warnings.append("no economic calendar provider enabled")
        for provider in econ_providers:
            try:
                econ = await provider.fetch_economic_events(start, end)
            except ProviderError as exc:
                logger.warning("economic calendar %s: %s", provider.name, exc)
                warnings.append(f"{provider.name}: {exc}")
                continue
            econ_source = provider.name
            break

        tickers_rows = await self.session.execute(
            select(Symbol.ticker, Symbol.id).where(
                Symbol.asset_class == AssetClass.STOCK, Symbol.is_active.is_(True)
            )
        )
        ticker_ids = {t: i for t, i in tickers_rows.all()}
        earnings: list[EarningsEventRecord] = []
        earn_source: str | None = None
        earn_providers = self.registry.earnings_calendar_providers()
        if not earn_providers:
            warnings.append("no earnings calendar provider enabled")
        if ticker_ids:
            for eprov in earn_providers:
                try:
                    earnings = await eprov.fetch_earnings(start, end, sorted(ticker_ids))
                except ProviderError as exc:
                    logger.warning("earnings calendar %s: %s", eprov.name, exc)
                    warnings.append(f"{eprov.name}: {exc}")
                    continue
                earn_source = eprov.name
                break

        retrieved = utcnow()
        await self._upsert_economic(econ, retrieved)
        await self._upsert_earnings(earnings, ticker_ids, retrieved)

        output = CalendarRunOutput(
            schema_version=SCHEMA_VERSION,
            symbol=UNIVERSE,
            as_of=as_of,
            data_sources=[s for s in (econ_source, earn_source) if s],
            warnings=warnings,
            window_start=datetime.combine(start, datetime.min.time(), tzinfo=as_of.tzinfo),
            window_end=datetime.combine(end, datetime.min.time(), tzinfo=as_of.tzinfo),
            economic_source=econ_source,
            economic_events=len(econ),
            high_impact_events=sum(1 for e in econ if e.impact is ImpactLevel.HIGH),
            earnings_source=earn_source,
            earnings_events=len(earnings),
        )
        failed_all = econ_source is None and earn_source is None
        run = await record_agent_run(
            self.session,
            agent_name=AGENT_NAME,
            agent_version=AGENT_VERSION,
            schema_version=SCHEMA_VERSION,
            symbol=UNIVERSE,
            timeframe=None,
            as_of=as_of,
            input_payload={
                "start": start.isoformat(),
                "end": end.isoformat(),
                "tickers": sorted(ticker_ids),
            },
            output=output,
            status=AgentRunStatus.PARTIAL if (warnings or failed_all) else AgentRunStatus.SUCCESS,
            started_at=started,
            finished_at=utcnow(),
            job_id=job_id,
        )
        await self.session.commit()
        return CalendarRefreshResult(
            agent_run_id=run.id,
            economic_source=econ_source,
            economic_events=len(econ),
            earnings_source=earn_source,
            earnings_events=len(earnings),
            warnings=warnings,
        )

    async def _upsert_economic(
        self, events: list[EconomicEventRecord], retrieved: datetime
    ) -> None:
        for ev in events:
            values = {**ev.model_dump(), "retrieved_at": retrieved}
            stmt = insert(EconomicEvent).values(**values)
            stmt = stmt.on_conflict_do_update(
                index_elements=["source", "external_id"],
                set_={k: stmt.excluded[k] for k in values if k not in ("source", "external_id")},
            )
            await self.session.execute(stmt)

    async def _upsert_earnings(
        self, events: list[EarningsEventRecord], ticker_ids: dict[str, int], retrieved: datetime
    ) -> None:
        for ev in events:
            values = {
                **ev.model_dump(),
                "symbol_id": ticker_ids.get(ev.ticker),
                "retrieved_at": retrieved,
            }
            stmt = insert(EarningsEvent).values(**values)
            keys = ("source", "ticker", "report_date")
            stmt = stmt.on_conflict_do_update(
                index_elements=list(keys),
                set_={k: stmt.excluded[k] for k in values if k not in keys},
            )
            await self.session.execute(stmt)

    async def economic_events(
        self,
        *,
        start: datetime | None,
        end: datetime | None,
        currency: str | None,
        impact: ImpactLevel | None,
        limit: int,
        offset: int,
    ) -> tuple[list[EconomicEvent], int]:
        stmt = select(EconomicEvent)
        if start is not None:
            stmt = stmt.where(EconomicEvent.scheduled_at >= start)
        if end is not None:
            stmt = stmt.where(EconomicEvent.scheduled_at <= end)
        if currency:
            stmt = stmt.where(EconomicEvent.currency == currency.upper())
        if impact is not None:
            stmt = stmt.where(EconomicEvent.impact == impact)
        total = await self.session.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = await self.session.scalars(
            stmt.order_by(EconomicEvent.scheduled_at, EconomicEvent.id).limit(limit).offset(offset)
        )
        return list(rows), int(total or 0)

    async def earnings_events(
        self,
        *,
        ticker: str | None,
        start: datetime | None,
        end: datetime | None,
        limit: int,
        offset: int,
    ) -> tuple[list[EarningsEvent], int]:
        stmt = select(EarningsEvent)
        if ticker:
            stmt = stmt.where(EarningsEvent.ticker == ticker.upper())
        if start is not None:
            stmt = stmt.where(EarningsEvent.scheduled_at >= start)
        if end is not None:
            stmt = stmt.where(EarningsEvent.scheduled_at <= end)
        total = await self.session.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = await self.session.scalars(
            stmt.order_by(EarningsEvent.scheduled_at, EarningsEvent.id).limit(limit).offset(offset)
        )
        return list(rows), int(total or 0)
