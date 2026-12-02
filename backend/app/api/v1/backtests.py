"""/api/v1/strategies and /api/v1/backtests (Agent 5)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator

from app.agents.strategy.strategies import STRATEGIES
from app.api.deps import ConfigDep, CurrentUser, DispatcherDep, PageDep, RegistryDep, SessionDep
from app.api.schemas import JobAccepted, Page
from app.api.v1.market_data import enqueue_job
from app.core.enums import Direction, Timeframe
from app.models import Backtest
from app.services.backtests import BacktestService, strategy_catalog
from app.services.symbols import get_symbol

strategies_router = APIRouter(prefix="/strategies", tags=["strategies"])
router = APIRouter(prefix="/backtests", tags=["backtests"])


class StrategyOut(BaseModel):
    name: str = Field(examples=["ma_crossover_atr"])
    version: str
    code_hash: str
    description: str
    params_schema: dict[str, Any]
    default_grid: dict[str, list[Any]]
    grid_combinations: int


@strategies_router.get("", response_model=list[StrategyOut], summary="Registered strategies")
async def list_strategies(_: CurrentUser) -> list[StrategyOut]:
    return [StrategyOut(**s) for s in strategy_catalog()]


@strategies_router.get("/{name}", response_model=StrategyOut)
async def get_strategy(name: str, _: CurrentUser) -> StrategyOut:
    found = [s for s in strategy_catalog() if s["name"] == name]
    if not found:
        raise HTTPException(status_code=404, detail=f"unknown strategy {name!r}")
    return StrategyOut(**found[0])


class BacktestRequest(BaseModel):
    strategy: str = Field(examples=["ma_crossover_atr"])
    symbol: str = Field(examples=["EUR_USD"])
    timeframe: Timeframe = Field(examples=["1d"])
    start: datetime | None = Field(default=None, examples=["2015-01-01T00:00:00Z"])
    end: datetime | None = None
    grid: dict[str, list[Any]] | None = Field(
        default=None,
        description="Override the strategy's optimisation grid",
        examples=[{"fast": [10, 20], "slow": [50, 100], "atr_mult": [2.0]}],
    )

    @model_validator(mode="after")
    def _check(self) -> BacktestRequest:
        if self.strategy not in STRATEGIES:
            raise ValueError(f"unknown strategy; available: {sorted(STRATEGIES)}")
        for v in (self.start, self.end):
            if v is not None and v.tzinfo is None:
                raise ValueError("timestamps must include a timezone")
        if self.grid is not None:
            cls = STRATEGIES[self.strategy]
            unknown = set(self.grid) - set(cls.Params.model_fields)
            if unknown:
                raise ValueError(f"unknown grid parameters {sorted(unknown)}")
            if not cls.combinations(self.grid):
                raise ValueError("grid has no valid parameter combination")
        return self


class BacktestSummary(BaseModel):
    id: uuid.UUID
    strategy: str
    symbol: str
    timeframe: Timeframe
    status: str
    params: dict[str, Any]
    reasons: list[str]
    data_start: datetime
    data_end: datetime
    holdout_start: datetime
    git_commit: str
    created_at: datetime


class BacktestDetail(BacktestSummary):
    agent_run_id: uuid.UUID | None
    job_id: uuid.UUID | None
    result: dict[str, Any] = Field(
        description="Full Agent 5 output: checks, metrics, walk-forward, "
        "Monte Carlo, sensitivity, heatmap, regimes"
    )


class TradeOut(BaseModel):
    seq: int
    segment: str
    direction: Direction
    entry_ts: datetime
    exit_ts: datetime
    units: int
    entry_price: Decimal
    exit_price: Decimal
    stop_price: Decimal
    gross_pnl: Decimal
    costs: Decimal
    net_pnl: Decimal
    r_multiple: float
    exit_reason: str


class EquityOut(BaseModel):
    ts: datetime
    equity: Decimal
    drawdown: float


def _summary(b: Backtest, ticker: str, strategy: str) -> dict[str, Any]:
    return {
        "id": b.id,
        "strategy": strategy,
        "symbol": ticker,
        "timeframe": b.timeframe,
        "status": b.status,
        "params": b.params,
        "reasons": b.reasons,
        "data_start": b.data_start,
        "data_end": b.data_end,
        "holdout_start": b.holdout_start,
        "git_commit": b.git_commit,
        "created_at": b.created_at,
    }


@router.post(
    "",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Run optimisation + validation (async job)",
)
async def create_backtest(
    body: BacktestRequest, session: SessionDep, dispatcher: DispatcherDep, user: CurrentUser
) -> JobAccepted:
    sym = await get_symbol(session, body.symbol)
    params = {
        "strategy": body.strategy,
        "symbol": sym.ticker,
        "timeframe": body.timeframe.value,
        "start": body.start.isoformat() if body.start else None,
        "end": body.end.isoformat() if body.end else None,
        "grid": body.grid,
    }
    return await enqueue_job(session, dispatcher, "backtest", params, user.username)


@router.get("", response_model=Page[BacktestSummary], summary="List backtests")
async def list_backtests(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    page: PageDep,
    symbol: Annotated[str | None, Query()] = None,
    strategy: Annotated[str | None, Query()] = None,
    status_: Annotated[str | None, Query(alias="status", examples=["VALIDATED"])] = None,
    timeframe: Annotated[Timeframe | None, Query()] = None,
) -> Page[BacktestSummary]:
    rows, total = await BacktestService(session, registry, config).list_backtests(
        ticker=symbol,
        strategy=strategy,
        status=status_,
        timeframe=timeframe,
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[BacktestSummary(**_summary(*r)) for r in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


async def _get(
    session: SessionDep, registry: RegistryDep, config: ConfigDep, backtest_id: uuid.UUID
) -> tuple[Backtest, str, str]:
    found = await BacktestService(session, registry, config).get(backtest_id)
    if found is not None:
        return found
    raise HTTPException(status_code=404, detail="backtest not found")


@router.get("/{backtest_id}", response_model=BacktestDetail)
async def get_backtest(
    backtest_id: uuid.UUID,
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
) -> BacktestDetail:
    b, t, s = await _get(session, registry, config, backtest_id)
    return BacktestDetail(
        **_summary(b, t, s), agent_run_id=b.agent_run_id, job_id=b.job_id, result=b.summary
    )


@router.get("/{backtest_id}/trades", response_model=Page[TradeOut], summary="Trade log")
async def trades(
    backtest_id: uuid.UUID,
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    page: PageDep,
) -> Page[TradeOut]:
    await _get(session, registry, config, backtest_id)
    rows, total = await BacktestService(session, registry, config).trades(
        backtest_id, page.limit, page.offset
    )
    return Page(
        items=[TradeOut.model_validate(r, from_attributes=True) for r in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/{backtest_id}/equity", response_model=Page[EquityOut], summary="Equity and drawdown series"
)
async def equity(
    backtest_id: uuid.UUID,
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    page: PageDep,
) -> Page[EquityOut]:
    await _get(session, registry, config, backtest_id)
    rows, total = await BacktestService(session, registry, config).equity(
        backtest_id, page.limit, page.offset
    )
    return Page(
        items=[EquityOut.model_validate(r, from_attributes=True) for r in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )
