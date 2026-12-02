"""/api/v1/market-data — symbols, bars, coverage, gaps, calendars, backfill jobs."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, select

from app.agents.market_data.models import Bar
from app.api.deps import (
    AdminUser,
    ConfigDep,
    CurrentUser,
    DispatcherDep,
    PageDep,
    RegistryDep,
    SessionDep,
)
from app.api.schemas import (
    BackfillRequest,
    CorporateActionOut,
    EarningsEventOut,
    EconomicEventOut,
    GapOut,
    JobAccepted,
    Page,
    ProviderStatusOut,
    SymbolCreate,
    SymbolOut,
)
from app.core.config import UniverseEntry
from app.core.enums import AssetClass, ImpactLevel, Timeframe
from app.models import CorporateAction, DataGap
from app.services import jobs as jobs_svc
from app.services.calendars import CalendarService
from app.services.market_data import MarketDataService, SeriesInfo
from app.services.symbols import get_symbol, list_symbols, upsert_symbol

router = APIRouter(prefix="/market-data", tags=["market-data"])

StartQ = Annotated[
    datetime | None, Query(description="Inclusive UTC start", examples=["2024-01-01T00:00:00Z"])
]
EndQ = Annotated[datetime | None, Query(description="Inclusive UTC end")]


def _check_tz(*values: datetime | None) -> None:
    for v in values:
        if v is not None and v.tzinfo is None:
            raise HTTPException(status_code=422, detail="timestamps must include a timezone")


@router.get("/symbols", response_model=Page[SymbolOut], summary="List symbols")
async def symbols(
    session: SessionDep,
    _: CurrentUser,
    page: PageDep,
    asset_class: Annotated[AssetClass | None, Query()] = None,
    active: Annotated[bool | None, Query()] = None,
) -> Page[SymbolOut]:
    rows, total = await list_symbols(
        session, asset_class=asset_class, active=active, limit=page.limit, offset=page.offset
    )
    return Page(
        items=[SymbolOut.model_validate(r) for r in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/symbols", response_model=SymbolOut, status_code=201, summary="Add or update a symbol"
)
async def create_symbol(body: SymbolCreate, session: SessionDep, _: AdminUser) -> SymbolOut:
    symbol = await upsert_symbol(session, UniverseEntry(**body.model_dump()))
    await session.commit()
    return SymbolOut.model_validate(symbol)


@router.get("/symbols/{ticker}", response_model=SymbolOut)
async def symbol_detail(ticker: str, session: SessionDep, _: CurrentUser) -> SymbolOut:
    return SymbolOut.model_validate(await get_symbol(session, ticker))


@router.get(
    "/ohlcv",
    response_model=Page[Bar],
    summary="OHLCV bars",
    description="Bars ordered by ts ascending. `ts` is the bar open time (UTC). "
    "`adjusted=true` returns split/dividend-adjusted prices for stocks (FX is never adjusted). "
    "Prices are decimals serialised as strings.",
)
async def ohlcv(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    page: PageDep,
    symbol: Annotated[str, Query(examples=["AAPL"])],
    timeframe: Annotated[Timeframe, Query(examples=["1d"])],
    start: StartQ = None,
    end: EndQ = None,
    adjusted: Annotated[bool, Query()] = False,
) -> Page[Bar]:
    _check_tz(start, end)
    items, total = await MarketDataService(session, registry, config).list_bars(
        symbol,
        timeframe,
        start=start,
        end=end,
        adjusted=adjusted,
        limit=page.limit,
        offset=page.offset,
    )
    return Page(items=items, total=total, limit=page.limit, offset=page.offset)


@router.get("/series", response_model=list[SeriesInfo], summary="Stored series coverage")
async def series(
    session: SessionDep, registry: RegistryDep, config: ConfigDep, _: CurrentUser
) -> list[SeriesInfo]:
    return await MarketDataService(session, registry, config).series()


@router.get("/gaps", response_model=Page[GapOut], summary="Detected missing-bar ranges")
async def gaps(
    session: SessionDep,
    _: CurrentUser,
    page: PageDep,
    symbol: Annotated[str, Query()],
    timeframe: Annotated[Timeframe | None, Query()] = None,
    include_resolved: Annotated[bool, Query()] = False,
) -> Page[GapOut]:
    sym = await get_symbol(session, symbol)
    stmt = select(DataGap).where(DataGap.symbol_id == sym.id)
    if timeframe is not None:
        stmt = stmt.where(DataGap.timeframe == timeframe)
    if not include_resolved:
        stmt = stmt.where(DataGap.resolved_at.is_(None))
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = await session.scalars(
        stmt.order_by(DataGap.gap_start).limit(page.limit).offset(page.offset)
    )
    return Page(
        items=[GapOut.model_validate(r) for r in rows],
        total=int(total or 0),
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/corporate-actions", response_model=list[CorporateActionOut])
async def corporate_actions(
    session: SessionDep, _: CurrentUser, symbol: Annotated[str, Query(examples=["AAPL"])]
) -> list[CorporateActionOut]:
    sym = await get_symbol(session, symbol)
    rows = await session.scalars(
        select(CorporateAction)
        .where(CorporateAction.symbol_id == sym.id)
        .order_by(CorporateAction.ex_date)
    )
    return [CorporateActionOut.model_validate(r) for r in rows]


@router.get("/economic-events", response_model=Page[EconomicEventOut])
async def economic_events(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    page: PageDep,
    start: StartQ = None,
    end: EndQ = None,
    currency: Annotated[str | None, Query(examples=["USD"])] = None,
    impact: Annotated[ImpactLevel | None, Query()] = None,
) -> Page[EconomicEventOut]:
    _check_tz(start, end)
    rows, total = await CalendarService(session, registry, config).economic_events(
        start=start,
        end=end,
        currency=currency,
        impact=impact,
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[EconomicEventOut.model_validate(r) for r in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/earnings-events", response_model=Page[EarningsEventOut])
async def earnings_events(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    page: PageDep,
    symbol: Annotated[str | None, Query(examples=["AAPL"])] = None,
    start: StartQ = None,
    end: EndQ = None,
) -> Page[EarningsEventOut]:
    _check_tz(start, end)
    rows, total = await CalendarService(session, registry, config).earnings_events(
        ticker=symbol, start=start, end=end, limit=page.limit, offset=page.offset
    )
    return Page(
        items=[EarningsEventOut.model_validate(r) for r in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/providers", response_model=list[ProviderStatusOut], summary="Data provider status")
async def providers(registry: RegistryDep, _: CurrentUser) -> list[ProviderStatusOut]:
    return [
        ProviderStatusOut(name=s.name, capability=s.capability, enabled=s.enabled, reason=s.reason)
        for s in registry.statuses()
    ]


async def enqueue_job(
    session: SessionDep,
    dispatcher: DispatcherDep,
    job_type: str,
    params: dict[str, Any],
    username: str,
) -> JobAccepted:
    job = await jobs_svc.create_job(session, job_type, params, created_by=username)
    await session.commit()
    job.celery_task_id = dispatcher.dispatch(job.id, job_type, params)
    await session.commit()
    return JobAccepted(job_id=job.id, poll_url=f"/api/v1/jobs/{job.id}")


@router.post(
    "/backfill",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Backfill or update one series (async job)",
)
async def backfill(
    body: BackfillRequest, session: SessionDep, dispatcher: DispatcherDep, user: CurrentUser
) -> JobAccepted:
    sym = await get_symbol(session, body.symbol)
    if body.start and body.end and body.start > body.end:
        raise HTTPException(status_code=422, detail="start must be before end")
    params = {
        "symbol": sym.ticker,
        "timeframe": body.timeframe.value,
        "start": body.start.isoformat() if body.start else None,
        "end": body.end.isoformat() if body.end else None,
    }
    return await enqueue_job(session, dispatcher, "ohlcv_ingest", params, user.username)


@router.post(
    "/calendars/refresh",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Refresh economic + earnings calendars (async job)",
)
async def refresh_calendars(
    session: SessionDep, dispatcher: DispatcherDep, user: CurrentUser
) -> JobAccepted:
    return await enqueue_job(session, dispatcher, "calendars_refresh", {}, user.username)


@router.post(
    "/gap-scan",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Re-run gap detection over all stored series (async job)",
)
async def gap_scan(
    session: SessionDep, dispatcher: DispatcherDep, user: CurrentUser
) -> JobAccepted:
    return await enqueue_job(session, dispatcher, "gap_scan", {}, user.username)
