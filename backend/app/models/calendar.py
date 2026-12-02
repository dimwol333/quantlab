"""Economic and earnings calendars."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import BigInteger, Date, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import EarningsHour, ImpactLevel
from app.models.base import Base, str_enum


class EconomicEvent(Base):
    """A scheduled economic release.

    ``published_at`` is when the *actual* value became public (NULL until it
    has been released). ``retrieved_at`` is when we last fetched the record.
    """

    __tablename__ = "economic_events"
    __table_args__ = (UniqueConstraint("source", "external_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str] = mapped_column(String(128))
    event_name: Mapped[str] = mapped_column(String(200))
    country: Mapped[str] = mapped_column(String(8))
    currency: Mapped[str | None] = mapped_column(String(3))
    impact: Mapped[ImpactLevel] = mapped_column(str_enum(ImpactLevel, "impact_level"))
    scheduled_at: Mapped[datetime] = mapped_column(index=True)
    actual: Mapped[Decimal | None]
    forecast: Mapped[Decimal | None]
    previous: Mapped[Decimal | None]
    unit: Mapped[str | None] = mapped_column(String(32))
    published_at: Mapped[datetime | None]
    retrieved_at: Mapped[datetime]


class EarningsEvent(Base):
    __tablename__ = "earnings_events"
    __table_args__ = (UniqueConstraint("source", "ticker", "report_date"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32))
    ticker: Mapped[str] = mapped_column(String(20))
    symbol_id: Mapped[int | None] = mapped_column(ForeignKey("symbols.id", ondelete="SET NULL"))
    report_date: Mapped[date] = mapped_column(Date)
    hour: Mapped[EarningsHour] = mapped_column(str_enum(EarningsHour, "earnings_hour"))
    scheduled_at: Mapped[datetime] = mapped_column(index=True)
    fiscal_year: Mapped[int | None] = mapped_column(Integer)
    fiscal_quarter: Mapped[int | None] = mapped_column(Integer)
    eps_estimate: Mapped[Decimal | None]
    eps_actual: Mapped[Decimal | None]
    revenue_estimate: Mapped[Decimal | None]
    revenue_actual: Mapped[Decimal | None]
    published_at: Mapped[datetime | None]
    retrieved_at: Mapped[datetime]
