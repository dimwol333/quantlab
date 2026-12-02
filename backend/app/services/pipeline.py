"""Per-symbol research pipeline:

market data -> (technical | fundamental | news, in parallel) -> strategy signal
-> forecast -> risk -> master decision

Steps exchange only a JSON state with stored output ids (``agent_runs.id``).
Each step records its own error and lets the pipeline continue; Agent 8's
gates turn missing or stale outputs into HOLD. The same step functions run
inline (``run_pipeline``) or as a Celery canvas (``app.workers.pipeline``).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.technical.models import TechnicalOutput
from app.core.config import Settings, YamlConfig
from app.core.enums import AssetClass, Bias, Direction, Timeframe
from app.models import AgentRun
from app.providers.registry import ProviderRegistry
from app.services.analysis import AnalysisService
from app.services.decisions import DecisionServices
from app.services.market_data import MarketDataService
from app.services.news import NewsService
from app.services.risk import RiskService
from app.services.symbols import get_symbol

logger = logging.getLogger(__name__)
State = dict[str, Any]
PARALLEL = ("technical", "fundamental", "news")
SEQUENCE = ("signal", "forecast", "risk", "decision")


@dataclass(frozen=True, slots=True)
class PipelineDeps:
    sessionmaker: async_sessionmaker[AsyncSession]
    registry: ProviderRegistry
    config: YamlConfig
    settings: Settings


def new_state(
    symbol: str,
    timeframe: Timeframe,
    as_of: datetime,
    *,
    portfolio_id: int | None = None,
    job_id: str | None = None,
) -> State:
    return {
        "symbol": symbol.upper(),
        "timeframe": timeframe.value,
        "as_of": as_of.isoformat(),
        "portfolio_id": portfolio_id,
        "job_id": job_id,
        "ids": {},
        "errors": {},
        "notes": {},
    }


def _ctx(state: State) -> tuple[str, Timeframe, datetime]:
    return state["symbol"], Timeframe(state["timeframe"]), datetime.fromisoformat(state["as_of"])


async def _market_data(d: PipelineDeps, s: State, session: AsyncSession) -> None:
    sym, tf, as_of = _ctx(s)
    md = MarketDataService(session, d.registry, d.config)
    for t in dict.fromkeys([tf, Timeframe.D1]):  # risk sizing also needs daily bars
        res = await md.ingest(sym, t, as_of=as_of)
        s["ids"]["market_data" if t == tf else "market_data_1d"] = str(res.agent_run_id)


async def _technical(d: PipelineDeps, s: State, session: AsyncSession) -> None:
    sym, tf, as_of = _ctx(s)
    run, _ = await AnalysisService(session, d.registry, d.config).run_technical(sym, tf, as_of)
    s["ids"]["technical"] = str(run.id)


async def _fundamental(d: PipelineDeps, s: State, session: AsyncSession) -> None:
    sym, _, as_of = _ctx(s)
    run, _ = await AnalysisService(session, d.registry, d.config).run_fundamental(sym, as_of)
    s["ids"]["fundamental"] = str(run.id)


async def _news(d: PipelineDeps, s: State, session: AsyncSession) -> None:
    sym, _, as_of = _ctx(s)
    run, _ = await NewsService(session, d.registry, d.config, d.settings).run_sentiment(sym, as_of)
    s["ids"]["news"] = str(run.id)


async def _signal(d: PipelineDeps, s: State, session: AsyncSession) -> None:
    sym, tf, as_of = _ctx(s)
    found = await DecisionServices(session, d.registry, d.config).signal(sym, tf, as_of)
    if found is None:
        s["notes"]["signal"] = "no VALIDATED backtest for this symbol/timeframe"
        return
    run, out = found
    s["ids"]["signal"] = str(run.id)
    s["signal"] = {
        "direction": out.direction,
        "stop_distance": out.stop_distance,
        "target_distance": out.target_distance,
        "reference_price": out.reference_price,
    }


async def _forecast(d: PipelineDeps, s: State, session: AsyncSession) -> None:
    sym, tf, as_of = _ctx(s)
    run, _ = await DecisionServices(session, d.registry, d.config).forecast(sym, tf, as_of)
    s["ids"]["forecast"] = str(run.id)


async def _technical_output(s: State, session: AsyncSession) -> TechnicalOutput | None:
    tech_id = s["ids"].get("technical")
    if not tech_id:
        return None
    run = await session.get(AgentRun, uuid.UUID(tech_id))
    if run is None or not run.output_payload:
        return None
    return TechnicalOutput.model_validate(run.output_payload)


async def _risk(d: PipelineDeps, s: State, session: AsyncSession) -> None:
    """Size the validated signal's trade or, without one, a setup from the technical bias.

    The unvalidated setup (ATR stop, nearest structure target) is shown on the
    recommendation for study; Agent 8's gates still keep the action at HOLD or
    WATCHLIST without a validated signal.
    """
    sym, _, as_of = _ctx(s)
    tech = await _technical_output(s, session)
    sig = s.get("signal")
    stop = None
    if sig and sig["direction"] != "NONE":
        direction = Direction(sig["direction"])
        entry = Decimal(repr(sig["reference_price"]))
        if sig.get("stop_distance"):
            stop = entry - direction.sign * Decimal(repr(sig["stop_distance"]))
            if stop <= 0:
                stop = None
    elif tech is not None and tech.technical_bias is not Bias.NEUTRAL:
        direction = Direction.LONG if tech.technical_bias is Bias.BULLISH else Direction.SHORT
        entry = tech.last_close
        s["notes"]["risk"] = "unvalidated setup from the technical bias (no actionable signal)"
    else:
        s["notes"]["risk"] = "skipped: no actionable signal and no technical bias"
        return
    symbol = await get_symbol(session, sym)
    target = None
    if tech is not None:
        levels = tech.resistance_levels if direction is Direction.LONG else tech.support_levels
        beyond = [lv.price for lv in levels if (lv.price - entry) * direction.sign > 0]
        if beyond:
            target = beyond[0]
    if sig and sig["direction"] != "NONE" and sig.get("target_distance"):
        # Strategies with their own take-profit (e.g. liquidity sweeps) set the target.
        target = entry + direction.sign * Decimal(repr(sig["target_distance"]))
    cfg = d.config.decision
    kwargs: dict[str, Any] = {}
    if s.get("portfolio_id") is None:
        kwargs = {
            "equity": Decimal(repr(cfg.default_equity)),
            "account_currency": cfg.default_account_currency,
        }
    entry_for_risk = entry if symbol.asset_class is AssetClass.FX or stop is not None else None
    run, _ = await RiskService(session, d.config).assess(
        ticker=sym,
        direction=direction,
        as_of=as_of,
        portfolio_id=s.get("portfolio_id"),
        entry_price=entry_for_risk,
        stop_price=stop,
        structure_target=target,
        **kwargs,
    )
    s["ids"]["risk"] = str(run.id)


async def _decision(d: PipelineDeps, s: State, session: AsyncSession) -> None:
    sym, tf, as_of = _ctx(s)
    job_id = s.get("job_id")
    rec, out = await DecisionServices(session, d.registry, d.config).decide(
        sym,
        tf,
        as_of,
        {k: v for k, v in s["ids"].items() if not k.startswith("market_data")},
        job_id=uuid.UUID(job_id) if job_id else None,
    )
    s["recommendation_id"] = str(rec.id)
    s["action"] = out.action


STEPS: dict[str, Callable[[PipelineDeps, State, AsyncSession], Awaitable[None]]] = {
    "market_data": _market_data,
    "technical": _technical,
    "fundamental": _fundamental,
    "news": _news,
    "signal": _signal,
    "forecast": _forecast,
    "risk": _risk,
    "decision": _decision,
}


async def run_step(deps: PipelineDeps, step: str, state: State) -> State:
    """Run one step on a copy of ``state``; failures are recorded, not raised (except decision)."""
    s: State = {
        **state,
        "ids": dict(state["ids"]),
        "errors": dict(state["errors"]),
        "notes": dict(state.get("notes", {})),
    }
    async with deps.sessionmaker() as session:
        try:
            await STEPS[step](deps, s, session)
        except Exception as exc:
            if step == "decision":
                raise
            logger.warning("pipeline %s %s failed: %s", s["symbol"], step, exc)
            await session.rollback()
            s["errors"][step] = f"{type(exc).__name__}: {exc}"
    return s


def merge_states(states: list[State]) -> State:
    """Combine the parallel branches (they differ only in ids/errors/notes)."""
    base = dict(states[0])
    for key in ("ids", "errors", "notes"):
        merged: dict[str, Any] = {}
        for st in states:
            merged.update(st.get(key, {}))
        base[key] = merged
    return base


async def run_pipeline(deps: PipelineDeps, state: State) -> State:
    state = await run_step(deps, "market_data", state)
    branches = await asyncio.gather(*(run_step(deps, name, state) for name in PARALLEL))
    state = merge_states(list(branches))
    for name in SEQUENCE:
        state = await run_step(deps, name, state)
    return state
