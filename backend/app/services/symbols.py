"""Symbol universe management."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import UniverseEntry
from app.core.enums import AssetClass
from app.core.symbols import parse_symbol
from app.models import Symbol


class SymbolNotFoundError(LookupError):
    pass


def _values(entry: UniverseEntry) -> dict[str, object]:
    parsed = parse_symbol(entry.ticker, entry.asset_class)
    currency = entry.currency
    if entry.asset_class is AssetClass.FX:
        currency = parsed.quote_currency
    return {
        "ticker": parsed.ticker,
        "asset_class": entry.asset_class,
        "name": entry.name or parsed.ticker,
        "exchange": entry.exchange,
        "currency": currency,
        "base_currency": parsed.base_currency,
        "quote_currency": parsed.quote_currency,
        "sector": entry.sector,
        "is_active": True,
    }


async def upsert_symbol(session: AsyncSession, entry: UniverseEntry) -> Symbol:
    values = _values(entry)
    stmt = insert(Symbol).values(**values)
    update = {k: stmt.excluded[k] for k in values if k != "ticker"}
    stmt = stmt.on_conflict_do_update(index_elements=["ticker"], set_=update)
    await session.execute(stmt)
    symbol = await session.scalar(
        select(Symbol)
        .where(Symbol.ticker == entry.ticker)
        .execution_options(populate_existing=True)
    )
    assert symbol is not None
    return symbol


async def sync_universe(session: AsyncSession, entries: list[UniverseEntry]) -> int:
    for entry in entries:
        await upsert_symbol(session, entry)
    return len(entries)


async def get_symbol(session: AsyncSession, ticker: str) -> Symbol:
    symbol = await session.scalar(select(Symbol).where(Symbol.ticker == ticker.upper()))
    if symbol is None:
        raise SymbolNotFoundError(f"unknown symbol {ticker!r}")
    return symbol


async def list_symbols(
    session: AsyncSession,
    *,
    asset_class: AssetClass | None,
    active: bool | None,
    limit: int,
    offset: int,
) -> tuple[list[Symbol], int]:
    stmt = select(Symbol)
    if asset_class is not None:
        stmt = stmt.where(Symbol.asset_class == asset_class)
    if active is not None:
        stmt = stmt.where(Symbol.is_active == active)
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = await session.scalars(stmt.order_by(Symbol.ticker).limit(limit).offset(offset))
    return list(rows), int(total or 0)


async def active_symbols(session: AsyncSession) -> list[Symbol]:
    rows = await session.scalars(
        select(Symbol).where(Symbol.is_active.is_(True)).order_by(Symbol.ticker)
    )
    return list(rows)
