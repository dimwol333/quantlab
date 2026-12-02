"""Phase 5 tables: forecasts, strategy signals, recommendations."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Boolean, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import Timeframe
from app.models.base import Base, created_at_column, str_enum


class Forecast(Base):
    __tablename__ = "forecasts"
    __table_args__ = (Index("ix_forecasts_symbol_tf_as_of", "symbol_id", "timeframe", "as_of"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    timeframe: Mapped[Timeframe] = mapped_column(str_enum(Timeframe, "timeframe"))
    as_of: Mapped[datetime]
    horizon: Mapped[int] = mapped_column(Integer)
    bullish_probability: Mapped[float] = mapped_column(Float)
    bearish_probability: Mapped[float] = mapped_column(Float)
    neutral_probability: Mapped[float] = mapped_column(Float)
    range_p10: Mapped[Decimal]
    range_p50: Mapped[Decimal]
    range_p90: Mapped[Decimal]
    confidence: Mapped[float] = mapped_column(Float)
    calibrated: Mapped[bool] = mapped_column(Boolean)
    brier_score: Mapped[float | None] = mapped_column(Float)
    output: Mapped[dict[str, Any]] = mapped_column(JSONB)
    agent_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("agent_runs.id"))
    created_at: Mapped[datetime] = created_at_column()


class Signal(Base):
    """Current signal of a VALIDATED strategy at ``as_of``."""

    __tablename__ = "signals"
    __table_args__ = (Index("ix_signals_symbol_tf_as_of", "symbol_id", "timeframe", "as_of"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    timeframe: Mapped[Timeframe] = mapped_column(str_enum(Timeframe, "timeframe"))
    backtest_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("backtests.id", ondelete="CASCADE")
    )
    as_of: Mapped[datetime]
    direction: Mapped[str] = mapped_column(String(8))
    state: Mapped[str] = mapped_column(String(8))
    age_bars: Mapped[int | None] = mapped_column(Integer)
    signal_bar_ts: Mapped[datetime | None]
    stop_distance: Mapped[float | None] = mapped_column(Float)
    agent_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("agent_runs.id"))
    created_at: Mapped[datetime] = created_at_column()


class Recommendation(Base):
    """Agent 8 output. Research for human review; never an order."""

    __tablename__ = "recommendations"
    __table_args__ = (Index("ix_recommendations_symbol_as_of", "symbol_id", "as_of"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    timeframe: Mapped[Timeframe] = mapped_column(str_enum(Timeframe, "timeframe"))
    as_of: Mapped[datetime]
    action: Mapped[str] = mapped_column(String(16), index=True)
    entry_price: Mapped[Decimal | None]
    entry_type: Mapped[str | None] = mapped_column(String(8))
    stop_loss: Mapped[Decimal | None]
    take_profit: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    position_size: Mapped[int | None] = mapped_column(BigInteger)
    confidence_score: Mapped[float] = mapped_column(Float)
    score: Mapped[float] = mapped_column(Float)
    score_breakdown: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    gates: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    reasoning: Mapped[list[str]] = mapped_column(JSONB)
    agent_output_ids: Mapped[dict[str, str]] = mapped_column(JSONB)
    disclaimer: Mapped[str] = mapped_column(Text)
    output: Mapped[dict[str, Any]] = mapped_column(JSONB)
    agent_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("agent_runs.id"))
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at_column()
