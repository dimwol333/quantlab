"""Celery canvas for the per-symbol pipeline.

chain(start, market_data, chord(group(technical, fundamental, news), merge), signal,
      forecast, risk, decision, finish) with an error callback that marks the job FAILED.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from celery import chain, group
from celery.canvas import Signature

from app.core.config import get_settings, get_yaml_config
from app.core.db import make_engine, make_sessionmaker
from app.core.enums import JobStatus, Timeframe
from app.core.timeutil import utcnow
from app.providers.http import HttpClient
from app.services import jobs as jobs_svc
from app.services.job_runner import build_registry
from app.services.pipeline import (
    PARALLEL,
    SEQUENCE,
    PipelineDeps,
    State,
    merge_states,
    new_state,
    run_step,
)
from app.services.symbols import active_symbols
from app.workers.celery_app import celery_app


async def _with_deps(fn: Callable[[PipelineDeps], Awaitable[Any]]) -> Any:
    settings, config = get_settings(), get_yaml_config()
    engine = make_engine(settings.database_url, pooled=False)
    http = HttpClient(config.providers.http)
    try:
        deps = PipelineDeps(
            make_sessionmaker(engine), build_registry(settings, config, http), config, settings
        )
        return await fn(deps)
    finally:
        await http.aclose()
        await engine.dispose()


async def _set_job(
    deps: PipelineDeps,
    job_id: str | None,
    status: JobStatus,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    if not job_id:
        return
    async with deps.sessionmaker() as s:
        job = await jobs_svc.get_job(s, uuid.UUID(job_id))
        if job is None:
            return
        if status is JobStatus.RUNNING:
            jobs_svc.mark_running(job)
        else:
            jobs_svc.mark_finished(
                job, result or {}, failed=status is JobStatus.FAILED, error=error
            )
        await s.commit()


@celery_app.task(name="quantlab.pipeline_start")
def pipeline_start(state: State) -> State:
    asyncio.run(_with_deps(lambda d: _set_job(d, state.get("job_id"), JobStatus.RUNNING)))
    return state


@celery_app.task(name="quantlab.pipeline_step")
def pipeline_step(state: State, step: str) -> State:
    result: State = asyncio.run(_with_deps(lambda d: run_step(d, step, state)))
    return result


@celery_app.task(name="quantlab.pipeline_merge")
def pipeline_merge(states: list[State]) -> State:
    return merge_states(states)


@celery_app.task(name="quantlab.pipeline_finish")
def pipeline_finish(state: State) -> State:
    asyncio.run(_with_deps(lambda d: _set_job(d, state.get("job_id"), JobStatus.SUCCEEDED, state)))
    return state


@celery_app.task(name="quantlab.pipeline_failed")
def pipeline_failed(*args: Any, job_id: str | None = None, **kwargs: Any) -> None:
    exc = next((a for a in args if isinstance(a, BaseException)), None)
    message = f"{type(exc).__name__}: {exc}" if exc else "pipeline task failed"
    asyncio.run(_with_deps(lambda d: _set_job(d, job_id, JobStatus.FAILED, {}, message)))


def build_pipeline(state: State) -> Signature:
    steps: list[Signature] = [
        pipeline_start.s(state),
        pipeline_step.s("market_data"),
        group(pipeline_step.s(n) for n in PARALLEL),
        pipeline_merge.s(),
    ]
    steps += [pipeline_step.s(n) for n in SEQUENCE]
    steps.append(pipeline_finish.s())
    return chain(*steps).on_error(pipeline_failed.s(job_id=state.get("job_id")))


def launch(job_id: uuid.UUID, params: dict[str, Any]) -> str:
    """Start the canvas for a ``pipeline`` job; returns the Celery id of the chain."""
    state = new_state(
        params["symbol"],
        Timeframe(params["timeframe"]),
        datetime_or_now(params.get("as_of")),
        portfolio_id=params.get("portfolio_id"),
        job_id=str(job_id),
    )
    return str(build_pipeline(state).apply_async().id)


def datetime_or_now(value: str | None) -> Any:
    from datetime import datetime

    return datetime.fromisoformat(value) if value else utcnow()


@celery_app.task(name="quantlab.schedule_pipelines")
def schedule_pipelines() -> int:
    """Beat: one pipeline job per active symbol on the configured timeframe."""

    async def go(d: PipelineDeps) -> list[tuple[uuid.UUID, dict[str, Any]]]:
        out = []
        async with d.sessionmaker() as s:
            for sym in await active_symbols(s):
                params = {
                    "symbol": sym.ticker,
                    "timeframe": d.config.decision.pipeline_timeframe.value,
                    "portfolio_id": None,
                    "as_of": None,
                }
                job = await jobs_svc.create_job(s, "pipeline", params, created_by="beat")
                out.append((job.id, params))
            await s.commit()
        return out

    created = asyncio.run(_with_deps(go))
    for job_id, params in created:
        launch(job_id, params)
    return len(created)
