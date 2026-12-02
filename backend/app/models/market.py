"""Market data tables: symbols, ohlcv (hypertable), corporate actions, gaps."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, Boolean, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import AssetClass, CorporateActionType, Timeframe, VolumeType
from app.models.base import Base, created_at_column, str_enum


class Symbol(Base):
    __tablename__ = "symbols"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    asset_class: Mapped[AssetClass] = mapped_column(str_enum(AssetClass, "asset_class"))
    name: Mapped[str | None] = mapped_column(String(200))
    exchange: Mapped[str | None] = mapped_column(String(32))
    currency: Mapped[str | None] = mapped_column(String(3))
    base_currency: Mapped[str | None] = mapped_column(String(3))
    quote_currency: Mapped[str | None] = mapped_column(String(3))
    sector: Mapped[str | None] = mapped_column(String(64))
    cik: Mapped[str | None] = mapped_column(String(10), doc="SEC CIK, zero-padded (stocks)")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = created_at_column()


class OHLCV(Base):
    """One bar per (symbol, timeframe, ts). TimescaleDB hypertable on ``ts``.

    ``open..close`` are raw (unadjusted) prices. ``adj_*`` are split- and
    dividend-adjusted prices for stocks; NULL for FX.
    """

    __tablename__ = "ohlcv"

    symbol_id: Mapped[int] = mapped_column(
        ForeignKey("symbols.id", ondelete="CASCADE"), primary_key=True
    )
    timeframe: Mapped[Timeframe] = mapped_column(str_enum(Timeframe, "timeframe"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(primary_key=True)
    open: Mapped[Decimal]
    high: Mapped[Decimal]
    low: Mapped[Decimal]
    close: Mapped[Decimal]
    adj_open: Mapped[Decimal | None]
    adj_high: Mapped[Decimal | None]
    adj_low: Mapped[Decimal | None]
    adj_close: Mapped[Decimal | None]
    volume: Mapped[int | None] = mapped_column(BigInteger)
    volume_type: Mapped[VolumeType] = mapped_column(str_enum(VolumeType, "volume_type"))
    source: Mapped[str] = mapped_column(String(32))
    ingested_at: Mapped[datetime] = created_at_column()


class CorporateAction(Base):
    __tablename__ = "corporate_actions"
    __table_args__ = (UniqueConstraint("symbol_id", "ex_date", "action_type"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    ex_date: Mapped[datetime]
    action_type: Mapped[CorporateActionType] = mapped_column(
        str_enum(CorporateActionType, "corporate_action_type")
    )
    value: Mapped[Decimal] = mapped_column(doc="Split ratio (new/old) or cash dividend")
    source: Mapped[str] = mapped_column(String(32))
    retrieved_at: Mapped[datetime] = created_at_column()


class DataGap(Base):
    """Missing bars. Never forward-filled; resolved when data later arrives."""

    __tablename__ = "data_gaps"
    __table_args__ = (UniqueConstraint("symbol_id", "timeframe", "gap_start"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    timeframe: Mapped[Timeframe] = mapped_column(str_enum(Timeframe, "timeframe"))
    gap_start: Mapped[datetime]
    gap_end: Mapped[datetime]
    missing_bars: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(32))
    detected_at: Mapped[datetime] = created_at_column()
    resolved_at: Mapped[datetime | None]
