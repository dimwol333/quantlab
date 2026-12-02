"""Phase 4 tables: strategies, backtests and outputs; portfolios, positions, risk snapshots."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import Direction, Timeframe
from app.models.base import Base, created_at_column, str_enum


class Strategy(Base):
    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()


class StrategyVersion(Base):
    """A strategy's code at a point in time (version string + source hash)."""

    __tablename__ = "strategy_versions"
    __table_args__ = (UniqueConstraint("strategy_id", "version", "code_hash"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id", ondelete="CASCADE"))
    version: Mapped[str] = mapped_column(String(32))
    code_hash: Mapped[str] = mapped_column(String(32))
    params_schema: Mapped[dict[str, Any]] = mapped_column(JSONB)
    default_grid: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = created_at_column()


class Backtest(Base):
    __tablename__ = "backtests"
    __table_args__ = (Index("ix_backtests_symbol_tf_status", "symbol_id", "timeframe", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    strategy_version_id: Mapped[int] = mapped_column(ForeignKey("strategy_versions.id"))
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    timeframe: Mapped[Timeframe] = mapped_column(str_enum(Timeframe, "timeframe"))
    status: Mapped[str] = mapped_column(String(16))  # VALIDATED | REJECTED
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    grid: Mapped[dict[str, Any]] = mapped_column(JSONB)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    data_start: Mapped[datetime]
    data_end: Mapped[datetime]
    holdout_start: Mapped[datetime]
    reasons: Mapped[list[str]] = mapped_column(JSONB)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, doc="Full Agent 5 output")
    git_commit: Mapped[str] = mapped_column(String(64))
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="SET NULL")
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at_column()


class BacktestMetric(Base):
    __tablename__ = "backtest_metrics"

    backtest_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("backtests.id", ondelete="CASCADE"), primary_key=True
    )
    segment: Mapped[str] = mapped_column(
        String(16), primary_key=True
    )  # IN_SAMPLE|OUT_OF_SAMPLE|FULL
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[float | None] = mapped_column(Float)


class TradeLog(Base):
    __tablename__ = "trade_logs"

    backtest_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("backtests.id", ondelete="CASCADE"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    segment: Mapped[str] = mapped_column(String(16))
    direction: Mapped[Direction] = mapped_column(str_enum(Direction, "direction"))
    entry_ts: Mapped[datetime]
    exit_ts: Mapped[datetime]
    units: Mapped[int] = mapped_column(BigInteger)
    entry_price: Mapped[Decimal]
    exit_price: Mapped[Decimal]
    stop_price: Mapped[Decimal]
    gross_pnl: Mapped[Decimal]
    costs: Mapped[Decimal]
    net_pnl: Mapped[Decimal]
    r_multiple: Mapped[float] = mapped_column(Float)
    exit_reason: Mapped[str] = mapped_column(String(16))


class EquityCurvePoint(Base):
    __tablename__ = "equity_curves"

    backtest_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("backtests.id", ondelete="CASCADE"), primary_key=True
    )
    ts: Mapped[datetime] = mapped_column(primary_key=True)
    equity: Mapped[Decimal]
    drawdown: Mapped[float] = mapped_column(Float)


class Portfolio(Base):
    """A research (paper) portfolio. Nothing here is ever sent to a broker."""

    __tablename__ = "portfolios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    account_currency: Mapped[str] = mapped_column(String(3))
    initial_equity: Mapped[Decimal]
    equity: Mapped[Decimal]
    peak_equity: Mapped[Decimal]
    created_at: Mapped[datetime] = created_at_column()


class Position(Base):
    __tablename__ = "positions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    portfolio_id: Mapped[int] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), index=True
    )
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    direction: Mapped[Direction] = mapped_column(str_enum(Direction, "direction"))
    units: Mapped[int] = mapped_column(BigInteger)
    entry_price: Mapped[Decimal]
    stop_price: Mapped[Decimal]
    opened_at: Mapped[datetime]
    is_open: Mapped[bool] = mapped_column(Boolean, default=True)
    closed_at: Mapped[datetime | None]
    exit_price: Mapped[Decimal | None]
    realized_pnl: Mapped[Decimal | None]


class RiskSnapshot(Base):
    """Every Agent 7 assessment."""

    __tablename__ = "risk_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    portfolio_id: Mapped[int | None] = mapped_column(
        ForeignKey("portfolios.id", ondelete="SET NULL")
    )
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    as_of: Mapped[datetime]
    direction: Mapped[Direction] = mapped_column(str_enum(Direction, "direction"))
    approved: Mapped[bool] = mapped_column(Boolean)
    output: Mapped[dict[str, Any]] = mapped_column(JSONB)
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at_column()
