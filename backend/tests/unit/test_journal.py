from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.enums import Direction
from app.services.journal import Closed, journal_stats, r_multiple, session_of

T0 = datetime(2024, 6, 4, 13, tzinfo=UTC)  # 09:00 New York (EDT), a Tuesday


def closed(i: int, r: float, **kw: object) -> Closed:
    base: dict[str, object] = dict(
        id=i,
        r=r,
        direction="LONG",
        setup="A",
        session="New York",
        weekday="Tue",
        entry_time=T0 + timedelta(days=i),
        exit_time=T0 + timedelta(days=i, hours=1),
        followed_plan=True,
        risk_pct=1.0,
        pnl=None,
    )
    base.update(kw)
    return Closed(**base)  # type: ignore[arg-type]


def test_r_multiple_and_sessions() -> None:
    assert r_multiple(Direction.LONG, Decimal(100), Decimal(98), Decimal(104)) == 2.0
    assert r_multiple(Direction.SHORT, Decimal(100), Decimal(102), Decimal(101)) == -0.5
    ny = lambda h: datetime(2024, 6, 4, h, tzinfo=UTC) + timedelta(hours=4)  # noqa: E731
    assert session_of(ny(20)) == "Asia"
    assert session_of(ny(1)) == "Asia"
    assert session_of(ny(3)) == "London"
    assert session_of(ny(9)) == "New York"
    assert session_of(ny(14)) == "NY afternoon"
    assert session_of(ny(18)) == "Rollover"


def test_summary_numbers() -> None:
    s = journal_stats([closed(i, r) for i, r in enumerate([2, -1, -1, 2, -1])])
    assert (s["trades"], s["wins"], s["losses"]) == (5, 2, 3)
    assert s["win_rate"] == pytest.approx(0.4)
    assert s["avg_r"] == pytest.approx(0.2)
    assert s["total_r"] == pytest.approx(1.0)
    assert s["breakeven_win_rate"] == pytest.approx(1 / 3)
    assert s["profit_factor"] == pytest.approx(4 / 3)
    assert s["max_drawdown_r"] == pytest.approx(2.0)  # 2 -> 0
    assert s["longest_losing_streak"] == 2
    assert [p["cum_r"] for p in s["equity_curve"]] == [2, 1, 0, 2, 1]
    assert "Too few closed trades" in s["verdict"]
    empty = journal_stats([])
    assert empty["trades"] == 0
    assert empty["win_rate"] is None
    assert empty["t_stat"] is None


def test_verdicts() -> None:
    losing = journal_stats([closed(i, -0.2 if i % 2 else 0.1) for i in range(40)])
    assert losing["verdict"].startswith("No edge")
    noisy = journal_stats([closed(i, 2.0 if i % 3 == 0 else -0.95) for i in range(60)])
    assert noisy["avg_r"] > 0
    assert noisy["verdict"].startswith("Positive")
    strong = [closed(i, 2.0 if i % 2 == 0 else -0.5) for i in range(50)]
    assert journal_stats(strong)["verdict"].startswith("Promising")
    many = [closed(i, 2.0 if i % 2 == 0 else -0.5) for i in range(120)]
    assert journal_stats(many)["verdict"].startswith("Evidence of an edge")


def test_breakdowns_and_rule_checks() -> None:
    day = T0
    trades = [
        closed(1, -1, entry_time=day, exit_time=day + timedelta(minutes=10)),
        closed(2, -1, entry_time=day + timedelta(hours=1), exit_time=day + timedelta(hours=2)),
        closed(
            3,
            2,
            entry_time=day + timedelta(hours=3),
            exit_time=day + timedelta(hours=4),
            setup="B",
            risk_pct=2.5,
            followed_plan=False,
            pnl=50.0,
        ),
    ]
    s = journal_stats(trades)
    assert s["rules"]["trades_after_daily_limit"] == [3]  # taken after two losses that day
    assert s["rules"]["oversized_trades"] == [3]
    assert s["total_pnl"] == 50.0
    by_setup = {r["key"]: r for r in s["by_setup"]}
    assert by_setup["B"]["total_r"] == 2
    assert by_setup["A"]["win_rate"] == 0
    assert {r["key"] for r in s["by_plan"]} == {"followed plan", "broke plan"}
