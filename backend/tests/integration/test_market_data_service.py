from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import UniverseEntry, YamlConfig
from app.core.enums import AgentRunStatus, AssetClass, CorporateActionType, Timeframe
from app.models import OHLCV, AgentRun, CorporateAction, DataGap
from app.providers.base import (
    CorporateActionRecord,
    OHLCVBatch,
    ProviderRequestError,
    ProviderUnavailableError,
)
from app.providers.registry import ProviderRegistry
from app.services.market_data import MarketDataService
from app.services.symbols import SymbolNotFoundError, sync_universe
from tests.fakes import FakeFx, FakeFxDaily, FakeStock, make_bars

AS_OF = datetime(2024, 1, 20, tzinfo=UTC)


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


@pytest.fixture
async def svc(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> MarketDataService:
    await sync_universe(
        session,
        [
            UniverseEntry(ticker="EUR_USD", asset_class=AssetClass.FX),
            UniverseEntry(
                ticker="ACME", asset_class=AssetClass.STOCK, sector="Tech", currency="USD"
            ),
        ],
    )
    await session.commit()
    return MarketDataService(session, registry, test_config)


async def _count(session: AsyncSession, model: type, **where: object) -> int:
    stmt = select(func.count()).select_from(model)
    for k, v in where.items():
        stmt = stmt.where(getattr(model, k) == v)
    return int(await session.scalar(stmt) or 0)


async def test_backfill_writes_bars_and_is_idempotent(
    svc: MarketDataService, session: AsyncSession
) -> None:
    FakeFx.batches[("EUR_USD", Timeframe.H1)] = OHLCVBatch(
        bars=make_bars(AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 9, 23))
    )
    res = await svc.ingest(
        "EUR_USD", Timeframe.H1, as_of=AS_OF, start=utc(2024, 1, 8), end=utc(2024, 1, 9, 23)
    )
    assert res.bars_written == 48
    assert res.source == "fake_fx"
    assert res.open_gaps_in_window == 0
    again = await svc.ingest(
        "EUR_USD", Timeframe.H1, as_of=AS_OF, start=utc(2024, 1, 8), end=utc(2024, 1, 9, 23)
    )
    assert again.bars_written == 48
    assert await _count(session, OHLCV) == 48
    run = await session.get(AgentRun, res.agent_run_id)
    assert run is not None
    assert run.status is AgentRunStatus.SUCCESS
    assert run.output_payload is not None
    assert run.output_payload["bars_accepted"] == 48
    assert run.input_payload["snapshot"]["raw_bar_count"] == 48
    assert len(run.input_hash) == 64
    assert run.output_hash is not None
    row = await session.scalar(select(OHLCV).limit(1))
    assert row is not None
    assert row.volume_type.value == "TICK"
    assert row.adj_close is None


async def test_incremental_window_uses_last_bar_and_overlap(svc: MarketDataService) -> None:
    bars = make_bars(AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 9, 23))
    FakeFx.batches[("EUR_USD", Timeframe.H1)] = OHLCVBatch(bars=bars[:24])
    await svc.ingest(
        "EUR_USD", Timeframe.H1, as_of=AS_OF, start=utc(2024, 1, 8), end=utc(2024, 1, 8, 23)
    )
    FakeFx.batches[("EUR_USD", Timeframe.H1)] = OHLCVBatch(bars=bars)
    res = await svc.ingest("EUR_USD", Timeframe.H1, as_of=utc(2024, 1, 10))
    assert res.window_start == utc(2024, 1, 8, 20)  # last bar 23:00 minus 3 overlap bars
    assert res.window_end == utc(2024, 1, 10)
    assert FakeFx.calls[-1][2] == utc(2024, 1, 8, 20)


async def test_first_backfill_uses_configured_lookback(
    svc: MarketDataService, test_config: YamlConfig
) -> None:
    res = await svc.ingest("EUR_USD", Timeframe.D1, as_of=AS_OF)
    days = test_config.market_data.backfill_lookback_days[AssetClass.FX][Timeframe.D1]
    assert (res.window_end - res.window_start).days == days
    assert res.bars_written == 0


async def test_gaps_recorded_then_resolved(svc: MarketDataService, session: AsyncSession) -> None:
    bars = make_bars(AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 23))
    FakeFx.batches[("EUR_USD", Timeframe.H1)] = OHLCVBatch(bars=bars[:5] + bars[8:])
    res = await svc.ingest(
        "EUR_USD", Timeframe.H1, as_of=AS_OF, start=utc(2024, 1, 8), end=utc(2024, 1, 8, 23)
    )
    assert res.open_gaps_in_window == 1
    gap = await session.scalar(select(DataGap))
    assert gap is not None
    assert gap.missing_bars == 3
    assert gap.gap_start == utc(2024, 1, 8, 5)
    # bars never forward-filled
    assert await _count(session, OHLCV) == 21
    FakeFx.batches[("EUR_USD", Timeframe.H1)] = OHLCVBatch(bars=bars)
    res2 = await svc.ingest(
        "EUR_USD", Timeframe.H1, as_of=AS_OF, start=utc(2024, 1, 8), end=utc(2024, 1, 8, 23)
    )
    assert res2.open_gaps_in_window == 0
    await session.refresh(gap)
    assert gap.resolved_at is not None


async def test_rejected_bars_mark_run_partial(
    svc: MarketDataService, session: AsyncSession
) -> None:
    bars = make_bars(AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 3))
    bars[1] = bars[1].model_copy(update={"low": Decimal("1000")})
    FakeFx.batches[("EUR_USD", Timeframe.H1)] = OHLCVBatch(bars=bars, warnings=["provider says hi"])
    res = await svc.ingest(
        "EUR_USD", Timeframe.H1, as_of=AS_OF, start=utc(2024, 1, 8), end=utc(2024, 1, 8, 3)
    )
    assert res.bars_rejected == 1
    assert "provider says hi" in res.warnings
    run = await session.get(AgentRun, res.agent_run_id)
    assert run is not None
    assert run.status is AgentRunStatus.PARTIAL


async def test_provider_fallback_and_source_lock(
    svc: MarketDataService, session: AsyncSession
) -> None:
    FakeFx.errors["EUR_USD"] = ProviderUnavailableError("no access")
    FakeFxDaily.batches[("EUR_USD", Timeframe.D1)] = OHLCVBatch(
        bars=make_bars(
            AssetClass.FX,
            Timeframe.D1,
            utc(2024, 1, 8),
            utc(2024, 1, 12),
            alignment=FakeFxDaily.fx_daily_alignment,
        )
    )
    res = await svc.ingest(
        "EUR_USD", Timeframe.D1, as_of=AS_OF, start=utc(2024, 1, 8), end=utc(2024, 1, 12, 23)
    )
    assert res.source == "fake_fx_daily"
    assert res.bars_written == 5
    assert any("fake_fx unavailable" in w for w in res.warnings)
    # The series is now locked to fake_fx_daily even when fake_fx recovers.
    del FakeFx.errors["EUR_USD"]
    res2 = await svc.ingest("EUR_USD", Timeframe.D1, as_of=AS_OF)
    assert res2.source == "fake_fx_daily"


async def test_refuses_to_mix_sources(
    svc: MarketDataService,
    registry: ProviderRegistry,
    test_config: YamlConfig,
    session: AsyncSession,
) -> None:
    FakeFxDaily.batches[("EUR_USD", Timeframe.D1)] = OHLCVBatch(
        bars=make_bars(
            AssetClass.FX,
            Timeframe.D1,
            utc(2024, 1, 8),
            utc(2024, 1, 9),
            alignment=FakeFxDaily.fx_daily_alignment,
        )
    )
    FakeFx.errors["EUR_USD"] = ProviderUnavailableError("down")
    await svc.ingest(
        "EUR_USD", Timeframe.D1, as_of=AS_OF, start=utc(2024, 1, 8), end=utc(2024, 1, 9)
    )
    only_primary = test_config.model_copy(
        update={
            "providers": test_config.providers.model_copy(
                update={"ohlcv": {AssetClass.FX: ["fake_fx"], AssetClass.STOCK: ["fake_stock"]}}
            )
        }
    )
    restricted = MarketDataService(
        session, ProviderRegistry(registry.settings, only_primary, registry.http), only_primary
    )
    with pytest.raises(ProviderUnavailableError, match="refusing to mix"):
        await restricted.ingest("EUR_USD", Timeframe.D1, as_of=AS_OF)


async def test_all_providers_fail_records_failed_run(
    svc: MarketDataService, session: AsyncSession
) -> None:
    FakeStock.errors["ACME"] = ProviderRequestError("boom")
    with pytest.raises(ProviderUnavailableError, match="boom"):
        await svc.ingest("ACME", Timeframe.D1, as_of=AS_OF, start=utc(2024, 1, 8))
    run = await session.scalar(select(AgentRun))
    assert run is not None
    assert run.status is AgentRunStatus.FAILED
    assert "boom" in (run.error or "")


async def test_no_provider_and_unknown_symbol_and_bad_window(svc: MarketDataService) -> None:
    providers = svc.config.providers.model_copy(
        update={"ohlcv": {AssetClass.FX: [], AssetClass.STOCK: []}}
    )
    empty = svc.config.model_copy(update={"providers": providers})
    no_providers = MarketDataService(
        svc.session, ProviderRegistry(svc.registry.settings, empty, svc.registry.http), empty
    )
    with pytest.raises(ProviderUnavailableError, match="no enabled"):
        await no_providers.ingest("EUR_USD", Timeframe.H4, as_of=AS_OF)
    with pytest.raises(SymbolNotFoundError):
        await svc.ingest("NOPE", Timeframe.D1, as_of=AS_OF)
    with pytest.raises(ValueError, match="before end"):
        await svc.ingest(
            "EUR_USD", Timeframe.D1, as_of=AS_OF, start=utc(2024, 1, 19), end=utc(2024, 1, 10)
        )


async def test_new_corporate_action_triggers_adjusted_refresh(
    svc: MarketDataService, session: AsyncSession
) -> None:
    bars = make_bars(
        AssetClass.STOCK, Timeframe.D1, utc(2024, 1, 2), utc(2024, 1, 12, 23), adjusted=True
    )
    FakeStock.batches[("ACME", Timeframe.D1)] = OHLCVBatch(bars=bars)
    await svc.ingest(
        "ACME", Timeframe.D1, as_of=AS_OF, start=utc(2024, 1, 2), end=utc(2024, 1, 12, 23)
    )
    split = CorporateActionRecord(
        ex_date=utc(2024, 1, 16, 5), action_type=CorporateActionType.SPLIT, value=Decimal(2)
    )
    more = make_bars(
        AssetClass.STOCK, Timeframe.D1, utc(2024, 1, 2), utc(2024, 1, 19), adjusted=True
    )
    FakeStock.batches[("ACME", Timeframe.D1)] = OHLCVBatch(bars=more, corporate_actions=[split])
    res = await svc.ingest("ACME", Timeframe.D1, as_of=AS_OF)
    assert res.new_corporate_actions == 1
    assert res.adjustment_refresh is True
    assert FakeStock.calls[-1][2] == utc(2024, 1, 2, 14, 30)  # refetched from the first stored bar
    assert await _count(session, CorporateAction, action_type=CorporateActionType.SPLIT) == 1
    # re-ingesting the same action is not "new"
    res2 = await svc.ingest("ACME", Timeframe.D1, as_of=AS_OF)
    assert res2.new_corporate_actions == 0
    assert not res2.adjustment_refresh


async def test_queries_bars_series_and_scan(svc: MarketDataService, session: AsyncSession) -> None:
    bars = make_bars(
        AssetClass.STOCK, Timeframe.D1, utc(2024, 1, 2), utc(2024, 1, 12, 23), adjusted=True
    )
    FakeStock.batches[("ACME", Timeframe.D1)] = OHLCVBatch(bars=bars[:3] + bars[4:])
    await svc.ingest(
        "ACME", Timeframe.D1, as_of=AS_OF, start=utc(2024, 1, 2), end=utc(2024, 1, 12, 23)
    )
    raw, total = await svc.list_bars(
        "ACME", Timeframe.D1, start=None, end=None, adjusted=False, limit=2, offset=1
    )
    assert total == 8
    assert len(raw) == 2
    assert not raw[0].adjusted
    adj, _ = await svc.list_bars(
        "ACME",
        Timeframe.D1,
        start=utc(2024, 1, 3),
        end=utc(2024, 1, 5),
        adjusted=True,
        limit=10,
        offset=0,
    )
    assert all(b.adjusted for b in adj)
    assert adj[0].close == bars[1].adj_close
    series = await svc.series()
    assert len(series) == 1
    assert series[0].bar_count == 8
    assert series[0].open_gaps == 1
    # Simulate the gap row being lost, then a full scan finds it again.
    await session.execute(DataGap.__table__.delete())
    await session.commit()
    assert await svc.scan_gaps("ACME", Timeframe.D1, as_of=AS_OF) == 1
    assert await svc.scan_gaps("EUR_USD", Timeframe.D1, as_of=AS_OF) == 0  # no data
    fx_bars, _ = await svc.list_bars(
        "EUR_USD", Timeframe.D1, start=None, end=None, adjusted=True, limit=5, offset=0
    )
    assert fx_bars == []
