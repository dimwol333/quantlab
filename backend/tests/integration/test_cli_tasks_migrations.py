"""Synchronous entry points (CLI, Celery tasks) and migration/model consistency."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, select

from app import cli
from app.core.config import UniverseEntry, YamlConfig, get_settings, get_yaml_config
from app.core.db import make_engine, make_sessionmaker
from app.core.enums import AssetClass
from app.models import Base, Job, Symbol, User
from app.providers.http import HttpClient
from app.providers.registry import ProviderRegistry
from app.services.symbols import sync_universe
from app.workers import tasks
from tests.conftest import truncate_all
from tests.fakes import fake_config, reset


@pytest.fixture
def clean_db(migrated_db: str) -> str:
    asyncio.run(truncate_all(migrated_db))
    reset()
    return migrated_db


@pytest.fixture
def fake_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    def build(settings: Any, config: YamlConfig, http: HttpClient) -> ProviderRegistry:
        return ProviderRegistry(settings, fake_config(config), http)

    monkeypatch.setattr(cli, "build_registry", build)
    monkeypatch.setattr(tasks, "build_registry", build)


async def _fetch(url: str, model: type) -> list[Any]:
    engine = make_engine(url, pooled=False)
    try:
        async with make_sessionmaker(engine)() as s:
            return list(await s.scalars(select(model)))
    finally:
        await engine.dispose()


def test_cli_bootstrap_and_commands(
    clean_db: str, fake_registry: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["bootstrap"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"admin": "admin", "symbols": len(get_yaml_config().universe.symbols)}
    users = asyncio.run(_fetch(clean_db, User))
    assert [u.username for u in users] == ["admin"]
    assert cli.main(["bootstrap"]) == 0  # idempotent
    capsys.readouterr()
    assert len(asyncio.run(_fetch(clean_db, Symbol))) == out["symbols"]

    assert (
        cli.main(
            [
                "ingest",
                "eur_usd",
                "1d",
                "--start",
                "2024-01-01T00:00:00+00:00",
                "--end",
                "2024-01-05T00:00:00+00:00",
            ]
        )
        == 0
    )
    res = json.loads(capsys.readouterr().out)
    assert res["status"] == "SUCCEEDED"
    assert res["result"]["source"] == "fake_fx"
    assert cli.main(["calendars"]) == 0
    capsys.readouterr()
    assert cli.main(["gap-scan"]) == 0
    capsys.readouterr()
    assert cli.main(["ingest", "NOPE", "1d"]) == 1


def test_cli_ingest_all(
    clean_db: str, fake_registry: None, capsys: pytest.CaptureFixture[str]
) -> None:
    window = ["--start", "2024-01-01T00:00:00+00:00", "--end", "2024-01-05T00:00:00+00:00"]
    fx = [s.ticker for s in get_yaml_config().universe.symbols if s.asset_class.value == "FX"]
    assert cli.main(["ingest-all", "1d", "--asset-class", "FX", *window]) == 0
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert out == {"timeframe": "1d", "succeeded": fx, "failed": {}}
    assert f"[1/{len(fx)}] {fx[0]}: SUCCEEDED" in captured.err


def test_cli_ingest_all_reports_failures(
    clean_db: str,
    fake_registry: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def flaky(job_type: str, params: dict[str, Any]) -> dict[str, Any]:
        bad = params["symbol"] == "XAU_USD"
        return {"status": "FAILED" if bad else "SUCCEEDED", "error": "boom" if bad else None}

    monkeypatch.setattr(cli, "run_inline", flaky)
    assert cli.main(["ingest-all", "--asset-class", "FX"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["failed"] == {"XAU_USD": "boom"}
    assert "XAU_USD" not in out["succeeded"]
    assert "EUR_USD" in out["succeeded"]


def test_bootstrap_deactivates_symbols_removed_from_the_universe(
    clean_db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    async def add_stock() -> None:
        engine = make_engine(clean_db, pooled=False)
        try:
            async with make_sessionmaker(engine)() as s:
                await sync_universe(s, [UniverseEntry(ticker="AAPL", asset_class=AssetClass.STOCK)])
                await s.commit()
        finally:
            await engine.dispose()

    asyncio.run(add_stock())
    assert cli.main(["bootstrap"]) == 0
    capsys.readouterr()
    rows = {s.ticker: s.is_active for s in asyncio.run(_fetch(clean_db, Symbol))}
    assert rows["AAPL"] is False  # kept, but inactive
    assert rows["XAU_USD"] is True
    assert sum(rows.values()) == len(get_yaml_config().universe.symbols)


def test_ensure_admin_resets_changed_password(clean_db: str) -> None:
    from app.services.users import ensure_admin

    async def go() -> None:
        engine = make_engine(clean_db, pooled=False)
        async with make_sessionmaker(engine)() as s:
            user = await ensure_admin(s, get_settings())
            user.password_hash = "x"
            await s.commit()
            again = await ensure_admin(s, get_settings())
            assert again.password_hash.startswith("$2")
        await engine.dispose()

    asyncio.run(go())


def test_celery_tasks_run_jobs(
    clean_db: str, fake_registry: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cli.main(["bootstrap"]) == 0
    assert tasks.schedule_job("universe_sync", {}) == "SUCCEEDED"
    jobs = asyncio.run(_fetch(clean_db, Job))
    assert jobs[0].created_by == "beat"

    async def make_job() -> uuid.UUID:
        from app.services.jobs import create_job

        engine = make_engine(clean_db, pooled=False)
        async with make_sessionmaker(engine)() as s:
            job = await create_job(s, "gap_scan", {}, created_by="api")
            await s.commit()
        await engine.dispose()
        return job.id

    job_id = asyncio.run(make_job())
    assert tasks.run_job(str(job_id)) == "SUCCEEDED"

    sent: list[str] = []

    class _Result:
        id = "celery-task-1"

    monkeypatch.setattr(tasks.run_job, "delay", lambda jid: sent.append(jid) or _Result())
    assert tasks.CeleryDispatcher().dispatch(job_id, "gap_scan", {}) == "celery-task-1"
    assert sent == [str(job_id)]


def test_migrations_match_models(migrated_db: str) -> None:
    async def diff() -> list[Any]:
        engine = make_engine(migrated_db, pooled=False)

        def _compare(conn: Connection) -> list[Any]:
            ctx = MigrationContext.configure(conn)
            return list(compare_metadata(ctx, Base.metadata))

        async with engine.connect() as conn:
            result = await conn.run_sync(_compare)
        await engine.dispose()
        return result

    assert asyncio.run(diff()) == []


def test_ohlcv_is_a_hypertable(migrated_db: str) -> None:
    from sqlalchemy import text

    async def check() -> int:
        engine = make_engine(migrated_db, pooled=False)
        async with engine.connect() as conn:
            n = await conn.scalar(
                text(
                    "SELECT count(*) FROM timescaledb_information.hypertables "
                    "WHERE hypertable_name = 'ohlcv'"
                )
            )
        await engine.dispose()
        return int(n or 0)

    assert asyncio.run(check()) == 1
    assert get_settings().app_env == "test"
