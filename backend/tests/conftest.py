"""Shared fixtures. Tests run against the real TimescaleDB test database."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractAsyncContextManager

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import YamlConfig, get_settings, get_yaml_config
from app.core.db import make_engine, make_sessionmaker
from app.providers.http import HttpClient
from app.providers.registry import ProviderRegistry
from tests import fakes

TABLES = (
    "agent_runs, jobs, ohlcv, corporate_actions, data_gaps, economic_events, "
    "earnings_events, symbols, users, indicators, fundamentals, macro_series, "
    "news_sentiment, news_articles, strategies, strategy_versions, backtests, backtest_metrics, "
    "trade_logs, equity_curves, portfolios, positions, risk_snapshots, forecasts, signals, "
    "recommendations"
)


def _db_url() -> str:
    url = get_settings().database_url
    assert url.rsplit("/", 1)[-1].endswith("_test"), "refusing to run tests on a non-test DB"
    return url


async def _reset_schema(url: str) -> None:
    engine = make_engine(url, pooled=False)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await engine.dispose()


async def truncate_all(url: str) -> None:
    engine = make_engine(url, pooled=False)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    await engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def migrated_db() -> Iterator[str]:
    url = _db_url()
    asyncio.run(_reset_schema(url))
    cfg = Config("alembic.ini")
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "head")
    return url


@pytest.fixture(scope="session")
async def engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    eng = make_engine(migrated_db, pooled=False)
    yield eng
    await eng.dispose()


@pytest.fixture
async def sessionmaker(
    engine: AsyncEngine, migrated_db: str
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    await truncate_all(migrated_db)
    fakes.reset()
    return make_sessionmaker(engine)


@pytest.fixture
async def session(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with sessionmaker() as s:
        yield s


@pytest.fixture
def test_config() -> YamlConfig:
    return fakes.fake_config(get_yaml_config())


@pytest.fixture
async def registry(test_config: YamlConfig) -> AsyncIterator[ProviderRegistry]:
    http = HttpClient(test_config.providers.http)
    yield ProviderRegistry(get_settings(), test_config, http)
    await http.aclose()


class RecordingDispatcher:
    def __init__(self) -> None:
        self.dispatched: list[str] = []
        self.types: list[str] = []

    def dispatch(self, job_id: object, job_type: str = "", params: object = None) -> str | None:
        self.dispatched.append(str(job_id))
        self.types.append(job_type)
        return f"task-{len(self.dispatched)}"


@pytest.fixture
def dispatcher() -> RecordingDispatcher:
    return RecordingDispatcher()


@pytest.fixture
async def client(
    sessionmaker: async_sessionmaker[AsyncSession],
    dispatcher: RecordingDispatcher,
) -> AsyncIterator[httpx.AsyncClient]:
    from app.main import create_app

    app = create_app(dispatcher=dispatcher)
    lifespan: AbstractAsyncContextManager[None] = app.router.lifespan_context(app)
    async with lifespan:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            c.app = app  # type: ignore[attr-defined]
            yield c


@pytest.fixture
async def auth_headers(client: httpx.AsyncClient, session: AsyncSession) -> dict[str, str]:
    from app.services.users import ensure_admin

    await ensure_admin(session, get_settings())
    await session.commit()
    resp = await client.post(
        "/api/v1/auth/token",
        data={"username": "admin", "password": get_settings().admin_password.get_secret_value()},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}
