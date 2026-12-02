"""/api/v1/forecasts (Agent 6) and /api/v1/recommendations (Agent 8 + pipeline)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator

from app.agents.forecast.agent import InsufficientHistoryError
from app.agents.forecast.models import ForecastOutput
from app.agents.strategy.signal import SignalOutput
from app.api.deps import ConfigDep, CurrentUser, DispatcherDep, PageDep, RegistryDep, SessionDep
from app.api.schemas import JobAccepted, Page
from app.api.v1.market_data import enqueue_job
from app.core.enums import Timeframe
from app.core.timeutil import utcnow
from app.models import Recommendation, Symbol
from app.services.decisions import DecisionServices, NoBarsError
from app.services.symbols import get_symbol

forecasts_router = APIRouter(prefix="/forecasts", tags=["forecasts"])
router = APIRouter(prefix="/recommendations", tags=["recommendations"])


class _AsOf(BaseModel):
    as_of: datetime | None = Field(default=None, examples=["2024-06-28T21:00:00Z"])

    @model_validator(mode="after")
    def _check(self) -> _AsOf:
        if self.as_of is not None and (self.as_of.tzinfo is None or self.as_of > utcnow()):
            raise ValueError("as_of must be timezone-aware and not in the future")
        return self


class ForecastRequest(_AsOf):
    symbol: str = Field(examples=["EUR_USD"])
    timeframe: Timeframe = Field(examples=["1d"])
    horizon: int | None = Field(default=None, ge=1, le=100, examples=[5])


class ForecastRunOut(BaseModel):
    agent_run_id: uuid.UUID
    output: ForecastOutput


class ForecastRow(BaseModel):
    id: int
    symbol: str
    timeframe: Timeframe
    as_of: datetime
    horizon: int
    bullish_probability: float
    bearish_probability: float
    neutral_probability: float
    range_p10: Decimal
    range_p50: Decimal
    range_p90: Decimal
    confidence: float
    calibrated: bool
    brier_score: float | None
    agent_run_id: uuid.UUID


@forecasts_router.post(
    "", response_model=ForecastRunOut, summary="Run Agent 6 (probabilities, not certainties)"
)
async def run_forecast(
    body: ForecastRequest,
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
) -> ForecastRunOut:
    try:
        run, out = await DecisionServices(session, registry, config).forecast(
            body.symbol, body.timeframe, body.as_of or utcnow(), body.horizon
        )
    except (NoBarsError, InsufficientHistoryError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ForecastRunOut(agent_run_id=run.id, output=out)


@forecasts_router.get("", response_model=Page[ForecastRow], summary="Stored forecasts")
async def list_forecasts(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    page: PageDep,
    symbol: Annotated[str | None, Query()] = None,
    timeframe: Annotated[Timeframe | None, Query()] = None,
) -> Page[ForecastRow]:
    rows, total = await DecisionServices(session, registry, config).list_forecasts(
        ticker=symbol, timeframe=timeframe, limit=page.limit, offset=page.offset
    )
    items = [
        ForecastRow(
            symbol=t, **{k: getattr(f, k) for k in ForecastRow.model_fields if k != "symbol"}
        )
        for f, t in rows
    ]
    return Page(items=items, total=total, limit=page.limit, offset=page.offset)


class SignalRequest(_AsOf):
    symbol: str = Field(examples=["EUR_USD"])
    timeframe: Timeframe = Field(examples=["1d"])


class SignalRunOut(BaseModel):
    agent_run_id: uuid.UUID
    output: SignalOutput


@router.post(
    "/signal",
    response_model=SignalRunOut,
    summary="Current signal of the latest VALIDATED strategy (Agent 5)",
)
async def run_signal(
    body: SignalRequest,
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
) -> SignalRunOut:
    try:
        found = await DecisionServices(session, registry, config).signal(
            body.symbol, body.timeframe, body.as_of or utcnow()
        )
    except NoBarsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if found is None:
        raise HTTPException(
            status_code=404, detail="no VALIDATED backtest for this symbol/timeframe"
        )
    return SignalRunOut(agent_run_id=found[0].id, output=found[1])


class PipelineRequest(_AsOf):
    symbol: str = Field(examples=["EUR_USD"])
    timeframe: Timeframe = Field(default=Timeframe.D1, examples=["1d"])
    portfolio_id: int | None = Field(
        default=None, description="Risk limits use this paper portfolio"
    )


@router.post(
    "/run",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Run the full per-symbol pipeline (async job)",
)
async def run_pipeline(
    body: PipelineRequest, session: SessionDep, dispatcher: DispatcherDep, user: CurrentUser
) -> JobAccepted:
    sym = await get_symbol(session, body.symbol)
    params: dict[str, Any] = {
        "symbol": sym.ticker,
        "timeframe": body.timeframe.value,
        "portfolio_id": body.portfolio_id,
        "as_of": body.as_of.isoformat() if body.as_of else None,
    }
    return await enqueue_job(session, dispatcher, "pipeline", params, user.username)


class RecommendationOut(BaseModel):
    id: uuid.UUID
    symbol: str
    timeframe: Timeframe
    as_of: datetime
    action: str = Field(examples=["WATCHLIST"])
    entry_price: Decimal | None
    entry_type: str | None
    stop_loss: Decimal | None
    take_profit: list[dict[str, Any]]
    position_size: int | None
    confidence_score: float
    score: float
    score_breakdown: list[dict[str, Any]]
    gates: list[dict[str, Any]]
    reasoning: list[str]
    agent_output_ids: dict[str, str]
    disclaimer: str
    agent_run_id: uuid.UUID
    job_id: uuid.UUID | None
    created_at: datetime
    setup: dict[str, Any] | None = Field(
        default=None,
        description="Sized setup for the current direction; `validated` false = for study only",
    )


def _rec(r: Recommendation, ticker: str) -> RecommendationOut:
    fields = {
        k: getattr(r, k) for k in RecommendationOut.model_fields if k not in ("symbol", "setup")
    }
    return RecommendationOut(symbol=ticker, setup=r.output.get("setup"), **fields)


@router.get("", response_model=Page[RecommendationOut], summary="Recommendations (newest first)")
async def list_recommendations(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    page: PageDep,
    symbol: Annotated[str | None, Query()] = None,
    action: Annotated[str | None, Query(examples=["LONG"])] = None,
    timeframe: Annotated[Timeframe | None, Query()] = None,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> Page[RecommendationOut]:
    rows, total = await DecisionServices(session, registry, config).list_recommendations(
        ticker=symbol,
        action=action,
        timeframe=timeframe,
        start=start,
        end=end,
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[_rec(r, t) for r, t in rows], total=total, limit=page.limit, offset=page.offset
    )


async def _load(session: SessionDep, rec_id: uuid.UUID) -> tuple[Recommendation, str]:
    rec = await session.get(Recommendation, rec_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="recommendation not found")
    sym = await session.get(Symbol, rec.symbol_id)
    return rec, sym.ticker if sym else "?"


@router.get(
    "/{rec_id}", response_model=RecommendationOut, summary="Full reasoning, score breakdown, gates"
)
async def get_recommendation(
    rec_id: uuid.UUID, session: SessionDep, _: CurrentUser
) -> RecommendationOut:
    return _rec(*await _load(session, rec_id))


@router.get("/{rec_id}/replay", summary="Recompute from stored agent outputs and compare")
async def replay(
    rec_id: uuid.UUID, session: SessionDep, registry: RegistryDep, config: ConfigDep, _: CurrentUser
) -> dict[str, Any]:
    rec, _t = await _load(session, rec_id)
    return await DecisionServices(session, registry, config).replay(rec)
