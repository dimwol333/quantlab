"""Agent 8 — Master Decision. The only module that issues recommendations.

Rule-based and transparent; no ML or LLM. Everything it reads is a stored
agent output, referenced by id, so a recommendation can be recomputed exactly
from storage (see ``/recommendations/{id}/replay``).

Step 1 — gates:

* data_freshness (HOLD): the last completed bar closed within
  ``stale_data_hours``, the technical output exists, and every supplied output
  is younger than its ``max_output_age_hours``
* validated_signal (HOLD, or WATCHLIST when a validated strategy exists and
  the score is near threshold): a VALIDATED backtest's current signal is
  LONG/SHORT and no older than ``max_signal_age_bars``
* risk_approved (HOLD): Agent 7 approved the trade (the signal's, or the
  unvalidated technical setup's when there is no signal). A drawdown breach
  always forces HOLD
* risk_reward (HOLD): risk_reward_ratio >= ``min_risk_reward``
* event_window (WATCHLIST): no HIGH-impact economic release for the pair's
  currencies (stocks: USD) and no earnings for the stock within
  [as_of - before, as_of + after]

Step 2 — score. Components are directional values in [-1, 1]:

* technical  = sign(technical_bias) x confidence
* strategy   = signal direction x min(1, deflated Sharpe), if actionable
* forecast   = (P(bullish) - P(bearish)) x forecast confidence
* fundamental = sign(fundamental_bias) x confidence_score
* sentiment  = sign(sentiment_bias) x confidence

score = sum(weight x value), weights from config/decision.yaml (missing
output = 0). confidence_score = min(1, |score|) x share of non-zero
components with the same sign as the score.

Step 3 — action, first match wins:

1. stale data -> HOLD
2. drawdown breached -> HOLD
3. no actionable validated signal -> WATCHLIST if a validated strategy exists
   and |score| >= watchlist_threshold (setup forming), else HOLD
4. score sign differs from the signal direction -> HOLD (conflicting signals)
5. risk not approved, or R:R below minimum -> HOLD
6. |score| < action_threshold -> WATCHLIST if >= watchlist_threshold, else HOLD
7. event window -> WATCHLIST (blocked only by an event)
8. LONG / SHORT, using Agent 7's entry, stop, targets and size; entry_type is
   MARKET for a FRESH signal and LIMIT (at the reference price, no chasing)
   for an ACTIVE one

Every recommendation also carries ``setup``: Agent 7's sized trade (entry,
stop, targets, size, R:R) for the current direction. It is ``validated`` only
when it follows an actionable VALIDATED signal; otherwise the pipeline sizes it
from the technical bias and it is labelled as unvalidated, for study only. The
action is decided by the gates above either way.
"""

from __future__ import annotations

from datetime import timedelta

from app.agents.base import Agent
from app.agents.decision.models import (
    SCHEMA_VERSION,
    DecisionInput,
    DecisionOutput,
    DecisionSnapshot,
    Gate,
    ScoreComponent,
    TradeSetup,
)
from app.core.config import DecisionConfig
from app.core.enums import AssetClass, Bias, ImpactLevel

_SIGN = {Bias.BULLISH: 1.0, Bias.BEARISH: -1.0, Bias.NEUTRAL: 0.0}


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


class DecisionAgent(Agent[DecisionInput, DecisionSnapshot, DecisionOutput]):
    name = "master_decision"
    version = "1.1.0"
    schema_version = SCHEMA_VERSION

    def __init__(self, cfg: DecisionConfig) -> None:
        self.cfg = cfg

    def run(self, inp: DecisionInput, snap: DecisionSnapshot) -> DecisionOutput:
        cfg = self.cfg
        ids = snap.output_ids
        gates: list[Gate] = []
        reasoning: list[str] = []
        warnings: list[str] = []

        # ---------------------------------------------------------------- freshness
        stale: list[str] = []
        limit_h = cfg.stale_data_hours.get(inp.timeframe, 24.0)
        if snap.last_bar_close is None:
            stale.append("no completed bar")
        elif inp.as_of - snap.last_bar_close > timedelta(hours=limit_h):
            age = (inp.as_of - snap.last_bar_close).total_seconds() / 3600
            stale.append(f"last bar closed {age:.1f}h before as_of (limit {limit_h:g}h)")
        if snap.technical is None:
            stale.append("technical output missing")
        outputs = {
            "technical": snap.technical,
            "fundamental": snap.fundamental,
            "news": snap.news,
            "forecast": snap.forecast,
            "signal": snap.signal,
            "risk": snap.risk,
        }
        for name, out in outputs.items():
            if out is None:
                continue
            if out.as_of > inp.as_of:
                stale.append(f"{name} output is from after as_of")
                continue
            max_age = cfg.max_output_age_hours.get(name)
            if max_age is not None and inp.as_of - out.as_of > timedelta(hours=max_age):
                stale.append(f"{name} output older than {max_age:g}h")
        gates.append(
            Gate(
                name="data_freshness",
                passed=not stale,
                effect=None if not stale else "HOLD",
                detail="; ".join(stale) or f"last bar within {limit_h:g}h; outputs fresh",
            )
        )

        # ---------------------------------------------------------------- signal
        sig = snap.signal
        signal_dir = 0
        if sig is None:
            sig_detail, sig_ok = "no VALIDATED strategy for this symbol/timeframe", False
        elif sig.backtest_status != "VALIDATED":
            sig_detail, sig_ok = f"backtest {sig.backtest_id} is {sig.backtest_status}", False
        elif sig.direction == "NONE":
            sig_detail, sig_ok = f"{sig.strategy} is flat", False
        elif (sig.age_bars or 0) > cfg.max_signal_age_bars:
            sig_detail, sig_ok = (
                f"{sig.strategy} {sig.direction} signal is {sig.age_bars} bars old "
                f"(max {cfg.max_signal_age_bars})",
                False,
            )
        else:
            signal_dir = 1 if sig.direction == "LONG" else -1
            sig_detail, sig_ok = (
                f"{sig.strategy} {sig.state} {sig.direction} (age {sig.age_bars} bars)",
                True,
            )
        gates.append(
            Gate(
                name="validated_signal",
                passed=sig_ok,
                effect=None if sig_ok else "HOLD",
                detail=sig_detail,
            )
        )

        # ---------------------------------------------------------------- risk
        risk = snap.risk
        dd_breached = bool(risk and risk.drawdown_breached)
        if risk is None:
            risk_ok, risk_detail = False, "no risk assessment (no signal and no technical bias)"
        elif signal_dir == 0:
            failed = [c.name for c in risk.limit_checks if not c.passed]
            risk_ok = risk.approved
            risk_detail = "unvalidated setup: " + (
                "all limit checks pass" if risk_ok else f"failed: {', '.join(failed)}"
            )
        elif risk.direction.sign != signal_dir:
            risk_ok, risk_detail = False, "risk assessment direction differs from the signal"
        else:
            failed = [c.name for c in risk.limit_checks if not c.passed]
            risk_ok = risk.approved
            risk_detail = "all limit checks pass" if risk_ok else f"failed: {', '.join(failed)}"
        gates.append(
            Gate(
                name="risk_approved",
                passed=risk_ok,
                effect=None if risk_ok else "HOLD",
                detail=risk_detail,
            )
        )
        rr = risk.risk_reward_ratio if risk else 0.0
        rr_ok = risk is not None and rr >= cfg.min_risk_reward
        gates.append(
            Gate(
                name="risk_reward",
                passed=rr_ok,
                effect=None if rr_ok else "HOLD",
                detail=f"R:R {rr:.2f} ({risk.rr_basis if risk else 'n/a'}), "
                f"minimum {cfg.min_risk_reward:g}",
            )
        )

        # ---------------------------------------------------------------- events
        lo = inp.as_of - timedelta(hours=cfg.event_window_hours.before)
        hi = inp.as_of + timedelta(hours=cfg.event_window_hours.after)
        keys = {k for k in (inp.base_currency, inp.quote_currency) if k}
        if inp.asset_class is AssetClass.STOCK:
            keys |= {"USD", inp.symbol}
        hits = [
            e
            for e in snap.events
            if lo <= e.at <= hi
            and e.key in keys
            and (e.kind == "EARNINGS" or e.impact is ImpactLevel.HIGH)
        ]
        gates.append(
            Gate(
                name="event_window",
                passed=not hits,
                effect=None if not hits else "WATCHLIST",
                detail="; ".join(
                    f"{e.kind} {e.name} ({e.key}) at {e.at:%Y-%m-%d %H:%M}Z" for e in hits
                )
                or f"no high-impact event in -{cfg.event_window_hours.before:g}h/"
                f"+{cfg.event_window_hours.after:g}h",
            )
        )

        # ---------------------------------------------------------------- score
        w = cfg.weights
        comps: list[ScoreComponent] = []

        def add(agent: str, value: float, weight: float, fact: str) -> None:
            v = round(_clip(value), 6)
            comps.append(
                ScoreComponent(
                    agent=agent,
                    value=v,
                    weight=weight,
                    contribution=round(weight * v, 6),
                    output_id=ids.get(agent),
                    fact=fact,
                )
            )

        t = snap.technical
        add(
            "technical",
            _SIGN[t.technical_bias] * t.confidence if t else 0.0,
            w.technical,
            f"bias {t.technical_bias.value}, confidence {t.confidence:.3f}, trend {t.trend.value}"
            if t
            else "no technical output",
        )
        add(
            "strategy",
            signal_dir * min(1.0, sig.deflated_sharpe) if sig and sig_ok else 0.0,
            w.strategy,
            f"{sig.strategy} {sig.direction} ({sig.state}), "
            f"deflated Sharpe {sig.deflated_sharpe:.3f}"
            if sig
            else "no validated strategy signal",
        )
        f = snap.forecast
        add(
            "forecast",
            (f.bullish_probability - f.bearish_probability) * f.confidence if f else 0.0,
            w.forecast,
            f"P(bullish) {f.bullish_probability:.2f}, P(bearish) {f.bearish_probability:.2f}, "
            f"confidence {f.confidence:.3f}, calibrated={f.calibrated}"
            if f
            else "no forecast",
        )
        fu = snap.fundamental
        add(
            "fundamental",
            _SIGN[fu.fundamental_bias] * fu.confidence_score if fu else 0.0,
            w.fundamental,
            f"bias {fu.fundamental_bias.value}, confidence {fu.confidence_score:.3f}"
            if fu
            else "no fundamental output",
        )
        nw = snap.news
        add(
            "sentiment",
            _SIGN[nw.sentiment_bias] * nw.confidence if nw else 0.0,
            w.sentiment,
            f"bias {nw.sentiment_bias.value}, score {nw.sentiment_score:+.3f}, "
            f"confidence {nw.confidence:.3f}, "
            f"{nw.article_count} article(s)"
            if nw
            else "no news sentiment output",
        )
        score = _clip(sum(c.contribution for c in comps))
        sign = (score > 0) - (score < 0)
        nonzero = [c for c in comps if c.value != 0]
        agreement = (
            sum(1 for c in nonzero if (c.value > 0) - (c.value < 0) == sign) / len(nonzero)
            if nonzero and sign
            else 0.0
        )
        confidence = min(1.0, abs(score)) * agreement
        missing = [c.agent for c in comps if c.output_id is None]
        if missing:
            warnings.append(f"missing agent outputs (scored 0): {', '.join(missing)}")

        # ---------------------------------------------------------------- action
        a, why = self._action(
            gates,
            score,
            signal_dir,
            sig_ok,
            snap.validated_backtest_exists,
            dd_breached,
            risk_ok,
            rr_ok,
        )
        trade = a in ("LONG", "SHORT") and risk is not None
        setup = None
        if risk is not None:
            validated = sig_ok and risk.direction.sign == signal_dir
            setup = TradeSetup(
                direction=risk.direction.value,
                entry_price=risk.entry_price,
                stop_loss=risk.stop_loss,
                take_profit=list(risk.take_profit_targets),
                position_size=risk.units,
                risk_amount=risk.actual_risk_amount,
                risk_reward_ratio=rr,
                approved=risk.approved,
                validated=validated,
                basis=f"validated {sig.strategy} signal"
                if validated and sig
                else "technical bias only; no validated strategy confirms this setup",
            )

        reasoning.extend(
            f"{c.agent.capitalize()} [{c.output_id or 'missing'}]: {c.fact} -> "
            f"value {c.value:+.3f} x weight {c.weight:.2f} = {c.contribution:+.4f}"
            for c in comps
        )
        reasoning.append(
            f"Total score {score:+.4f} (action threshold {cfg.action_threshold:g}, "
            f"watchlist {cfg.watchlist_threshold:g}); agreement {agreement:.2f}; "
            f"confidence {confidence:.3f}"
        )
        reasoning.extend(
            f"Gate {g.name}: {'PASS' if g.passed else 'FAIL'} — {g.detail}" for g in gates
        )
        if setup is not None and not trade:
            reasoning.append(
                f"Setup for study ({setup.basis}): {setup.direction} at {setup.entry_price}, "
                f"stop {setup.stop_loss}, R:R {setup.risk_reward_ratio:.2f}. "
                f"Not a recommendation: the action is {a}."
            )
        reasoning.append(f"Action {a}: {why}")
        if trade:
            assert risk is not None
            reasoning.append(
                f"Risk [{ids.get('risk', 'missing')}]: {risk.units} units, stop {risk.stop_loss}, "
                f"risk {risk.actual_risk_amount} {risk.account_currency}, R:R {rr:.2f}"
            )

        return DecisionOutput(
            schema_version=SCHEMA_VERSION,
            symbol=inp.symbol,
            as_of=inp.as_of,
            data_sources=sorted(ids),
            warnings=warnings,
            asset_class=inp.asset_class,
            timeframe=inp.timeframe,
            action=a,
            entry_price=risk.entry_price if trade and risk else None,
            entry_type=("MARKET" if sig and sig.state == "FRESH" else "LIMIT") if trade else None,
            stop_loss=risk.stop_loss if trade and risk else None,
            take_profit=list(risk.take_profit_targets) if trade and risk else [],
            position_size=risk.units if trade and risk else None,
            confidence_score=round(confidence, 6),
            score=round(score, 6),
            score_breakdown=comps,
            gates=gates,
            reasoning=reasoning,
            agent_output_ids=dict(sorted(ids.items())),
            disclaimer=cfg.disclaimer,
            setup=setup,
        )

    def _action(
        self,
        gates: list[Gate],
        score: float,
        signal_dir: int,
        sig_ok: bool,
        validated_exists: bool,
        dd_breached: bool,
        risk_ok: bool,
        rr_ok: bool,
    ) -> tuple[str, str]:
        cfg = self.cfg
        by = {g.name: g for g in gates}
        mag = abs(score)
        if not by["data_freshness"].passed:
            return "HOLD", "stale or missing data"
        if dd_breached:
            return "HOLD", "portfolio drawdown limit breached: all new trades are HOLD"
        if not sig_ok:
            if validated_exists and mag >= cfg.watchlist_threshold:
                return "WATCHLIST", "setup forming: validated strategy has no actionable signal yet"
            return "HOLD", "no actionable validated strategy signal (no edge)"
        if score * signal_dir <= 0:
            return "HOLD", "conflicting signals: score direction differs from the strategy signal"
        if not risk_ok:
            return "HOLD", "risk gate failed"
        if not rr_ok:
            return "HOLD", "risk:reward below minimum"
        if mag < cfg.action_threshold:
            if mag >= cfg.watchlist_threshold:
                return "WATCHLIST", "score near threshold"
            return "HOLD", "score too weak (no edge)"
        if not by["event_window"].passed:
            return "WATCHLIST", "blocked only by an upcoming high-impact event"
        return (
            "LONG" if signal_dir > 0 else "SHORT"
        ), "validated signal, all gates pass, score beyond threshold"
