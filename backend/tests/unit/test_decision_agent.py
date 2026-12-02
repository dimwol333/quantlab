"""Agent 8 decision rules. Upstream outputs are built with ``model_construct``
(only the fields Agent 8 reads), so each rule can be tested in isolation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.agents.decision.agent import DecisionAgent
from app.agents.decision.models import DecisionInput, DecisionSnapshot, UpcomingEvent
from app.agents.forecast.models import ForecastOutput
from app.agents.fundamental.models import FundamentalOutput
from app.agents.news.models import NewsSentimentOutput
from app.agents.risk.models import LimitCheck, RiskOutput, TakeProfit
from app.agents.strategy.signal import SignalOutput
from app.agents.technical.analysis import Trend
from app.agents.technical.models import TechnicalOutput
from app.core.config import get_yaml_config
from app.core.enums import AssetClass, Bias, Direction, ImpactLevel, Timeframe

CFG = get_yaml_config().decision
NOW = datetime(2024, 6, 3, 21, tzinfo=UTC)
IDS = {
    k: str(uuid.uuid4()) for k in ("technical", "fundamental", "news", "forecast", "signal", "risk")
}


def tech(bias: Bias = Bias.BULLISH, conf: float = 0.8, as_of: datetime = NOW) -> TechnicalOutput:
    return TechnicalOutput.model_construct(
        technical_bias=bias, confidence=conf, trend=Trend.UPTREND, as_of=as_of
    )


def fund(bias: Bias = Bias.BULLISH, conf: float = 0.5) -> FundamentalOutput:
    return FundamentalOutput.model_construct(
        fundamental_bias=bias, confidence_score=conf, as_of=NOW
    )


def news(bias: Bias = Bias.BULLISH, conf: float = 0.5) -> NewsSentimentOutput:
    return NewsSentimentOutput.model_construct(
        sentiment_bias=bias, sentiment_score=0.4, confidence=conf, article_count=4, as_of=NOW
    )


def fc(bull: float = 0.6, bear: float = 0.2, conf: float = 0.5) -> ForecastOutput:
    return ForecastOutput.model_construct(
        bullish_probability=bull,
        bearish_probability=bear,
        confidence=conf,
        calibrated=True,
        as_of=NOW,
    )


def sig(
    direction: str = "LONG", state: str = "FRESH", age: int = 0, status: str = "VALIDATED"
) -> SignalOutput:
    return SignalOutput.model_construct(
        direction=direction,
        state=state,
        age_bars=age,
        backtest_status=status,
        strategy="ma_crossover_atr",
        deflated_sharpe=0.98,
        backtest_id=uuid.uuid4(),
        as_of=NOW,
    )


def risk(
    direction: Direction = Direction.LONG, approved: bool = True, rr: float = 2.5, dd: bool = False
) -> RiskOutput:
    return RiskOutput.model_construct(
        direction=direction,
        approved=approved,
        risk_reward_ratio=rr,
        rr_basis="structure",
        drawdown_breached=dd,
        entry_price=Decimal("100"),
        stop_loss=Decimal("95"),
        units=200,
        actual_risk_amount=Decimal("1000"),
        account_currency="USD",
        take_profit_targets=[TakeProfit(label="2R", price=Decimal("110"), r_multiple=2.0)],
        limit_checks=[
            LimitCheck(
                name="max_total_open_risk", passed=approved, value=0.01, limit=0.06, detail=""
            )
        ],
        as_of=NOW,
    )


def snap(**kw: Any) -> DecisionSnapshot:
    base: dict[str, Any] = dict(
        technical=tech(),
        fundamental=fund(),
        news=news(),
        forecast=fc(),
        signal=sig(),
        risk=risk(),
        validated_backtest_exists=True,
        events=[],
        last_bar_close=NOW - timedelta(hours=1),
        output_ids=IDS,
    )
    base.update(kw)
    return DecisionSnapshot(**base)


def decide(s: DecisionSnapshot, symbol: str = "ACME", asset: AssetClass = AssetClass.STOCK):  # type: ignore[no-untyped-def]
    inp = DecisionInput(
        symbol=symbol,
        as_of=NOW,
        asset_class=asset,
        timeframe=Timeframe.D1,
        base_currency="EUR" if asset is AssetClass.FX else None,
        quote_currency="USD" if asset is AssetClass.FX else None,
    )
    return DecisionAgent(CFG).run(inp, s)


def test_long_with_full_breakdown() -> None:
    out = decide(snap())
    assert out.action == "LONG"
    assert out.entry_type == "MARKET"
    assert out.position_size == 200
    assert out.stop_loss == Decimal("95")
    assert out.take_profit[0].label == "2R"
    expected = 0.25 * 0.8 + 0.25 * 0.98 + 0.20 * 0.4 * 0.5 + 0.15 * 0.5 + 0.15 * 0.5
    assert out.score == pytest.approx(expected, abs=1e-6)
    assert {c.agent for c in out.score_breakdown} == {
        "technical",
        "strategy",
        "forecast",
        "fundamental",
        "sentiment",
    }
    assert all(
        c.output_id == IDS.get(c.agent) or c.agent == "sentiment" for c in out.score_breakdown
    )
    assert any(r.startswith("Technical [") and "weight 0.25" in r for r in out.reasoning)
    assert all(g.passed for g in out.gates)
    assert out.agent_output_ids == dict(sorted(IDS.items()))
    assert "never places orders" in out.disclaimer
    assert out.confidence_score > 0


def test_short_and_limit_entry() -> None:
    out = decide(
        snap(
            technical=tech(Bias.BEARISH),
            fundamental=fund(Bias.BEARISH),
            news=news(Bias.BEARISH),
            forecast=fc(0.1, 0.7),
            signal=sig("SHORT", "ACTIVE", 2),
            risk=risk(Direction.SHORT),
        )
    )
    assert out.action == "SHORT"
    assert out.entry_type == "LIMIT"
    assert out.score < 0


@pytest.mark.parametrize(
    ("changes", "action", "why"),
    [
        ({"last_bar_close": NOW - timedelta(days=10)}, "HOLD", "stale"),
        ({"technical": None}, "HOLD", "stale"),
        ({"technical": tech(as_of=NOW - timedelta(days=3))}, "HOLD", "stale"),
        ({"technical": tech(as_of=NOW + timedelta(hours=1))}, "HOLD", "stale"),
        ({"risk": risk(dd=True)}, "HOLD", "drawdown"),
        ({"signal": None, "risk": None}, "WATCHLIST", "setup forming"),
        ({"signal": None, "risk": None, "validated_backtest_exists": False}, "HOLD", "no edge"),
        ({"signal": sig(status="REJECTED")}, "WATCHLIST", "setup forming"),
        ({"signal": sig("NONE", "NONE")}, "WATCHLIST", "setup forming"),
        ({"signal": sig(age=10)}, "WATCHLIST", "setup forming"),
        ({"signal": sig("SHORT"), "risk": risk(Direction.SHORT)}, "HOLD", "conflicting"),
        ({"risk": risk(approved=False)}, "HOLD", "risk gate"),
        ({"risk": risk(Direction.SHORT)}, "HOLD", "risk gate"),
        ({"risk": risk(rr=1.2)}, "HOLD", "risk:reward"),
    ],
)
def test_gates(changes: dict[str, Any], action: str, why: str) -> None:
    out = decide(snap(**changes))
    assert out.action == action
    assert why in out.reasoning[-1].lower() or why in " ".join(out.reasoning).lower()
    assert out.entry_price is None
    assert out.position_size is None
    assert out.take_profit == []


def test_setup_is_always_shown_and_labelled() -> None:
    # Validated signal -> the trade plan and the setup agree, setup.validated is true.
    long = decide(snap())
    assert long.action == "LONG"
    assert long.setup is not None
    assert long.setup.validated
    assert long.setup.basis == f"validated {sig().strategy} signal"
    assert long.setup.entry_price == long.entry_price

    # No signal: the pipeline sizes a setup from the technical bias. The action
    # stays below LONG/SHORT and the plan fields stay empty, but the setup is shown.
    study = decide(snap(signal=None))
    assert study.action in ("HOLD", "WATCHLIST")
    assert study.entry_price is None
    assert study.setup is not None
    assert not study.setup.validated
    assert study.setup.direction == "LONG"
    assert (study.setup.stop_loss, study.setup.position_size) == (Decimal("95"), 200)
    assert study.setup.risk_reward_ratio == 2.5
    assert "technical bias only" in study.setup.basis
    gate = next(g for g in study.gates if g.name == "risk_approved")
    assert gate.passed
    assert gate.detail.startswith("unvalidated setup")
    assert any("Setup for study" in r for r in study.reasoning)

    rejected = decide(snap(signal=None, risk=risk(approved=False)))
    gate = next(g for g in rejected.gates if g.name == "risk_approved")
    assert not gate.passed
    assert "failed: max_total_open_risk" in gate.detail

    assert decide(snap(signal=None, risk=None)).setup is None


def test_score_thresholds_events_and_missing() -> None:
    # strategy 0.25 x 0.98 = 0.245 plus technical 0.25 x 0.01 = 0.2475 < 0.25 action threshold
    weak = decide(
        snap(
            technical=tech(conf=0.01),
            fundamental=None,
            news=None,
            forecast=None,
            signal=sig(),
            risk=risk(),
        )
    )
    assert weak.action == "WATCHLIST"
    assert "near threshold" in weak.reasoning[-1]
    weaker = decide(
        snap(
            technical=tech(Bias.NEUTRAL),
            fundamental=fund(Bias.NEUTRAL),
            news=news(Bias.NEUTRAL),
            forecast=fc(0.3, 0.3),
        )
    )
    # strategy alone: 0.25 x 0.98 = 0.245 -> just below the action threshold
    assert weaker.action == "WATCHLIST"
    event = UpcomingEvent(
        kind="ECONOMIC", name="CPI", at=NOW + timedelta(hours=5), impact=ImpactLevel.HIGH, key="USD"
    )
    blocked = decide(snap(events=[event]))
    assert blocked.action == "WATCHLIST"
    assert "event" in blocked.reasoning[-1]
    earnings = UpcomingEvent(
        kind="EARNINGS",
        name="ACME earnings",
        at=NOW + timedelta(hours=20),
        impact=ImpactLevel.HIGH,
        key="ACME",
    )
    assert decide(snap(events=[earnings])).action == "WATCHLIST"
    later = event.model_copy(update={"at": NOW + timedelta(days=3)})
    low = event.model_copy(update={"impact": ImpactLevel.LOW})
    other = event.model_copy(update={"key": "JPY"})
    assert decide(snap(events=[later, low, other])).action == "LONG"
    fx = decide(
        snap(events=[event.model_copy(update={"key": "EUR"})]),
        symbol="EUR_USD",
        asset=AssetClass.FX,
    )
    assert fx.action == "WATCHLIST"
    missing = decide(snap(output_ids={}))
    assert any("missing agent outputs" in w for w in missing.warnings)
    flat = decide(
        snap(
            technical=tech(Bias.NEUTRAL),
            fundamental=fund(Bias.NEUTRAL),
            news=news(Bias.NEUTRAL),
            forecast=fc(0.3, 0.3),
            signal=None,
            risk=None,
        )
    )
    assert flat.action == "HOLD"
    assert flat.score == 0
    assert flat.confidence_score == 0


def test_weights_must_sum_to_one() -> None:
    with pytest.raises(ValueError, match="sum to 1"):
        CFG.weights.model_validate({**CFG.weights.model_dump(), "technical": 0.5})
