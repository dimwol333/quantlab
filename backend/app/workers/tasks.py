"""Celery tasks. Each task runs its coroutine on a fresh event loop with a
NullPool engine, so no connection is shared across loops."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from app.core.config import get_settings, get_yaml_config
from app.core.db import make_engine, make_sessionmaker
from app.providers.http import HttpClient
from app.services import jobs as jobs_svc
from app.services.job_runner import JobContext, build_registry, execute_job
from app.workers.celery_app import celery_app


async def _run(job_id: uuid.UUID | None, job_type: str | None, params: dict[str, Any]) -> str:
    settings = get_settings()
    config = get_yaml_config()
    engine = make_engine(settings.database_url, pooled=False)
    sessionmaker = make_sessionmaker(engine)
    http = HttpClient(config.providers.http)
    try:
        if job_id is None:
            assert job_type is not None
            async with sessionmaker() as session:
                job = await jobs_svc.create_job(session, job_type, params, created_by="beat")
                await session.commit()
                job_id = job.id
        ctx = JobContext(sessionmaker, settings, config, build_registry(settings, config, http))
        finished = await execute_job(ctx, job_id)
        return finished.status.value
    finally:
        await http.aclose()
        await engine.dispose()


@celery_app.task(name="quantlab.run_job")
def run_job(job_id: str) -> str:
    """Execute a job created by the API."""
    return asyncio.run(_run(uuid.UUID(job_id), None, {}))


@celery_app.task(name="quantlab.schedule_job")
def schedule_job(job_type: str, params: dict[str, Any]) -> str:
    """Create and execute a job (used by Celery Beat)."""
    return asyncio.run(_run(None, job_type, params))


class CeleryDispatcher:
    def dispatch(self, job_id: uuid.UUID, job_type: str, params: dict[str, Any]) -> str | None:
        if job_type == "pipeline":
            from app.workers.pipeline import launch  # canvas of per-step tasks

            return launch(job_id, params)
        result = run_job.delay(str(job_id))
        return str(result.id)
