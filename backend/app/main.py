"""FastAPI application factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import redis.asyncio as aioredis
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.v1 import (
    analysis,
    auth,
    backtests,
    decisions,
    jobs,
    journal,
    market_data,
    news,
    risk,
    setups,
)
from app.core.config import get_settings, get_yaml_config
from app.core.db import make_engine, make_sessionmaker
from app.core.logging import configure_logging
from app.core.version import APP_VERSION, git_commit
from app.providers.http import HttpClient
from app.providers.registry import ProviderRegistry
from app.services.jobs import JobDispatcher
from app.services.symbols import SymbolNotFoundError

logger = logging.getLogger(__name__)

DESCRIPTION = """
Research and decision-support platform for Forex and US stocks.

**This system never places orders and never connects to a broker for execution.**
Every output is a research artefact for a human to review.

Authenticate with `POST /api/v1/auth/token` (form fields `username`, `password`),
then send `Authorization: Bearer <token>`. Long jobs return a `job_id`; poll
`GET /api/v1/jobs/{job_id}`. All timestamps are UTC; prices are decimal strings.
"""


def _default_dispatcher() -> JobDispatcher:
    from app.workers.tasks import CeleryDispatcher

    return CeleryDispatcher()


def create_app(dispatcher: JobDispatcher | None = None) -> FastAPI:
    settings = get_settings()
    config = get_yaml_config()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url)
        http = HttpClient(config.providers.http)
        app.state.engine = engine
        app.state.sessionmaker = make_sessionmaker(engine)
        app.state.registry = ProviderRegistry(settings, config, http)
        app.state.dispatcher = dispatcher or _default_dispatcher()
        app.state.redis = aioredis.from_url(settings.redis_url)
        for st in app.state.registry.statuses():
            if not st.enabled:
                logger.warning(
                    "data provider %s (%s) disabled: %s", st.name, st.capability, st.reason
                )
        try:
            yield
        finally:
            await app.state.redis.aclose()
            await http.aclose()
            await engine.dispose()

    app = FastAPI(
        title="QuantLab Research API",
        version=APP_VERSION,
        description=DESCRIPTION,
        lifespan=lifespan,
    )

    @app.exception_handler(SymbolNotFoundError)
    async def _not_found(_: Request, exc: SymbolNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.get("/health", tags=["health"], summary="Liveness and dependency check")
    async def health(request: Request) -> JSONResponse:
        checks: dict[str, Any] = {}
        try:
            async with request.app.state.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            checks["database"] = True
        except Exception:
            checks["database"] = False
        try:
            checks["redis"] = bool(await request.app.state.redis.ping())
        except Exception:
            checks["redis"] = False
        ok = all(checks.values())
        body = {
            "status": "ok" if ok else "degraded",
            **checks,
            "version": APP_VERSION,
            "git_commit": git_commit(),
        }
        return JSONResponse(status_code=200 if ok else 503, content=body)

    v1 = APIRouter(prefix="/api/v1")
    v1.include_router(auth.router)
    v1.include_router(market_data.router)
    v1.include_router(analysis.router)
    v1.include_router(news.router)
    v1.include_router(backtests.strategies_router)
    v1.include_router(backtests.router)
    v1.include_router(risk.router)
    v1.include_router(decisions.forecasts_router)
    v1.include_router(decisions.router)
    v1.include_router(jobs.router)
    v1.include_router(setups.router)
    v1.include_router(journal.router)
    app.include_router(v1)
    return app


app = create_app()
