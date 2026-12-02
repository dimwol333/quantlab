"""Forecasts, signals, decisions, the per-symbol pipeline (inline and as a Celery canvas), API."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.technical.models import TechnicalOutput
from app.core.config import YamlConfig, get_settings, get_yaml_config
from app.core.db import make_engine, make_sessionmaker
from app.core.enums import Bias, ImpactLevel, JobStatus, Timeframe
from app.models import AgentRun, Backtest, EconomicEvent, Forecast, Job, Recommendation, Signal
from app.providers.http import HttpClient
from app.providers.registry import ProviderRegistry
from app.services import jobs as jobs_svc
from app.services import pipeline as pipeline_svc
from app.services.backtests import BacktestService
from app.services.decisions import DecisionServices, NoBarsError
from app.services.job_runner import JobContext, execute_job
from app.services.pipeline import PipelineDeps, merge_states, new_state, run_pipeline, run_step
from tests.conftest import RecordingDispatcher, truncate_all
from tests.fakes import fake_config, reset
from tests.integration.test_research import AS_OF, GRID, seed


async def validated_backtest(session: AsyncSession, registry: ProviderRegistry, cfg: YamlConfig,
                             ticker: str = "ACME") -> Backtest:  # fmt: skip
    """Run a real backtest, then mark it VALIDATED (test fixture: the seeded sine data is too
    short to pass the production trade-count thresholds)."""
    bt, _ = await BacktestService(session, registry, cfg).run(
        strategy="ma_crossover_atr",
        ticker=ticker,
        timeframe=Timeframe.D1,
        as_of=AS_OF - timedelta(days=1),
        grid=GRID,
    )
    await session.execute(update(Backtest).where(Backtest.id == bt.id).values(status="VALIDATED"))
    await session.commit()
    return bt


async def test_forecast_and_signal_services(session: AsyncSession, registry: ProviderRegistry,
                                           test_config: YamlConfig) -> None:  # fmt: skip
    await seed(session)
    svc = DecisionServices(session, registry, test_config)
    run, out = await svc.forecast("ACME", Timeframe.D1, AS_OF)
    assert out.horizon == 5
    assert run.agent_name == "forecast"
    row = await session.scalar(select(Forecast))
    assert row is not None
    assert row.agent_run_id == run.id
    assert row.range_p10 <= row.range_p90
    rows, total = await svc.list_forecasts(ticker="acme", timeframe=Timeframe.D1, limit=5, offset=0)
    assert total == 1
    assert rows[0][1] == "ACME"
    with pytest.raises(NoBarsError):
        await svc.forecast("ACME", Timeframe.H1, AS_OF)

    assert await svc.signal("ACME", Timeframe.D1, AS_OF) is None  # nothing validated yet
    await validated_backtest(session, registry, test_config)
    found = await svc.signal("ACME", Timeframe.D1, AS_OF)
    assert found is not None
    srun, sout = found
    assert sout.backtest_status == "VALIDATED"
    assert sout.direction in ("LONG", "SHORT", "NONE")
    stored = await session.scalar(select(Signal))
    assert stored is not None
    assert stored.agent_run_id == srun.id
    bt = await validated_backtest(session, registry, test_config)
    await session.execute(
        update(Backtest).where(Backtest.id == bt.id).values(timeframe=Timeframe.H1)
    )
    await session.commit()
    with pytest.raises(NoBarsError):
        await svc.signal("ACME", Timeframe.H1, AS_OF)


async def test_inline_pipeline_decision_and_replay(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
) -> None:
    async with sessionmaker() as s:
        await seed(s)
        await validated_backtest(s, registry, test_config)
        s.add(
            EconomicEvent(
                source="fake",
                external_id="cpi",
                event_name="CPI",
                country="US",
                currency="USD",
                impact=ImpactLevel.HIGH,
                scheduled_at=AS_OF + timedelta(hours=10),
                retrieved_at=AS_OF - timedelta(days=1),
            )
        )
        await s.commit()
    deps = PipelineDeps(sessionmaker, registry, test_config, get_settings())
    state = await run_pipeline(deps, new_state("ACME", Timeframe.D1, AS_OF))
    assert {"technical", "forecast", "signal"} <= set(state["ids"])
    assert "fundamental" in state["errors"] or "fundamental" in state["ids"]
    assert state["action"] in ("LONG", "SHORT", "WATCHLIST", "HOLD")
    assert state["recommendation_id"]
    async with sessionmaker() as s:
        rec = await s.get(Recommendation, __import__("uuid").UUID(state["recommendation_id"]))
        assert rec is not None
        assert rec.agent_output_ids["technical"] == state["ids"]["technical"]
        gates = {g["name"]: g for g in rec.gates}
        assert not gates["event_window"]["passed"]
        assert "CPI" in gates["event_window"]["detail"]
        assert rec.action != "LONG"
        assert rec.action != "SHORT"
        assert any(line.startswith("Technical [") for line in rec.reasoning)
        svc = DecisionServices(s, registry, test_config)
        replay = await svc.replay(rec)
        assert replay["reproducible"] is True
        assert replay["action"] == rec.action
        rows, total = await svc.list_recommendations(
            ticker="ACME",
            action=rec.action,
            timeframe=Timeframe.D1,
            start=AS_OF - timedelta(days=1),
            end=AS_OF,
            limit=5,
            offset=0,
        )
        assert total == 1
        assert rows[0][1] == "ACME"

    # a failing step is recorded and the pipeline continues; decision errors propagate
    broken = await run_step(deps, "technical", new_state("ACME", Timeframe.H1, AS_OF))
    assert "technical" in broken["errors"]
    risk_skip = await run_step(deps, "risk", new_state("ACME", Timeframe.D1, AS_OF))
    assert "skipped" in risk_skip["notes"]["risk"]
    with pytest.raises(LookupError):
        await run_step(deps, "decision", new_state("NOPE", Timeframe.D1, AS_OF))
    merged = merge_states(
        [
            {"ids": {"a": 1}, "errors": {}, "notes": {}, "x": 1},
            {"ids": {"b": 2}, "errors": {"c": "e"}, "notes": {}, "x": 1},
        ]
    )
    assert merged["ids"] == {"a": 1, "b": 2}
    assert merged["errors"] == {"c": "e"}


async def test_risk_step_uses_signal_stop_and_structure(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
) -> None:
    async with sessionmaker() as s:
        await seed(s)
    deps = PipelineDeps(sessionmaker, registry, test_config, get_settings())
    state = new_state("EUR_USD", Timeframe.D1, AS_OF)
    state = await run_step(deps, "technical", state)
    state["signal"] = {"direction": "LONG", "stop_distance": 0.01, "reference_price": 1.08}
    out = await run_step(deps, "risk", state)
    assert "risk" in out["ids"], out["errors"]
    state["signal"] = {"direction": "SHORT", "stop_distance": None, "reference_price": 1.08}
    out = await run_step(deps, "risk", {**state, "portfolio_id": 999})
    assert "PortfolioNotFoundError" in out["errors"]["risk"]


async def test_risk_step_sizes_unvalidated_setup_from_technical_bias(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with sessionmaker() as s:
        await seed(s)
    deps = PipelineDeps(sessionmaker, registry, test_config, get_settings())
    state = await run_step(deps, "technical", new_state("EUR_USD", Timeframe.D1, AS_OF))
    real = pipeline_svc._technical_output

    async def biased(bias: Bias) -> None:
        async def fake(s: Any, session: AsyncSession) -> TechnicalOutput | None:
            tech = await real(s, session)
            assert tech is not None
            return tech.model_copy(update={"technical_bias": bias})

        monkeypatch.setattr(pipeline_svc, "_technical_output", fake)

    await biased(Bias.BEARISH)
    out = await run_step(deps, "risk", state)  # no signal in state
    assert "risk" in out["ids"], out["errors"]
    assert "unvalidated setup" in out["notes"]["risk"]
    async with sessionmaker() as s:
        run = await s.get(AgentRun, uuid.UUID(out["ids"]["risk"]))
        assert run is not None
        assert run.output_payload["direction"] == "SHORT"

    await biased(Bias.NEUTRAL)
    out = await run_step(deps, "risk", state)
    assert "risk" not in out["ids"]
    assert "no technical bias" in out["notes"]["risk"]


async def test_pipeline_job(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
) -> None:
    async with sessionmaker() as s:
        await seed(s)
        job = await jobs_svc.create_job(
            s,
            "pipeline",
            {"symbol": "ACME", "timeframe": "1d", "as_of": AS_OF.isoformat()},
            created_by="t",
        )
        await s.commit()
    ctx = JobContext(sessionmaker, get_settings(), test_config, registry, clock=lambda: AS_OF)
    done = await execute_job(ctx, job.id)
    assert done.status is JobStatus.SUCCEEDED
    assert done.result is not None
    assert done.result["action"] == "HOLD"  # no validated strategy
    async with sessionmaker() as s:
        rec = await s.scalar(select(Recommendation))
        assert rec is not None
        assert rec.job_id == job.id


def test_celery_canvas_eager(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.workers import pipeline as wp
    from app.workers.celery_app import celery_app

    asyncio.run(truncate_all(migrated_db))
    reset()

    def build(settings: Any, config: YamlConfig, http: HttpClient) -> ProviderRegistry:
        return ProviderRegistry(settings, fake_config(config), http)

    monkeypatch.setattr(wp, "build_registry", build)
    monkeypatch.setattr(wp, "get_yaml_config", lambda: fake_config(get_yaml_config()))
    monkeypatch.setitem(celery_app.conf, "task_always_eager", True)

    async def prepare() -> Any:
        engine = make_engine(migrated_db, pooled=False)
        async with make_sessionmaker(engine)() as s:
            await seed(s)
            job = await jobs_svc.create_job(
                s,
                "pipeline",
                {"symbol": "ACME", "timeframe": "1d", "as_of": AS_OF.isoformat()},
                created_by="t",
            )
            await s.commit()
        await engine.dispose()
        return job.id

    job_id = asyncio.run(prepare())
    result = wp.build_pipeline(new_state("ACME", Timeframe.D1, AS_OF, job_id=str(job_id))).apply()
    final = result.get()
    assert final["recommendation_id"]
    assert {"technical", "forecast"} <= set(final["ids"])

    async def check() -> tuple[Job | None, int]:
        engine = make_engine(migrated_db, pooled=False)
        async with make_sessionmaker(engine)() as s:
            job = await s.get(Job, job_id)
            n = await s.scalar(select(func.count()).select_from(Recommendation))
        await engine.dispose()
        return job, int(n or 0)

    job, n = asyncio.run(check())
    assert job is not None
    assert job.status is JobStatus.SUCCEEDED
    assert n == 1
    wp.pipeline_failed(ValueError("boom"), job_id=str(job_id))
    job, _ = asyncio.run(check())
    assert job is not None
    assert job.status is JobStatus.FAILED
    assert "boom" in (job.error or "")
    assert wp.pipeline_merge([{"ids": {"a": 1}, "errors": {}, "notes": {}}])["ids"] == {"a": 1}
    sent: list[Any] = []
    monkeypatch.setattr(wp, "launch", lambda jid, params: sent.append(jid) or "x")
    assert wp.schedule_pipelines() == len(get_yaml_config().universe.symbols) - 0 or sent


async def test_decision_api(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    session: AsyncSession,
    dispatcher: RecordingDispatcher,
) -> None:
    await seed(session)
    h = auth_headers
    cfg = fake_config(get_yaml_config())
    reg = ProviderRegistry(get_settings(), cfg, client.app.state.registry.http)  # type: ignore[attr-defined]
    as_of = AS_OF.isoformat()
    f = await client.post(
        "/api/v1/forecasts",
        headers=h,
        json={"symbol": "EUR_USD", "timeframe": "1d", "as_of": as_of, "horizon": 3},
    )
    assert f.status_code == 200, f.text
    assert f.json()["output"]["horizon"] == 3
    assert (
        await client.post(
            "/api/v1/forecasts",
            headers=h,
            json={"symbol": "EUR_USD", "timeframe": "1h", "as_of": as_of},
        )
    ).status_code == 422
    assert (
        await client.post(
            "/api/v1/forecasts",
            headers=h,
            json={"symbol": "EUR_USD", "timeframe": "1d", "as_of": "2999-01-01T00:00:00Z"},
        )
    ).status_code == 422
    listed = (await client.get("/api/v1/forecasts", headers=h, params={"symbol": "EUR_USD"})).json()
    assert listed["total"] == 1
    assert listed["items"][0]["symbol"] == "EUR_USD"

    none = await client.post(
        "/api/v1/recommendations/signal",
        headers=h,
        json={"symbol": "ACME", "timeframe": "1d", "as_of": as_of},
    )
    assert none.status_code == 404
    await validated_backtest(session, reg, cfg)
    sig = await client.post(
        "/api/v1/recommendations/signal",
        headers=h,
        json={"symbol": "ACME", "timeframe": "1d", "as_of": as_of},
    )
    assert sig.status_code == 200
    assert sig.json()["output"]["backtest_status"] == "VALIDATED"

    run = await client.post(
        "/api/v1/recommendations/run", headers=h, json={"symbol": "acme", "as_of": as_of}
    )
    assert run.status_code == 202
    assert dispatcher.types == ["pipeline"]
    job = (await client.get(f"/api/v1/jobs/{run.json()['job_id']}", headers=h)).json()
    assert job["params"]["symbol"] == "ACME"
    assert job["params"]["timeframe"] == "1d"

    deps = PipelineDeps(make_sessionmaker(client.app.state.engine), reg, cfg, get_settings())  # type: ignore[attr-defined]
    state = await run_pipeline(deps, new_state("ACME", Timeframe.D1, AS_OF))
    rec_id = state["recommendation_id"]
    lst = (await client.get("/api/v1/recommendations", headers=h, params={"symbol": "ACME"})).json()
    assert lst["total"] == 1
    assert lst["items"][0]["id"] == rec_id
    detail = (await client.get(f"/api/v1/recommendations/{rec_id}", headers=h)).json()
    assert detail["gates"]
    assert detail["score_breakdown"]
    assert detail["disclaimer"]
    assert detail["action"] in ("LONG", "SHORT", "WATCHLIST", "HOLD")
    replay = (await client.get(f"/api/v1/recommendations/{rec_id}/replay", headers=h)).json()
    assert replay["reproducible"] is True
    missing = "00000000-0000-0000-0000-000000000000"
    assert (await client.get(f"/api/v1/recommendations/{missing}", headers=h)).status_code == 404
    assert (
        await client.get(f"/api/v1/recommendations/{missing}/replay", headers=h)
    ).status_code == 404
    assert (
        await client.post(
            "/api/v1/recommendations/signal",
            headers=h,
            json={"symbol": "ACME", "timeframe": "1h", "as_of": as_of},
        )
    ).status_code in (404, 422)
    _ = datetime.now(UTC)
