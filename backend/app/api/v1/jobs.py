"""/api/v1/jobs — poll long-running jobs; /api/v1/agent-runs — audit trail."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select

from app.api.deps import CurrentUser, PageDep, SessionDep
from app.api.schemas import AgentRunOut, JobOut, Page
from app.core.enums import JobStatus
from app.models import AgentRun
from app.services import jobs as jobs_svc

router = APIRouter(tags=["jobs"])


@router.get("/jobs/{job_id}", response_model=JobOut, summary="Job status and result")
async def get_job(job_id: uuid.UUID, session: SessionDep, _: CurrentUser) -> JobOut:
    job = await jobs_svc.get_job(session, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return JobOut.model_validate(job)


@router.get("/jobs", response_model=Page[JobOut], summary="List jobs (newest first)")
async def list_jobs(
    session: SessionDep,
    _: CurrentUser,
    page: PageDep,
    job_type: Annotated[str | None, Query()] = None,
    status: Annotated[JobStatus | None, Query()] = None,
) -> Page[JobOut]:
    rows, total = await jobs_svc.list_jobs(
        session, job_type=job_type, status=status, limit=page.limit, offset=page.offset
    )
    return Page(
        items=[JobOut.model_validate(r) for r in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/agent-runs/{run_id}", response_model=AgentRunOut, tags=["audit"])
async def get_agent_run(run_id: uuid.UUID, session: SessionDep, _: CurrentUser) -> AgentRunOut:
    run = await session.get(AgentRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="agent run not found")
    return AgentRunOut.model_validate(run)


@router.get("/agent-runs", response_model=Page[AgentRunOut], tags=["audit"])
async def list_agent_runs(
    session: SessionDep,
    _: CurrentUser,
    page: PageDep,
    agent_name: Annotated[str | None, Query()] = None,
    symbol: Annotated[str | None, Query()] = None,
    job_id: Annotated[uuid.UUID | None, Query()] = None,
) -> Page[AgentRunOut]:
    stmt = select(AgentRun)
    if agent_name:
        stmt = stmt.where(AgentRun.agent_name == agent_name)
    if symbol:
        stmt = stmt.where(AgentRun.symbol == symbol.upper())
    if job_id:
        stmt = stmt.where(AgentRun.job_id == job_id)
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = await session.scalars(
        stmt.order_by(AgentRun.started_at.desc()).limit(page.limit).offset(page.offset)
    )
    return Page(
        items=[AgentRunOut.model_validate(r) for r in rows],
        total=int(total or 0),
        limit=page.limit,
        offset=page.offset,
    )
