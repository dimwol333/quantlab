"""/api/v1/journal: the user's own trades and whether they show an edge."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from app.api.deps import CurrentUser, PageDep, SessionDep
from app.api.schemas import Page
from app.core.enums import Direction
from app.models import JournalTrade
from app.services.journal import (
    JournalError,
    JournalNotFoundError,
    JournalService,
    closed_from,
    risk_pct,
    session_of,
)

router = APIRouter(prefix="/journal", tags=["journal"])

Account = Literal["DEMO", "LIVE"]


class TradeFields(BaseModel):
    account: Account = "DEMO"
    direction: Direction
    setup: str = Field(min_length=1, max_length=64, examples=["candle_range_4h"])
    entry_time: datetime
    entry_price: Decimal = Field(gt=0)
    stop_price: Decimal = Field(gt=0)
    target_price: Decimal | None = Field(default=None, gt=0)
    exit_time: datetime | None = None
    exit_price: Decimal | None = Field(default=None, gt=0)
    size: Decimal | None = Field(default=None, gt=0)
    risk_amount: Decimal | None = Field(default=None, gt=0, description="money at risk at the stop")
    account_balance: Decimal | None = Field(default=None, gt=0)
    pnl: Decimal | None = Field(default=None, description="realised P/L including costs")
    followed_plan: bool = True
    notes: str = Field(default="", max_length=4000)


class TradeIn(TradeFields):
    symbol: str = Field(examples=["XAU_USD"])


class TradePatch(BaseModel):
    account: Account | None = None
    direction: Direction | None = None
    setup: str | None = Field(default=None, min_length=1, max_length=64)
    entry_time: datetime | None = None
    entry_price: Decimal | None = Field(default=None, gt=0)
    stop_price: Decimal | None = Field(default=None, gt=0)
    target_price: Decimal | None = Field(default=None, gt=0)
    exit_time: datetime | None = None
    exit_price: Decimal | None = Field(default=None, gt=0)
    size: Decimal | None = Field(default=None, gt=0)
    risk_amount: Decimal | None = Field(default=None, gt=0)
    account_balance: Decimal | None = Field(default=None, gt=0)
    pnl: Decimal | None = None
    followed_plan: bool | None = None
    notes: str | None = Field(default=None, max_length=4000)


class TradeOut(TradeFields):
    id: int
    symbol: str
    status: Literal["OPEN", "CLOSED"]
    r_multiple: float | None
    planned_r: float | None = Field(description="target distance / stop distance")
    risk_pct: float | None
    session: str
    created_at: datetime


class BreakdownRow(BaseModel):
    key: str
    trades: int
    win_rate: float | None
    avg_r: float | None
    total_r: float


class CurvePoint(BaseModel):
    ts: datetime
    cum_r: float


class Rules(BaseModel):
    max_risk_pct: float
    oversized_trades: list[int]
    daily_loss_limit: int
    trades_after_daily_limit: list[int]
    trades_without_risk_info: int


class StatsOut(BaseModel):
    trades: int
    wins: int
    losses: int
    win_rate: float | None
    avg_r: float | None
    total_r: float
    avg_win_r: float | None
    avg_loss_r: float | None
    breakeven_win_rate: float | None
    profit_factor: float | None
    t_stat: float | None
    max_drawdown_r: float
    longest_losing_streak: int
    total_pnl: float | None
    verdict: str
    equity_curve: list[CurvePoint]
    by_setup: list[BreakdownRow]
    by_session: list[BreakdownRow]
    by_direction: list[BreakdownRow]
    by_weekday: list[BreakdownRow]
    by_plan: list[BreakdownRow]
    rules: Rules


def _out(t: JournalTrade, ticker: str) -> TradeOut:
    closed = closed_from(t)
    planned = (
        float(abs(t.target_price - t.entry_price) / abs(t.entry_price - t.stop_price))
        if t.target_price is not None
        else None
    )
    fields: dict[str, Any] = {k: getattr(t, k) for k in TradeFields.model_fields}
    return TradeOut(
        id=t.id,
        symbol=ticker,
        status="CLOSED" if closed else "OPEN",
        r_multiple=closed.r if closed else None,
        planned_r=planned,
        risk_pct=risk_pct(t),
        session=session_of(t.entry_time),
        created_at=t.created_at,
        **fields,
    )


def _bad(exc: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


@router.post("/trades", response_model=TradeOut, status_code=status.HTTP_201_CREATED)
async def create_trade(body: TradeIn, session: SessionDep, user: CurrentUser) -> TradeOut:
    svc = JournalService(session)
    try:
        t = await svc.create(body.symbol, body.model_dump(exclude={"symbol"}), user.username)
    except JournalError as exc:
        raise _bad(exc) from exc
    return _out(t, body.symbol.upper())


@router.get("/trades", response_model=Page[TradeOut])
async def list_trades(
    session: SessionDep,
    _: CurrentUser,
    page: PageDep,
    account: Annotated[Account | None, Query()] = None,
    setup: Annotated[str | None, Query()] = None,
    symbol: Annotated[str | None, Query()] = None,
    status_: Annotated[Literal["open", "closed"] | None, Query(alias="status")] = None,
) -> Page[TradeOut]:
    rows, total = await JournalService(session).list_trades(
        limit=page.limit, offset=page.offset, account=account, setup=setup, symbol=symbol,
        status=status_,
    )  # fmt: skip
    return Page(
        items=[_out(t, s) for t, s in rows], total=total, limit=page.limit, offset=page.offset
    )


@router.get("/trades/{trade_id}", response_model=TradeOut)
async def get_trade(trade_id: int, session: SessionDep, _: CurrentUser) -> TradeOut:
    try:
        return _out(*await JournalService(session).get(trade_id))
    except JournalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/trades/{trade_id}", response_model=TradeOut)
async def update_trade(
    trade_id: int, body: TradePatch, session: SessionDep, _: CurrentUser
) -> TradeOut:
    try:
        return _out(
            *await JournalService(session).update(trade_id, body.model_dump(exclude_unset=True))
        )
    except JournalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except JournalError as exc:
        raise _bad(exc) from exc


@router.delete("/trades/{trade_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_trade(trade_id: int, session: SessionDep, _: CurrentUser) -> Response:
    try:
        await JournalService(session).delete(trade_id)
    except JournalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/stats", response_model=StatsOut, summary="Is there an edge in my trading?")
async def stats(
    session: SessionDep,
    _: CurrentUser,
    account: Annotated[Account | None, Query()] = None,
    setup: Annotated[str | None, Query()] = None,
    symbol: Annotated[str | None, Query()] = None,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> StatsOut:
    data = await JournalService(session).stats(
        account=account, setup=setup, symbol=symbol, start=start, end=end
    )
    return StatsOut(**data)


@router.get("/setups", response_model=list[str], summary="Setup names used so far")
async def setups(session: SessionDep, _: CurrentUser) -> list[str]:
    return await JournalService(session).setups()


@router.get("/export.csv", summary="All journal trades as CSV")
async def export_csv(
    session: SessionDep,
    _: CurrentUser,
    account: Annotated[Account | None, Query()] = None,
) -> Response:
    body = await JournalService(session).export_csv(account=account, setup=None, symbol=None)
    return Response(
        content=body,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="quantlab-journal.csv"'},
    )
