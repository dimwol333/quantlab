"""Job bookkeeping. The database row is the source of truth for job status."""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import JobStatus
from app.core.timeutil import utcnow
from app.models import Job

JOB_TYPES = frozenset(
    {
        "ohlcv_ingest",
        "ohlcv_update_all",
        "calendars_refresh",
        "gap_scan",
        "universe_sync",
        "fundamentals_refresh",
        "macro_refresh",
        "news_ingest",
        "news_score",
        "backtest",
        "pipeline",
        "scan",
    }
)


class JobDispatcher(Protocol):
    def dispatch(self, job_id: uuid.UUID, job_type: str, params: dict[str, Any]) -> str | None:
        """Queue the job for execution; return the queue's task id."""


async def create_job(
    session: AsyncSession, job_type: str, params: dict[str, Any], created_by: str
) -> Job:
    if job_type not in JOB_TYPES:
        raise ValueError(f"unknown job type {job_type!r}")
    job = Job(
        id=uuid.uuid4(),
        job_type=job_type,
        status=JobStatus.PENDING,
        params=params,
        created_by=created_by,
    )
    session.add(job)
    await session.flush()
    return job


async def get_job(session: AsyncSession, job_id: uuid.UUID) -> Job | None:
    return await session.get(Job, job_id)


async def list_jobs(
    session: AsyncSession,
    *,
    job_type: str | None,
    status: JobStatus | None,
    limit: int,
    offset: int,
) -> tuple[list[Job], int]:
    stmt = select(Job)
    if job_type:
        stmt = stmt.where(Job.job_type == job_type)
    if status:
        stmt = stmt.where(Job.status == status)
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = await session.scalars(stmt.order_by(Job.created_at.desc()).limit(limit).offset(offset))
    return list(rows), int(total or 0)


def mark_running(job: Job) -> None:
    job.status = JobStatus.RUNNING
    job.started_at = utcnow()


def mark_finished(job: Job, result: dict[str, Any], *, failed: bool, error: str | None) -> None:
    job.status = JobStatus.FAILED if failed else JobStatus.SUCCEEDED
    job.result = result
    job.error = error
    job.finished_at = utcnow()
