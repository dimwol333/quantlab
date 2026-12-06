"""Trade journal: trades the user took by hand (demo or live), for measuring their edge.

QuantLab never places these trades; they are records the user enters.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, Boolean, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import Direction
from app.models.base import Base, created_at_column, str_enum


class JournalTrade(Base):
    __tablename__ = "journal_trades"
    __table_args__ = (Index("ix_journal_trades_entry_time", "entry_time"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id", ondelete="CASCADE"))
    account: Mapped[str] = mapped_column(String(8))  # DEMO | LIVE
    direction: Mapped[Direction] = mapped_column(str_enum(Direction, "direction"))
    setup: Mapped[str] = mapped_column(String(64))
    entry_time: Mapped[datetime]
    entry_price: Mapped[Decimal]
    stop_price: Mapped[Decimal]
    target_price: Mapped[Decimal | None]
    exit_time: Mapped[datetime | None]
    exit_price: Mapped[Decimal | None]
    size: Mapped[Decimal | None] = mapped_column(doc="lots or units, as the user trades them")
    risk_amount: Mapped[Decimal | None] = mapped_column(doc="money at risk at the stop")
    account_balance: Mapped[Decimal | None] = mapped_column(doc="balance before the trade")
    pnl: Mapped[Decimal | None] = mapped_column(doc="realised profit/loss incl. costs")
    followed_plan: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = created_at_column()
