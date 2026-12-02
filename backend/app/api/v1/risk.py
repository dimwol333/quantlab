"""/api/v1/risk — Agent 7 assessments and research portfolios (paper; never sent to a broker)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from app.agents.risk.models import RiskOutput
from app.api.deps import ConfigDep, CurrentUser, PageDep, SessionDep
from app.core.enums import Direction
from app.core.timeutil import utcnow
from app.models import Portfolio
from app.services.risk import PortfolioNotFoundError, RiskDataError, RiskService

router = APIRouter(prefix="/risk", tags=["risk"])


class AssessRequest(BaseModel):
    symbol: str = Field(examples=["EUR_USD"])
    direction: Direction = Field(examples=["LONG"])
    portfolio_id: int | None = Field(default=None, examples=[1])
    equity: Decimal | None = Field(default=None, gt=0, description="Used when no portfolio_id")
    account_currency: str | None = Field(default=None, examples=["USD"])
    entry_price: Decimal | None = Field(default=None, gt=0, description="Default: last daily close")
    stop_price: Decimal | None = Field(default=None, gt=0, description="Default: ATR x multiple")
    atr_multiple: float | None = Field(default=None, gt=0)
    structure_target: Decimal | None = Field(default=None, gt=0)
    as_of: datetime | None = None

    @model_validator(mode="after")
    def _check(self) -> AssessRequest:
        if self.portfolio_id is None and (self.equity is None or self.account_currency is None):
            raise ValueError("give portfolio_id, or equity and account_currency")
        if self.as_of is not None and (self.as_of.tzinfo is None or self.as_of > utcnow()):
            raise ValueError("as_of must be timezone-aware and not in the future")
        return self


class AssessOut(BaseModel):
    agent_run_id: uuid.UUID
    output: RiskOutput


class PortfolioIn(BaseModel):
    name: str = Field(examples=["research-1"])
    account_currency: str = Field(pattern=r"^[A-Z]{3}$", examples=["USD"])
    equity: Decimal = Field(gt=0, examples=["100000"])


class PortfolioOut(BaseModel):
    id: int
    name: str
    account_currency: str
    initial_equity: Decimal
    equity: Decimal
    peak_equity: Decimal
    open_positions: list[dict[str, Any]] = []


class PositionIn(BaseModel):
    symbol: str = Field(examples=["EUR_USD"])
    direction: Direction
    units: int = Field(gt=0)
    entry_price: Decimal = Field(gt=0)
    stop_price: Decimal = Field(gt=0)
    opened_at: datetime


class PositionClose(BaseModel):
    exit_price: Decimal = Field(gt=0)
    closed_at: datetime


class PositionOut(BaseModel):
    id: int
    portfolio_id: int
    direction: Direction
    units: int
    entry_price: Decimal
    stop_price: Decimal
    is_open: bool
    exit_price: Decimal | None
    realized_pnl: Decimal | None


@router.post("/assess", response_model=AssessOut, summary="Run Agent 7 for a proposed trade")
async def assess(
    body: AssessRequest, session: SessionDep, config: ConfigDep, _: CurrentUser
) -> AssessOut:
    svc = RiskService(session, config)
    try:
        run, out = await svc.assess(
            ticker=body.symbol,
            direction=body.direction,
            as_of=body.as_of or utcnow(),
            portfolio_id=body.portfolio_id,
            equity=body.equity,
            account_currency=body.account_currency,
            entry_price=body.entry_price,
            stop_price=body.stop_price,
            atr_multiple=body.atr_multiple,
            structure_target=body.structure_target,
        )
    except PortfolioNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RiskDataError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return AssessOut(agent_run_id=run.id, output=out)


@router.get("/snapshots", summary="Stored risk assessments (newest first)")
async def snapshots(
    session: SessionDep,
    config: ConfigDep,
    _: CurrentUser,
    page: PageDep,
    portfolio_id: Annotated[int | None, Query()] = None,
) -> list[dict[str, Any]]:
    rows = await RiskService(session, config).snapshots(portfolio_id, page.limit, page.offset)
    return [
        {
            "id": r.id,
            "portfolio_id": r.portfolio_id,
            "as_of": r.as_of,
            "direction": r.direction,
            "approved": r.approved,
            "agent_run_id": r.agent_run_id,
            "output": r.output,
        }
        for r in rows
    ]


async def _portfolio_out(svc: RiskService, p: Portfolio) -> PortfolioOut:
    held = await svc.positions(p.id)
    return PortfolioOut(
        id=p.id,
        name=p.name,
        account_currency=p.account_currency,
        initial_equity=p.initial_equity,
        equity=p.equity,
        peak_equity=p.peak_equity,
        open_positions=[
            {
                "id": pos.id,
                "symbol": s.ticker,
                "direction": pos.direction,
                "units": pos.units,
                "entry_price": pos.entry_price,
                "stop_price": pos.stop_price,
            }
            for pos, s in held
        ],
    )


@router.post("/portfolios", response_model=PortfolioOut, status_code=201)
async def create_portfolio(
    body: PortfolioIn, session: SessionDep, config: ConfigDep, _: CurrentUser
) -> PortfolioOut:
    if await session.scalar(select(Portfolio).where(Portfolio.name == body.name)):
        raise HTTPException(status_code=409, detail="portfolio name already exists")
    svc = RiskService(session, config)
    return await _portfolio_out(
        svc, await svc.create_portfolio(body.name, body.account_currency, body.equity)
    )


@router.get("/portfolios", response_model=list[PortfolioOut])
async def list_portfolios(
    session: SessionDep, config: ConfigDep, _: CurrentUser
) -> list[PortfolioOut]:
    svc = RiskService(session, config)
    return [
        await _portfolio_out(svc, p)
        for p in await session.scalars(select(Portfolio).order_by(Portfolio.id))
    ]


@router.get("/portfolios/{portfolio_id}", response_model=PortfolioOut)
async def get_portfolio(
    portfolio_id: int, session: SessionDep, config: ConfigDep, _: CurrentUser
) -> PortfolioOut:
    svc = RiskService(session, config)
    try:
        return await _portfolio_out(svc, await svc.get_portfolio(portfolio_id))
    except PortfolioNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/portfolios/{portfolio_id}/positions",
    response_model=PositionOut,
    status_code=201,
    summary="Record a paper position (not an order)",
)
async def add_position(
    portfolio_id: int, body: PositionIn, session: SessionDep, config: ConfigDep, _: CurrentUser
) -> PositionOut:
    try:
        pos = await RiskService(session, config).add_position(
            portfolio_id,
            body.symbol,
            body.direction,
            body.units,
            body.entry_price,
            body.stop_price,
            body.opened_at,
        )
    except PortfolioNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return PositionOut.model_validate(pos, from_attributes=True)


@router.post(
    "/positions/{position_id}/close", response_model=PositionOut, summary="Close a paper position"
)
async def close_position(
    position_id: int, body: PositionClose, session: SessionDep, config: ConfigDep, _: CurrentUser
) -> PositionOut:
    try:
        pos = await RiskService(session, config).close_position(
            position_id, body.exit_price, body.closed_at
        )
    except PortfolioNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RiskDataError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return PositionOut.model_validate(pos, from_attributes=True)
