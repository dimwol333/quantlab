"""/api/v1/analysis — technical and fundamental analysis (Agents 2 and 3).

Analysis runs read only stored data, so they are fast and run synchronously.
Data collection (SEC facts, FRED series) is slow and runs as async jobs.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select

from app.agents.fundamental.agent import as_known
from app.agents.fundamental.models import FundamentalOutput, MacroPoint
from app.agents.technical.agent import InsufficientDataError
from app.agents.technical.models import TechnicalOutput
from app.api.deps import ConfigDep, CurrentUser, DispatcherDep, PageDep, RegistryDep, SessionDep
from app.api.schemas import JobAccepted, Page
from app.api.v1.market_data import enqueue_job
from app.core.enums import Timeframe
from app.core.timeutil import utcnow
from app.models import Fundamental, MacroObservation
from app.services.analysis import AnalysisService, NoDataError
from app.services.symbols import get_symbol

router = APIRouter(prefix="/analysis", tags=["analysis"])


class _AsOf(BaseModel):
    as_of: datetime | None = Field(
        default=None,
        description="Decision time (UTC). Only data available at this time is used. Default: now.",
        examples=["2024-06-28T21:00:00Z"],
    )

    @model_validator(mode="after")
    def _check(self) -> _AsOf:
        if self.as_of is not None:
            if self.as_of.tzinfo is None:
                raise ValueError("as_of must include a timezone")
            if self.as_of > utcnow():
                raise ValueError("as_of cannot be in the future")
        return self


class TechnicalRequest(_AsOf):
    symbol: str = Field(examples=["EUR_USD"])
    timeframe: Timeframe = Field(examples=["1d"])


class FundamentalRequest(_AsOf):
    symbol: str = Field(examples=["AAPL"])


class TechnicalRunOut(BaseModel):
    agent_run_id: uuid.UUID
    output: TechnicalOutput


class FundamentalRunOut(BaseModel):
    agent_run_id: uuid.UUID
    output: FundamentalOutput


class IndicatorRow(BaseModel):
    ts: datetime
    adjusted: bool
    values: dict[str, float | None]


class FactOut(BaseModel):
    concept: str
    unit: str
    period_start: date | None
    period_end: date
    fiscal_year: int | None
    fiscal_period: str | None
    form: str
    value: Decimal
    accession: str
    published_at: datetime


class MacroOut(BaseModel):
    observation_date: date
    value: float


class FundamentalsRefresh(BaseModel):
    symbols: list[str] | None = Field(default=None, examples=[["AAPL", "MSFT"]])


@router.post("/technical", response_model=TechnicalRunOut, summary="Run Agent 2 (technical)")
async def run_technical(
    body: TechnicalRequest,
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
) -> TechnicalRunOut:
    svc = AnalysisService(session, registry, config)
    try:
        run, output = await svc.run_technical(body.symbol, body.timeframe, body.as_of or utcnow())
    except (InsufficientDataError, NoDataError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return TechnicalRunOut(agent_run_id=run.id, output=output)


@router.get("/technical/latest", response_model=TechnicalRunOut, summary="Latest technical run")
async def latest_technical(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    symbol: Annotated[str, Query(examples=["EUR_USD"])],
    timeframe: Annotated[Timeframe, Query(examples=["1d"])],
) -> TechnicalRunOut:
    run = await AnalysisService(session, registry, config).latest_run(
        "technical", symbol, timeframe
    )
    if run is None or run.output_payload is None:
        raise HTTPException(status_code=404, detail="no successful technical run")
    return TechnicalRunOut(
        agent_run_id=run.id, output=TechnicalOutput.model_validate(run.output_payload)
    )


@router.get("/indicators", response_model=Page[IndicatorRow], summary="Stored indicator series")
async def indicators(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    page: PageDep,
    symbol: Annotated[str, Query(examples=["EUR_USD"])],
    timeframe: Annotated[Timeframe, Query(examples=["1d"])],
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> Page[IndicatorRow]:
    rows, total = await AnalysisService(session, registry, config).indicator_rows(
        symbol, timeframe, start, end, page.limit, page.offset
    )
    items = [IndicatorRow(ts=r.ts, adjusted=r.adjusted, values=r.values) for r in rows]
    return Page(items=items, total=total, limit=page.limit, offset=page.offset)


@router.post("/fundamental", response_model=FundamentalRunOut, summary="Run Agent 3 (fundamental)")
async def run_fundamental(
    body: FundamentalRequest,
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
) -> FundamentalRunOut:
    run, output = await AnalysisService(session, registry, config).run_fundamental(
        body.symbol, body.as_of or utcnow()
    )
    return FundamentalRunOut(agent_run_id=run.id, output=output)


@router.get("/fundamental/latest", response_model=FundamentalRunOut)
async def latest_fundamental(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    symbol: Annotated[str, Query(examples=["AAPL"])],
) -> FundamentalRunOut:
    run = await AnalysisService(session, registry, config).latest_run("fundamental", symbol, None)
    if run is None or run.output_payload is None:
        raise HTTPException(status_code=404, detail="no successful fundamental run")
    return FundamentalRunOut(
        agent_run_id=run.id, output=FundamentalOutput.model_validate(run.output_payload)
    )


@router.get(
    "/fundamentals", response_model=Page[FactOut], summary="Stored SEC facts (point-in-time)"
)
async def fundamentals(
    session: SessionDep,
    _: CurrentUser,
    page: PageDep,
    symbol: Annotated[str, Query(examples=["AAPL"])],
    concept: Annotated[str | None, Query(examples=["us-gaap:Revenues"])] = None,
    as_of: Annotated[
        datetime | None, Query(description="Only facts published by this time")
    ] = None,
) -> Page[FactOut]:
    sym = await get_symbol(session, symbol)
    stmt = select(Fundamental).where(Fundamental.symbol_id == sym.id)
    if concept:
        stmt = stmt.where(Fundamental.concept == concept)
    if as_of is not None:
        stmt = stmt.where(Fundamental.published_at <= as_of)
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = await session.scalars(
        stmt.order_by(Fundamental.concept, Fundamental.period_end, Fundamental.published_at)
        .limit(page.limit)
        .offset(page.offset)
    )
    items = [FactOut.model_validate(r, from_attributes=True) for r in rows]
    return Page(items=items, total=int(total or 0), limit=page.limit, offset=page.offset)


@router.get("/macro", response_model=list[MacroOut], summary="Macro series as known at as_of")
async def macro(
    session: SessionDep,
    _: CurrentUser,
    series_id: Annotated[str, Query(examples=["CPIAUCSL"])],
    as_of: Annotated[datetime | None, Query()] = None,
) -> list[MacroOut]:
    when = as_of or utcnow()
    rows = await session.scalars(
        select(MacroObservation).where(
            MacroObservation.series_id == series_id, MacroObservation.published_at <= when
        )
    )
    points = [
        MacroPoint(
            series_id=r.series_id,
            observation_date=r.observation_date,
            value=r.value,
            published_at=r.published_at,
        )
        for r in rows
    ]
    return [MacroOut(observation_date=d, value=v) for d, v in as_known(points, when)]


@router.post(
    "/fundamentals/refresh",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Fetch SEC company facts (async job)",
)
async def refresh_fundamentals(
    body: FundamentalsRefresh, session: SessionDep, dispatcher: DispatcherDep, user: CurrentUser
) -> JobAccepted:
    params: dict[str, Any] = {
        "symbols": [s.upper() for s in body.symbols] if body.symbols else None
    }
    return await enqueue_job(session, dispatcher, "fundamentals_refresh", params, user.username)


@router.post(
    "/macro/refresh",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Fetch FRED macro series (async job)",
)
async def refresh_macro(
    session: SessionDep, dispatcher: DispatcherDep, user: CurrentUser
) -> JobAccepted:
    return await enqueue_job(session, dispatcher, "macro_refresh", {}, user.username)
