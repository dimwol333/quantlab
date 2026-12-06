"""Trade journal: storage plus the statistics that say whether *your* trading has an edge.

R multiple = (exit - entry) x direction / |entry - stop|, from prices (costs are in
``pnl`` when the user records it). Sessions come from the entry time in New York.
Statistics use closed trades only. The verdict follows the same standard as the
strategy backtests: an average R above zero is not enough; it must be clearly
larger than luck (t-stat) over enough trades.
"""

from __future__ import annotations

import csv
import io
import math
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import Direction
from app.core.timeutil import NEW_YORK, ensure_utc
from app.models import JournalTrade, Symbol
from app.services.symbols import get_symbol

SESSIONS: tuple[tuple[str, int, int], ...] = (
    ("Asia", 19, 2),
    ("London", 2, 7),
    ("New York", 7, 12),
    ("NY afternoon", 12, 17),
)
MIN_TRADES = 30
TARGET_TRADES = 100
MAX_RISK_PCT = 1.0
DAILY_LOSS_LIMIT = 2
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


class JournalError(ValueError):
    """Invalid journal entry."""


class JournalNotFoundError(LookupError):
    pass


def session_of(t: datetime) -> str:
    hour = ensure_utc(t).astimezone(NEW_YORK).hour
    for name, start, end in SESSIONS:
        if (start <= hour < end) if start < end else (hour >= start or hour < end):
            return name
    return "Rollover"  # 17:00-19:00 New York


def r_multiple(direction: Direction, entry: Decimal, stop: Decimal, exit_: Decimal) -> float:
    risk = abs(entry - stop)
    return float((exit_ - entry) * direction.sign / risk)


def risk_pct(t: JournalTrade) -> float | None:
    if t.risk_amount is None or not t.account_balance:
        return None
    return float(t.risk_amount / t.account_balance * 100)


def validate(t: JournalTrade) -> None:
    sign = t.direction.sign
    if t.stop_price == t.entry_price:
        raise JournalError("stop must differ from entry")
    if (t.entry_price - t.stop_price) * sign <= 0:
        raise JournalError("stop must be below entry for a LONG and above entry for a SHORT")
    if t.target_price is not None and (t.target_price - t.entry_price) * sign <= 0:
        raise JournalError("target must be above entry for a LONG and below for a SHORT")
    if (t.exit_price is None) != (t.exit_time is None):
        raise JournalError("give both exit time and exit price to close a trade")
    if t.exit_time is not None and ensure_utc(t.exit_time) < ensure_utc(t.entry_time):
        raise JournalError("exit time is before entry time")
    if t.account not in ("DEMO", "LIVE"):
        raise JournalError("account must be DEMO or LIVE")


# ----------------------------------------------------------------- statistics


@dataclass(frozen=True, slots=True)
class Closed:
    id: int
    r: float
    direction: str
    setup: str
    session: str
    weekday: str
    entry_time: datetime
    exit_time: datetime
    followed_plan: bool
    risk_pct: float | None
    pnl: float | None


def closed_from(t: JournalTrade) -> Closed | None:
    if t.exit_price is None or t.exit_time is None:
        return None
    return Closed(
        id=t.id,
        r=r_multiple(t.direction, t.entry_price, t.stop_price, t.exit_price),
        direction=t.direction.value,
        setup=t.setup,
        session=session_of(t.entry_time),
        weekday=WEEKDAYS[ensure_utc(t.entry_time).astimezone(NEW_YORK).weekday()],
        entry_time=ensure_utc(t.entry_time),
        exit_time=ensure_utc(t.exit_time),
        followed_plan=t.followed_plan,
        risk_pct=risk_pct(t),
        pnl=float(t.pnl) if t.pnl is not None else None,
    )


def _summary(rs: list[float]) -> dict[str, Any]:
    n = len(rs)
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r < 0]
    avg = sum(rs) / n if n else 0.0
    sd = math.sqrt(sum((r - avg) ** 2 for r in rs) / (n - 1)) if n > 1 else 0.0
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = sum(losses) / len(losses) if losses else None
    breakeven = (
        abs(avg_loss) / (avg_win + abs(avg_loss)) if avg_win and avg_loss is not None else None
    )
    return {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / n if n else None,
        "avg_r": avg if n else None,
        "total_r": sum(rs),
        "avg_win_r": avg_win,
        "avg_loss_r": avg_loss,
        "breakeven_win_rate": breakeven,
        "profit_factor": sum(wins) / -sum(losses) if losses else None,
        "t_stat": avg / (sd / math.sqrt(n)) if n > 1 and sd > 0 else None,
    }


def _verdict(s: dict[str, Any]) -> str:
    n, avg, t = s["trades"], s["avg_r"], s["t_stat"]
    if n < MIN_TRADES:
        return (
            f"Too few closed trades to judge ({n}). Keep journaling: at least {MIN_TRADES} for "
            f"a first look, {TARGET_TRADES}+ before trusting any result."
        )
    if avg is None or avg <= 0:
        return (
            f"No edge so far: average {avg:+.2f}R over {n} trades. Do not add real money or "
            "size; review what your losing setups and sessions have in common."
        )
    if t is None or t < 2:
        return (
            f"Positive ({avg:+.2f}R per trade) but not yet distinguishable from luck "
            f"(t = {t if t is not None else 0:.2f}; aim for 2+). Keep trading small."
        )
    if n < TARGET_TRADES:
        return (
            f"Promising: {avg:+.2f}R per trade, t = {t:.2f}. Confirm it over "
            f"{TARGET_TRADES}+ trades before risking more."
        )
    return (
        f"Evidence of an edge: {avg:+.2f}R per trade over {n} trades, t = {t:.2f}. Grow size "
        "slowly and keep journaling; edges can fade."
    )


def _breakdown(items: list[Closed], key: Callable[[Closed], str]) -> list[dict[str, Any]]:
    groups: dict[str, list[float]] = defaultdict(list)
    for c in items:
        groups[key(c)].append(c.r)
    rows = []
    for k, rs in groups.items():
        s = _summary(rs)
        rows.append(
            {
                "key": k,
                "trades": s["trades"],
                "win_rate": s["win_rate"],
                "avg_r": s["avg_r"],
                "total_r": s["total_r"],
            }
        )
    return sorted(rows, key=lambda r: -r["total_r"])


def journal_stats(trades: Iterable[Closed]) -> dict[str, Any]:
    items = sorted(trades, key=lambda c: (c.exit_time, c.id))
    rs = [c.r for c in items]
    s = _summary(rs)
    curve, peak, cum, max_dd = [], 0.0, 0.0, 0.0
    streak = longest = 0
    for c in items:
        cum += c.r
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        curve.append({"ts": c.exit_time, "cum_r": cum})
        streak = streak + 1 if c.r < 0 else 0
        longest = max(longest, streak)
    # rule checks
    oversized = [c.id for c in items if c.risk_pct is not None and c.risk_pct > MAX_RISK_PCT + 1e-9]
    by_day: dict[Any, list[Closed]] = defaultdict(list)
    for c in sorted(items, key=lambda c: (c.entry_time, c.id)):
        by_day[c.entry_time.astimezone(NEW_YORK).date()].append(c)
    after_limit: list[int] = []
    for day in by_day.values():
        losses = 0
        for c in day:
            if losses >= DAILY_LOSS_LIMIT:
                after_limit.append(c.id)
            losses += c.r < 0
    pnls = [c.pnl for c in items if c.pnl is not None]
    return {
        **s,
        "max_drawdown_r": max_dd,
        "longest_losing_streak": longest,
        "total_pnl": sum(pnls) if pnls else None,
        "verdict": _verdict(s),
        "equity_curve": curve,
        "by_setup": _breakdown(items, lambda c: c.setup),
        "by_session": _breakdown(items, lambda c: c.session),
        "by_direction": _breakdown(items, lambda c: c.direction),
        "by_weekday": _breakdown(items, lambda c: c.weekday),
        "by_plan": _breakdown(
            items, lambda c: "followed plan" if c.followed_plan else "broke plan"
        ),
        "rules": {
            "max_risk_pct": MAX_RISK_PCT,
            "oversized_trades": oversized,
            "daily_loss_limit": DAILY_LOSS_LIMIT,
            "trades_after_daily_limit": after_limit,
            "trades_without_risk_info": sum(1 for c in items if c.risk_pct is None),
        },
    }


# ----------------------------------------------------------------- storage


EDITABLE = (
    "account", "direction", "setup", "entry_time", "entry_price", "stop_price",
    "target_price", "exit_time", "exit_price", "size", "risk_amount",
    "account_balance", "pnl", "followed_plan", "notes",
)  # fmt: skip


class JournalService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, symbol: str, fields: dict[str, Any], user: str) -> JournalTrade:
        sym = await get_symbol(self.session, symbol)
        t = JournalTrade(symbol_id=sym.id, created_by=user, **fields)
        validate(t)
        self.session.add(t)
        await self.session.commit()
        await self.session.refresh(t)
        return t

    async def get(self, trade_id: int) -> tuple[JournalTrade, str]:
        row = (
            await self.session.execute(
                select(JournalTrade, Symbol.ticker)
                .join(Symbol, Symbol.id == JournalTrade.symbol_id)
                .where(JournalTrade.id == trade_id)
            )
        ).first()
        if row is None:
            raise JournalNotFoundError(f"journal trade {trade_id} not found")
        return row[0], row[1]

    async def update(self, trade_id: int, changes: dict[str, Any]) -> tuple[JournalTrade, str]:
        t, ticker = await self.get(trade_id)
        for k, v in changes.items():
            if k not in EDITABLE:
                raise JournalError(f"{k} cannot be changed")
            setattr(t, k, v)
        validate(t)
        await self.session.commit()
        await self.session.refresh(t)
        return t, ticker

    async def delete(self, trade_id: int) -> None:
        t, _ = await self.get(trade_id)
        await self.session.delete(t)
        await self.session.commit()

    def _filtered(
        self,
        *,
        account: str | None,
        setup: str | None,
        symbol: str | None,
        status: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> Any:
        stmt = select(JournalTrade, Symbol.ticker).join(Symbol, Symbol.id == JournalTrade.symbol_id)
        if account:
            stmt = stmt.where(JournalTrade.account == account.upper())
        if setup:
            stmt = stmt.where(JournalTrade.setup == setup)
        if symbol:
            stmt = stmt.where(Symbol.ticker == symbol.upper())
        if status == "open":
            stmt = stmt.where(JournalTrade.exit_time.is_(None))
        elif status == "closed":
            stmt = stmt.where(JournalTrade.exit_time.is_not(None))
        if start:
            stmt = stmt.where(JournalTrade.entry_time >= start)
        if end:
            stmt = stmt.where(JournalTrade.entry_time <= end)
        return stmt

    async def list_trades(
        self, *, limit: int, offset: int, **filters: Any
    ) -> tuple[list[tuple[JournalTrade, str]], int]:
        stmt = self._filtered(**filters)
        total = await self.session.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = await self.session.execute(
            stmt.order_by(JournalTrade.entry_time.desc(), JournalTrade.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return [(t, s) for t, s in rows.all()], int(total or 0)

    async def stats(self, **filters: Any) -> dict[str, Any]:
        rows = await self.session.execute(self._filtered(status="closed", **filters))
        closed = [c for t, _ in rows.all() if (c := closed_from(t)) is not None]
        return journal_stats(closed)

    async def setups(self) -> list[str]:
        rows = await self.session.scalars(
            select(JournalTrade.setup).distinct().order_by(JournalTrade.setup)
        )
        return list(rows)

    async def export_csv(self, **filters: Any) -> str:
        rows = await self.session.execute(
            self._filtered(**filters).order_by(JournalTrade.entry_time, JournalTrade.id)
        )
        buf = io.StringIO()
        w = csv.writer(buf)
        cols = ["id", "symbol", *EDITABLE, "r_multiple", "session"]
        w.writerow(cols)
        for t, ticker in rows.all():
            c = closed_from(t)
            values = [getattr(t, k) for k in EDITABLE]
            w.writerow(
                [
                    t.id,
                    ticker,
                    *(v.value if isinstance(v, Direction) else v for v in values),
                    f"{c.r:.4f}" if c else "",
                    session_of(t.entry_time),
                ]
            )
        return buf.getvalue()
