"""Phase 2 tables: indicators (hypertable), fundamentals and macro_series (point-in-time)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Date, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import Timeframe
from app.models.base import Base, created_at_column, str_enum


class IndicatorValues(Base):
    """Per-bar indicator values from Agent 2, keyed by the indicator parameter set."""

    __tablename__ = "indicators"

    symbol_id: Mapped[int] = mapped_column(
        ForeignKey("symbols.id", ondelete="CASCADE"), primary_key=True
    )
    timeframe: Mapped[Timeframe] = mapped_column(str_enum(Timeframe, "timeframe"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(primary_key=True)
    params_hash: Mapped[str] = mapped_column(String(16), primary_key=True)
    adjusted: Mapped[bool]
    values: Mapped[dict[str, Any]] = mapped_column(JSONB)
    computed_at: Mapped[datetime] = created_at_column()


class Fundamental(Base):
    """One XBRL fact as filed (SEC company facts). Point-in-time via ``published_at``."""

    __tablename__ = "fundamentals"
    __table_args__ = (
        # Instant facts have no period_start: NULLs must compare equal for uniqueness.
        UniqueConstraint(
            "symbol_id",
            "concept",
            "unit",
            "period_start",
            "period_end",
            "accession",
            name="uq_fundamentals_fact",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_fundamentals_symbol_concept_published", "symbol_id", "concept", "published_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    concept: Mapped[str] = mapped_column(String(160))
    unit: Mapped[str] = mapped_column(String(32))
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    fiscal_year: Mapped[int | None]
    fiscal_period: Mapped[str | None] = mapped_column(String(8))
    form: Mapped[str] = mapped_column(String(16))
    value: Mapped[Decimal]
    accession: Mapped[str] = mapped_column(String(32))
    published_at: Mapped[datetime] = mapped_column(doc="Filing date (end of day, New York)")
    source: Mapped[str] = mapped_column(String(32))
    retrieved_at: Mapped[datetime] = created_at_column()


class MacroObservation(Base):
    """One macro observation vintage (FRED/ALFRED). Point-in-time via ``published_at``."""

    __tablename__ = "macro_series"
    __table_args__ = (
        UniqueConstraint(
            "source",
            "series_id",
            "observation_date",
            "published_at",
            name="uq_macro_series_vintage",
        ),
        Index("ix_macro_series_series_published", "series_id", "published_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32))
    series_id: Mapped[str] = mapped_column(String(64))
    observation_date: Mapped[date] = mapped_column(Date, doc="Period the value describes")
    value: Mapped[Decimal]
    published_at: Mapped[datetime]
    vintage_end: Mapped[datetime | None]
    retrieved_at: Mapped[datetime] = created_at_column()
