from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.technical.agent import InsufficientDataError
from app.core.config import UniverseEntry, YamlConfig, get_settings
from app.core.enums import AgentRunStatus, AssetClass, Bias, JobStatus, Timeframe
from app.core.timeutil import end_of_day_new_york
from app.models import AgentRun, Fundamental, IndicatorValues, MacroObservation, Symbol
from app.providers.base import (
    FundamentalFactRecord,
    MacroObservationRecord,
    OHLCVBatch,
    ProviderUnavailableError,
)
from app.providers.registry import ProviderRegistry
from app.services import jobs as jobs_svc
from app.services.analysis import AnalysisService, NoDataError
from app.services.fundamentals_ingest import FundamentalsIngestService
from app.services.job_runner import JobContext, execute_job
from app.services.market_data import MarketDataService
from app.services.symbols import sync_universe
from tests.conftest import RecordingDispatcher
from tests.fakes import FakeFundamentals, FakeFx, FakeMacro, FakeStock, make_bars

AS_OF = datetime(2024, 6, 1, tzinfo=UTC)


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


async def seed(session: AsyncSession, registry: ProviderRegistry, cfg: YamlConfig) -> None:
    await sync_universe(
        session,
        [
            UniverseEntry(ticker="EUR_USD", asset_class=AssetClass.FX),
            UniverseEntry(ticker="ACME", asset_class=AssetClass.STOCK, currency="USD"),
        ],
    )
    await session.commit()
    FakeFx.batches[("EUR_USD", Timeframe.D1)] = OHLCVBatch(
        bars=make_bars(
            AssetClass.FX, Timeframe.D1, utc(2023, 1, 1), utc(2024, 6, 1), base="1.05", step="0.05"
        )
    )
    FakeStock.batches[("ACME", Timeframe.D1)] = OHLCVBatch(
        bars=make_bars(
            AssetClass.STOCK,
            Timeframe.D1,
            utc(2023, 1, 1),
            utc(2024, 6, 1),
            adjusted=True,
            step="0.2",
        )
    )
    md = MarketDataService(session, registry, cfg)
    await md.ingest("EUR_USD", Timeframe.D1, as_of=AS_OF, start=utc(2023, 1, 1))
    await md.ingest("ACME", Timeframe.D1, as_of=AS_OF, start=utc(2023, 1, 1))


def facts(ticker: str = "ACME") -> list[FundamentalFactRecord]:
    out = []
    for t in range(2018, 2024):
        filed = end_of_day_new_york(date(t + 1, 2, 15))
        for y in (t, t - 1):
            rev = Decimal(100) * Decimal("1.1") ** (y - 2017)
            for concept, val, start in (
                ("us-gaap:Revenues", rev, date(y, 1, 1)),
                ("us-gaap:NetIncomeLoss", rev / 10, date(y, 1, 1)),
                ("us-gaap:StockholdersEquity", Decimal(50 + y - 2017), None),
            ):
                out.append(
                    FundamentalFactRecord(
                        concept=concept,
                        unit="USD",
                        period_start=start,
                        period_end=date(y, 12, 31),
                        fiscal_year=t,
                        fiscal_period="FY",
                        form="10-K",
                        value=val,
                        accession=f"acc-{t}",
                        published_at=filed,
                    )
                )
    return out


async def test_technical_run_persists_output_and_indicators(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed(session, registry, test_config)
    svc = AnalysisService(session, registry, test_config)
    run, out = await svc.run_technical("EUR_USD", Timeframe.D1, AS_OF)
    assert out.bars_used >= test_config.technical.min_bars
    assert out.trend.value == "UPTREND"
    assert out.technical_bias is Bias.BULLISH
    stored = await session.get(AgentRun, run.id)
    assert stored is not None
    assert stored.status is AgentRunStatus.SUCCESS
    assert stored.input_payload["input"]["market_data_run_id"] is not None
    assert stored.input_payload["snapshot"]["adjusted"] is False
    n = await session.scalar(select(func.count()).select_from(IndicatorValues))
    assert n == out.bars_used
    rows, total = await svc.indicator_rows("EUR_USD", Timeframe.D1, None, None, 5, 0)
    assert total == out.bars_used
    assert rows[0].values["sma_20"] is None
    assert rows[-1].values["sma_20"] is None  # warm-up still in the first 5 rows
    # rerun is idempotent for the indicators table and deterministic for the output
    run2, out2 = await svc.run_technical("EUR_USD", Timeframe.D1, AS_OF)
    assert out2.model_dump() == out.model_dump()
    assert run2.id != run.id
    assert stored.output_hash == (await session.get(AgentRun, run2.id)).output_hash  # type: ignore[union-attr]
    latest = await svc.latest_run("technical", "eur_usd", Timeframe.D1)
    assert latest is not None
    assert latest.id == run2.id


async def test_technical_point_in_time(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed(session, registry, test_config)
    svc = AnalysisService(session, registry, test_config)
    # ACME daily bar of 2024-05-31 opens 13:30 UTC and closes 20:00 UTC
    _, before_close = await svc.run_technical("ACME", Timeframe.D1, utc(2024, 5, 31, 19))
    _, after_close = await svc.run_technical("ACME", Timeframe.D1, utc(2024, 5, 31, 20, 1))
    assert before_close.last_bar_ts == utc(2024, 5, 30, 13, 30)
    assert after_close.last_bar_ts == utc(2024, 5, 31, 13, 30)
    assert after_close.volume_analysis is not None
    assert (
        await session.scalar(
            select(func.count())
            .select_from(IndicatorValues)
            .where(IndicatorValues.adjusted.is_(True))
        )
    ) > 0


async def test_technical_failures_are_recorded(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed(session, registry, test_config)
    svc = AnalysisService(session, registry, test_config)
    with pytest.raises(InsufficientDataError):
        await svc.run_technical("EUR_USD", Timeframe.D1, utc(2023, 6, 1))
    with pytest.raises(NoDataError):
        await svc.run_technical("EUR_USD", Timeframe.H1, AS_OF)
    failed = (
        await session.scalars(select(AgentRun).where(AgentRun.status == AgentRunStatus.FAILED))
    ).all()
    assert len(failed) == 2
    assert all(r.agent_name == "technical" for r in failed)


async def test_fundamentals_ingest_and_stock_analysis(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed(session, registry, test_config)
    FakeFundamentals.facts["ACME"] = facts()
    ingest = FundamentalsIngestService(session, registry, test_config)
    res = await ingest.refresh_company("ACME")
    assert res.facts_new == res.facts_received == len(facts())
    assert res.cik == "0000000001"
    again = await ingest.refresh_company("ACME")
    assert again.facts_new == 0
    sym = await session.scalar(select(Symbol).where(Symbol.ticker == "ACME"))
    assert sym is not None
    assert sym.cik == "0000000001"
    with pytest.raises(ValueError, match="not a stock"):
        await ingest.refresh_company("EUR_USD")

    svc = AnalysisService(session, registry, test_config)
    run, out = await svc.run_fundamental("ACME", AS_OF)
    assert out.fiscal_period_end == date(2023, 12, 31)
    assert out.metrics["revenue_growth_yoy"] == pytest.approx(0.1)
    assert run.input_payload["snapshot"]["facts"] == len(facts())
    _, earlier = await svc.run_fundamental("ACME", utc(2023, 1, 1))
    assert earlier.fiscal_period_end == date(2021, 12, 31)  # FY2022 10-K filed 2023-02-15


async def test_macro_ingest_and_fx_analysis(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed(session, registry, test_config)

    def rec(sid: str, d: date, v: str, pub: date) -> MacroObservationRecord:
        return MacroObservationRecord(
            series_id=sid,
            observation_date=d,
            value=Decimal(v),
            published_at=end_of_day_new_york(pub),
        )

    FakeMacro.series = {
        "DFEDTARU": [rec("DFEDTARU", date(2024, 5, 30), "5.5", date(2024, 5, 30))],
        "ECBDFR": [
            rec("ECBDFR", date(2024, 5, 30), "4.0", date(2024, 5, 30)),
            rec("ECBDFR", date(2024, 6, 12), "3.75", date(2024, 6, 13)),
        ],
    }
    res = await FundamentalsIngestService(session, registry, test_config).refresh_macro()
    assert res.series == {"DFEDTARU": 1, "ECBDFR": 2}
    assert res.rows_written == 3
    assert "CPIAUCSL" in res.errors
    assert await session.scalar(select(func.count()).select_from(MacroObservation)) == 3
    unknown = await FundamentalsIngestService(session, registry, test_config).refresh_macro(
        ["NOPE"]
    )
    assert unknown.errors == {"NOPE": "series not configured in config/macro.yaml"}

    run, out = await AnalysisService(session, registry, test_config).run_fundamental(
        "EUR_USD", AS_OF
    )
    # ECB cut published 2024-06-13 is after as_of and must not be seen
    assert out.currencies is not None
    assert out.currencies["EUR"].policy_rate == 4.0
    assert out.metrics["rate_differential"] == pytest.approx(-1.5)
    assert out.fundamental_bias is Bias.BEARISH
    assert run.input_payload["snapshot"]["ECBDFR"]["points"] == 1


async def test_no_providers(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed(session, registry, test_config)
    cfg = test_config.model_copy(
        update={
            "providers": test_config.providers.model_copy(update={"fundamentals": [], "macro": []})
        }
    )
    reg = ProviderRegistry(registry.settings, cfg, registry.http)
    with pytest.raises(ProviderUnavailableError):
        await FundamentalsIngestService(session, reg, cfg).refresh_company("ACME")
    with pytest.raises(ProviderUnavailableError):
        await FundamentalsIngestService(session, reg, cfg).refresh_macro()


async def test_jobs(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
) -> None:
    async with sessionmaker() as s:
        await seed(s, registry, test_config)
    FakeFundamentals.facts["ACME"] = facts()
    ctx = JobContext(sessionmaker, get_settings(), test_config, registry, clock=lambda: AS_OF)

    async def job(job_type: str, params: dict[str, object]) -> uuid.UUID:
        async with sessionmaker() as s:
            j = await jobs_svc.create_job(s, job_type, params, created_by="t")
            await s.commit()
            return j.id

    done = await execute_job(ctx, await job("fundamentals_refresh", {}))
    assert done.status is JobStatus.SUCCEEDED
    assert done.result is not None
    assert done.result["refreshed"][0]["symbol"] == "ACME"
    bad = await execute_job(ctx, await job("fundamentals_refresh", {"symbols": ["NOPE"]}))
    assert bad.status is JobStatus.FAILED
    macro = await execute_job(ctx, await job("macro_refresh", {}))
    assert macro.status is JobStatus.FAILED  # no fake series configured -> every series failed


async def test_analysis_api(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    session: AsyncSession,
    dispatcher: RecordingDispatcher,
) -> None:
    from app.core.config import get_yaml_config
    from tests.fakes import fake_config

    cfg = fake_config(get_yaml_config())
    reg = ProviderRegistry(get_settings(), cfg, client.app.state.registry.http)  # type: ignore[attr-defined]
    await seed(session, reg, cfg)
    FakeFundamentals.facts["ACME"] = facts()
    await FundamentalsIngestService(session, reg, cfg).refresh_company("ACME")
    h = auth_headers
    as_of = "2024-06-01T00:00:00Z"

    r = await client.post(
        "/api/v1/analysis/technical",
        headers=h,
        json={"symbol": "EUR_USD", "timeframe": "1d", "as_of": as_of},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["output"]["technical_bias"] in ("BULLISH", "BEARISH", "NEUTRAL")
    assert isinstance(body["output"]["last_close"], str)
    latest = await client.get(
        "/api/v1/analysis/technical/latest",
        headers=h,
        params={"symbol": "EUR_USD", "timeframe": "1d"},
    )
    assert latest.json()["agent_run_id"] == body["agent_run_id"]
    assert (
        await client.get(
            "/api/v1/analysis/technical/latest",
            headers=h,
            params={"symbol": "ACME", "timeframe": "1h"},
        )
    ).status_code == 404
    short = await client.post(
        "/api/v1/analysis/technical", headers=h, json={"symbol": "EUR_USD", "timeframe": "1h"}
    )
    assert short.status_code == 422
    future = await client.post(
        "/api/v1/analysis/technical",
        headers=h,
        json={"symbol": "EUR_USD", "timeframe": "1d", "as_of": "2999-01-01T00:00:00Z"},
    )
    assert future.status_code == 422
    naive = await client.post(
        "/api/v1/analysis/technical",
        headers=h,
        json={"symbol": "EUR_USD", "timeframe": "1d", "as_of": "2024-01-01T00:00:00"},
    )
    assert naive.status_code == 422
    ind = await client.get(
        "/api/v1/analysis/indicators",
        headers=h,
        params={
            "symbol": "EUR_USD",
            "timeframe": "1d",
            "limit": 2,
            "offset": 300,
            "start": "2023-01-01T00:00:00Z",
            "end": "2025-01-01T00:00:00Z",
        },
    )
    assert ind.json()["total"] > 300
    assert ind.json()["items"][0]["values"]["sma_20"] is not None

    f = await client.post(
        "/api/v1/analysis/fundamental", headers=h, json={"symbol": "ACME", "as_of": as_of}
    )
    assert f.status_code == 200
    assert f.json()["output"]["fiscal_period_end"] == "2023-12-31"
    fl = await client.get(
        "/api/v1/analysis/fundamental/latest", headers=h, params={"symbol": "ACME"}
    )
    assert fl.json()["agent_run_id"] == f.json()["agent_run_id"]
    assert (
        await client.get(
            "/api/v1/analysis/fundamental/latest", headers=h, params={"symbol": "EUR_USD"}
        )
    ).status_code == 404
    facts_page = await client.get(
        "/api/v1/analysis/fundamentals",
        headers=h,
        params={"symbol": "ACME", "concept": "us-gaap:Revenues", "as_of": "2020-03-01T00:00:00Z"},
    )
    assert facts_page.json()["total"] == 4  # filings for FY2018 and FY2019, 2 periods each
    session.add(
        MacroObservation(
            source="fake_macro",
            series_id="X",
            observation_date=date(2024, 1, 1),
            value=Decimal("1.5"),
            published_at=utc(2024, 2, 1),
        )
    )
    session.add(
        MacroObservation(
            source="fake_macro",
            series_id="X",
            observation_date=date(2024, 1, 1),
            value=Decimal("1.7"),
            published_at=utc(2024, 3, 1),
        )
    )
    await session.commit()
    m = await client.get(
        "/api/v1/analysis/macro",
        headers=h,
        params={"series_id": "X", "as_of": "2024-02-15T00:00:00Z"},
    )
    assert m.json() == [{"observation_date": "2024-01-01", "value": 1.5}]
    assert (
        await client.get("/api/v1/analysis/macro", headers=h, params={"series_id": "X"})
    ).json()[0]["value"] == 1.7

    j1 = await client.post(
        "/api/v1/analysis/fundamentals/refresh", headers=h, json={"symbols": ["acme"]}
    )
    j2 = await client.post("/api/v1/analysis/macro/refresh", headers=h)
    assert j1.status_code == j2.status_code == 202
    assert len(dispatcher.dispatched) == 2
    job = (await client.get(f"/api/v1/jobs/{j1.json()['job_id']}", headers=h)).json()
    assert job["params"] == {"symbols": ["ACME"]}
    assert (await session.scalar(select(func.count()).select_from(Fundamental))) > 0
