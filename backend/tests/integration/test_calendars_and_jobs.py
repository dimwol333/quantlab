from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import UniverseEntry, YamlConfig, get_settings
from app.core.enums import (
    AgentRunStatus,
    AssetClass,
    EarningsHour,
    ImpactLevel,
    JobStatus,
    Timeframe,
)
from app.models import AgentRun, EarningsEvent, EconomicEvent, Symbol
from app.providers.base import EarningsEventRecord, OHLCVBatch, ProviderRequestError
from app.providers.registry import ProviderRegistry
from app.services import jobs as jobs_svc
from app.services.calendars import CalendarService
from app.services.job_runner import JobContext, execute_job
from app.services.symbols import sync_universe
from tests.fakes import FakeEarnings, FakeEcon, FakeFx, FakeStock, econ_event, make_bars

AS_OF = datetime(2024, 1, 20, tzinfo=UTC)


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


async def _universe(session: AsyncSession) -> None:
    await sync_universe(
        session,
        [
            UniverseEntry(ticker="EUR_USD", asset_class=AssetClass.FX),
            UniverseEntry(ticker="ACME", asset_class=AssetClass.STOCK),
        ],
    )
    await session.commit()


def _earnings(ticker: str, day: date) -> EarningsEventRecord:
    return EarningsEventRecord(
        source="fake_earnings",
        ticker=ticker,
        report_date=day,
        hour=EarningsHour.AMC,
        scheduled_at=datetime(day.year, day.month, day.day, 21, 30, tzinfo=UTC),
    )


async def test_calendar_refresh_falls_back_and_upserts(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await _universe(session)
    FakeEcon.events = [
        econ_event(utc(2024, 1, 25, 13, 30)),
        econ_event(utc(2024, 1, 26, 15), "PMI", ImpactLevel.MEDIUM),
        econ_event(utc(2024, 5, 1), "Out of window"),
    ]
    FakeEarnings.events = [
        _earnings("ACME", date(2024, 1, 30)),
        _earnings("OTHER", date(2024, 1, 30)),
    ]
    svc = CalendarService(session, registry, test_config)
    res = await svc.refresh(as_of=AS_OF)
    assert res.economic_source == "fake_econ"
    assert res.economic_events == 2
    assert res.earnings_source == "fake_earnings"
    assert res.earnings_events == 1
    assert any("fake_econ_premium" in w for w in res.warnings)
    await svc.refresh(as_of=AS_OF)  # idempotent
    assert await session.scalar(select(func.count()).select_from(EconomicEvent)) == 2
    earning = await session.scalar(select(EarningsEvent))
    acme = await session.scalar(select(Symbol).where(Symbol.ticker == "ACME"))
    assert earning is not None
    assert acme is not None
    assert earning.symbol_id == acme.id
    run = await session.get(AgentRun, res.agent_run_id)
    assert run is not None
    assert run.status is AgentRunStatus.PARTIAL
    assert run.symbol == "ALL"
    assert run.output_payload is not None
    assert run.output_payload["high_impact_events"] == 1

    rows, total = await svc.economic_events(
        start=utc(2024, 1, 1),
        end=utc(2024, 2, 1),
        currency="usd",
        impact=ImpactLevel.HIGH,
        limit=10,
        offset=0,
    )
    assert total == 1
    assert rows[0].event_name == "CPI"
    erows, etotal = await svc.earnings_events(
        ticker="acme", start=utc(2024, 1, 1), end=utc(2024, 2, 1), limit=10, offset=0
    )
    assert etotal == 1
    assert erows[0].ticker == "ACME"


async def test_calendar_refresh_with_no_providers(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    cfg = test_config.model_copy(
        update={
            "providers": test_config.providers.model_copy(
                update={"economic_calendar": [], "earnings_calendar": []}
            )
        }
    )
    res = await CalendarService(
        session, ProviderRegistry(registry.settings, cfg, registry.http), cfg
    ).refresh(as_of=AS_OF)
    assert res.economic_source is None
    assert res.earnings_source is None
    assert len(res.warnings) == 2


# ----------------------------------------------------------------- job runner


def _ctx(
    sm: async_sessionmaker[AsyncSession], registry: ProviderRegistry, cfg: YamlConfig
) -> JobContext:
    return JobContext(sm, get_settings(), cfg, registry, clock=lambda: AS_OF)


async def _job(
    sm: async_sessionmaker[AsyncSession], job_type: str, params: dict[str, object]
) -> uuid.UUID:
    async with sm() as s:
        job = await jobs_svc.create_job(s, job_type, params, created_by="test")
        await s.commit()
        return job.id


async def test_execute_ingest_job(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
) -> None:
    async with sessionmaker() as s:
        await _universe(s)
    FakeFx.batches[("EUR_USD", Timeframe.H1)] = OHLCVBatch(
        bars=make_bars(AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 5))
    )
    job_id = await _job(
        sessionmaker,
        "ohlcv_ingest",
        {
            "symbol": "EUR_USD",
            "timeframe": "1h",
            "start": "2024-01-08T00:00:00+00:00",
            "end": "2024-01-08T05:00:00+00:00",
        },
    )
    job = await execute_job(_ctx(sessionmaker, registry, test_config), job_id)
    assert job.status is JobStatus.SUCCEEDED
    assert job.result is not None
    assert job.result["bars_written"] == 6
    assert job.started_at
    assert job.finished_at
    async with sessionmaker() as s:
        run = await s.scalar(select(AgentRun).where(AgentRun.job_id == job_id))
        assert run is not None


async def test_execute_job_failure_is_recorded(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
) -> None:
    async with sessionmaker() as s:
        await _universe(s)
    job_id = await _job(sessionmaker, "ohlcv_ingest", {"symbol": "NOPE", "timeframe": "1d"})
    job = await execute_job(_ctx(sessionmaker, registry, test_config), job_id)
    assert job.status is JobStatus.FAILED
    assert "SymbolNotFoundError" in (job.error or "")
    with pytest.raises(LookupError):
        await execute_job(_ctx(sessionmaker, registry, test_config), uuid.uuid4())
    async with sessionmaker() as s:
        with pytest.raises(ValueError, match="unknown job type"):
            await jobs_svc.create_job(s, "bogus", {}, created_by="t")


async def test_update_all_gap_scan_universe_and_calendars(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
) -> None:
    async with sessionmaker() as s:
        await _universe(s)
    FakeFx.batches[("EUR_USD", Timeframe.D1)] = OHLCVBatch(
        bars=make_bars(AssetClass.FX, Timeframe.D1, utc(2024, 1, 7), utc(2024, 1, 12))
    )
    FakeStock.errors["ACME"] = ProviderRequestError("down")
    ctx = _ctx(sessionmaker, registry, test_config)
    job = await execute_job(
        ctx, await _job(sessionmaker, "ohlcv_update_all", {"timeframes": ["1d"]})
    )
    assert job.status is JobStatus.SUCCEEDED
    assert job.result is not None
    assert [r["symbol"] for r in job.result["ingested"]] == ["EUR_USD"]
    assert job.result["errors"][0]["symbol"] == "ACME"

    scan = await execute_job(ctx, await _job(sessionmaker, "gap_scan", {}))
    assert scan.status is JobStatus.SUCCEEDED
    assert scan.result == {"series": [{"symbol": "EUR_USD", "timeframe": "1d", "open_gaps": 0}]}

    cal = await execute_job(ctx, await _job(sessionmaker, "calendars_refresh", {}))
    assert cal.status is JobStatus.SUCCEEDED

    # every unit failing -> FAILED; a timeframe with no provider is reported
    FakeFx.errors["EUR_USD"] = ProviderRequestError("down")
    no_4h = test_config.model_copy(
        update={
            "providers": test_config.providers.model_copy(
                update={
                    "ohlcv": {AssetClass.FX: ["fake_fx_daily"], AssetClass.STOCK: ["fake_stock"]}
                }
            )
        }
    )
    ctx2 = _ctx(sessionmaker, ProviderRegistry(registry.settings, no_4h, registry.http), no_4h)
    failed = await execute_job(
        ctx2, await _job(sessionmaker, "ohlcv_update_all", {"timeframes": ["4h"]})
    )
    assert failed.status is JobStatus.FAILED
    assert failed.result is not None
    errors = {e["symbol"]: e["error"] for e in failed.result["errors"]}
    assert errors["EUR_USD"] == "no provider"

    cfg_empty = test_config.model_copy(
        update={
            "providers": test_config.providers.model_copy(
                update={"economic_calendar": [], "earnings_calendar": []}
            )
        }
    )
    ctx3 = _ctx(
        sessionmaker, ProviderRegistry(registry.settings, cfg_empty, registry.http), cfg_empty
    )
    cal_failed = await execute_job(ctx3, await _job(sessionmaker, "calendars_refresh", {}))
    assert cal_failed.status is JobStatus.FAILED

    uni = await execute_job(ctx, await _job(sessionmaker, "universe_sync", {}))
    assert uni.result == {"symbols": len(test_config.universe.symbols)}


async def test_list_jobs_filters(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    await _job(sessionmaker, "gap_scan", {})
    await _job(sessionmaker, "universe_sync", {})
    async with sessionmaker() as s:
        rows, total = await jobs_svc.list_jobs(
            s, job_type="gap_scan", status=JobStatus.PENDING, limit=10, offset=0
        )
    assert total == 1
    assert rows[0].job_type == "gap_scan"
