"""Persist every agent execution to ``agent_runs``."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import AgentRunStatus, Timeframe
from app.core.hashing import sha256_of
from app.core.version import git_commit
from app.models import AgentRun


async def record_agent_run(
    session: AsyncSession,
    *,
    agent_name: str,
    agent_version: str,
    schema_version: str,
    symbol: str | None,
    timeframe: Timeframe | None,
    as_of: datetime,
    input_payload: dict[str, Any],
    output: BaseModel | None,
    status: AgentRunStatus,
    started_at: datetime,
    finished_at: datetime,
    error: str | None = None,
    job_id: uuid.UUID | None = None,
) -> AgentRun:
    output_payload = output.model_dump(mode="json") if output is not None else None
    warnings: list[str] = list(output_payload.get("warnings", [])) if output_payload else []
    run = AgentRun(
        id=uuid.uuid4(),
        agent_name=agent_name,
        agent_version=agent_version,
        schema_version=schema_version,
        symbol=symbol,
        timeframe=timeframe,
        as_of=as_of,
        status=status,
        input_payload=input_payload,
        input_hash=sha256_of(input_payload),
        output_payload=output_payload,
        output_hash=sha256_of(output_payload) if output_payload is not None else None,
        warnings=warnings,
        error=error,
        git_commit=git_commit(),
        job_id=job_id,
        started_at=started_at,
        finished_at=finished_at,
    )
    session.add(run)
    await session.flush()
    return run
