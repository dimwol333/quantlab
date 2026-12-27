"""Forecasts (Agent 6), strategy signals (Agent 5), recommendations (Agent 8)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.decision.agent import DecisionAgent
from app.agents.decision.models import (
    DecisionInput,
    DecisionOutput,
    DecisionSnapshot,
    UpcomingEvent,
)
from app.agents.forecast.agent import ForecastAgent
from app.agents.forecast.models import ForecastInput, ForecastOutput, ForecastSnapshot
from app.agents.fundamental.models import FundamentalOutput
from app.agents.news.models import NewsSentimentOutput
from app.agents.risk.models import RiskOutput
from app.agents.strategy.signal import SignalAgent, SignalInput, SignalOutput, SignalSnapshot
from app.agents.strategy.strategies import get_strategy
from app.agents.technical.models import TechnicalOutput
from app.core.config import YamlConfig
from app.core.enums import AgentRunStatus, AssetClass, FxDailyAlignment, ImpactLevel, Timeframe
from app.core.hashing import sha256_of
from app.core.market_calendar import bar_end_time
from app.core.symbols import price_decimals
from app.core.timeutil import ensure_utc, utcnow
from app.models import (
    OHLCV,
    AgentRun,
    Backtest,
    EarningsEvent,
    EconomicEvent,
    Forecast,
    Recommendation,
    Signal,
    Strategy,
    StrategyVersion,
    Symbol,
)
from app.providers.base import OHLCVProvider
from app.providers.registry import ProviderRegistry
from app.services.agent_runs import record_agent_run
from app.services.backtests import companion_series, news_series
from app.services.symbols import get_symbol


class NoBarsError(LookupError):
    pass


async def completed_bars(
    session: AsyncSession,
    registry: ProviderRegistry,
    symbol: Symbol,
    tf: Timeframe,
    as_of: datetime,
    limit: int,
) -> list[OHLCV]:
    """The last ``limit`` bars whose close is at or before ``as_of`` (oldest first)."""
    rows = list(
        await session.scalars(
            select(OHLCV)
            .where(OHLCV.symbol_id == symbol.id, OHLCV.timeframe == tf, OHLCV.ts <= as_of)
            .order_by(OHLCV.ts.desc())
            .limit(limit + 5)
        )
    )
    if not rows:
        return []
    try:
        provider = registry.get(rows[0].source)
        align = (
            provider.fx_daily_alignment
            if isinstance(provider, OHLCVProvider)
            else FxDailyAlignment.NY17
        )
    except KeyError:
        align = FxDailyAlignment.NY17
    done = [r for r in rows if bar_end_time(symbol.asset_class, tf, r.ts, align) <= as_of]
    return list(reversed(done[:limit]))


def _prices(rows: list[OHLCV], symbol: Symbol) -> dict[str, list[float]]:
    adjusted = symbol.asset_class is AssetClass.STOCK and all(r.adj_close is not None for r in rows)
    keys = ("open", "high", "low", "close")
    return {
        k: [float(getattr(r, f"adj_{k}") if adjusted else getattr(r, k)) for r in rows]
        for k in keys
    }


async def _record(
    session: AsyncSession,
    agent: Any,
    symbol: str,
    tf: Timeframe | None,
    as_of: datetime,
    payload: dict[str, Any],
    output: BaseModel,
    job_id: uuid.UUID | None,
) -> AgentRun:
    started = utcnow()
    return await record_agent_run(
        session,
        agent_name=agent.name,
        agent_version=agent.version,
        schema_version=agent.schema_version,
        symbol=symbol,
        timeframe=tf,
        as_of=as_of,
        input_payload=payload,
        output=output,
        status=AgentRunStatus.SUCCESS,
        started_at=started,
        finished_at=utcnow(),
        job_id=job_id,
    )


class DecisionServices:
    def __init__(
        self, session: AsyncSession, registry: ProviderRegistry, config: YamlConfig
    ) -> None:
        self.session = session
        self.registry = registry
        self.config = config

    # ------------------------------------------------------------------ forecast (Agent 6)

    async def forecast(
        self,
        ticker: str,
        tf: Timeframe,
        as_of: datetime,
        horizon: int | None = None,
        job_id: uuid.UUID | None = None,
    ) -> tuple[AgentRun, ForecastOutput]:
        as_of = ensure_utc(as_of)
        sym = await get_symbol(self.session, ticker)
        cfg = self.config.forecast
        rows = await completed_bars(self.session, self.registry, sym, tf, as_of, cfg.lookback_bars)
        if not rows:
            raise NoBarsError(f"{sym.ticker} {tf}: no completed bars")
        px = _prices(rows, sym)
        snap = ForecastSnapshot(
            ts=[r.ts for r in rows],
            high=px["high"],
            low=px["low"],
            close=px["close"],
            price_decimals=price_decimals(sym.asset_class, sym.ticker, px["close"][-1]),
            source=rows[-1].source,
        )
        inp = ForecastInput(
            symbol=sym.ticker,
            as_of=as_of,
            asset_class=sym.asset_class,
            timeframe=tf,
            horizon=horizon or cfg.horizon_bars,
        )
        agent = ForecastAgent(cfg, self.config.technical)
        out = agent.run(inp, snap)
        run = await _record(
            self.session,
            agent,
            sym.ticker,
            tf,
            as_of,
            {
                "input": inp.model_dump(mode="json"),
                "bars": len(rows),
                "snapshot_sha256": sha256_of(snap.model_dump(mode="json")),
                "config_sha256": sha256_of(cfg.model_dump(mode="json")),
            },
            out,
            job_id,
        )
        self.session.add(
            Forecast(
                symbol_id=sym.id,
                timeframe=tf,
                as_of=as_of,
                horizon=out.horizon,
                bullish_probability=out.bullish_probability,
                bearish_probability=out.bearish_probability,
                neutral_probability=out.neutral_probability,
                range_p10=out.expected_range["p10"],
                range_p50=out.expected_range["p50"],
                range_p90=out.expected_range["p90"],
                confidence=out.confidence,
                calibrated=out.calibrated,
                brier_score=out.brier_score,
                output=out.model_dump(mode="json"),
                agent_run_id=run.id,
            )
        )
        await self.session.commit()
        return run, out

    # ------------------------------------------------------------------ signal (Agent 5)

    async def latest_validated(
        self, sym: Symbol, tf: Timeframe, as_of: datetime
    ) -> tuple[Backtest, str] | None:
        row = (
            await self.session.execute(
                select(Backtest, Strategy.name)
                .join(StrategyVersion, StrategyVersion.id == Backtest.strategy_version_id)
                .join(Strategy, Strategy.id == StrategyVersion.strategy_id)
                .where(
                    Backtest.symbol_id == sym.id,
                    Backtest.timeframe == tf,
                    Backtest.status == "VALIDATED",
                    # Point-in-time: only research whose data ended by as_of.
                    Backtest.data_end <= as_of,
                )
                .order_by(Backtest.created_at.desc())
                .limit(1)
            )
        ).first()
        return None if row is None else (row[0], row[1])

    async def signal(
        self, ticker: str, tf: Timeframe, as_of: datetime, job_id: uuid.UUID | None = None
    ) -> tuple[AgentRun, SignalOutput] | None:
        """Current signal of the latest VALIDATED backtest; None if there is none."""
        as_of = ensure_utc(as_of)
        sym = await get_symbol(self.session, ticker)
        found = await self.latest_validated(sym, tf, as_of)
        if found is None:
            return None
        bt, strategy = found
        # minute bars: enough history for daily context (about 120 days)
        limit = 1000 if tf.duration >= timedelta(hours=1) else timedelta(days=120) // tf.duration
        rows = await completed_bars(self.session, self.registry, sym, tf, as_of, limit)
        if not rows:
            raise NoBarsError(f"{sym.ticker} {tf}: no completed bars")
        px = _prices(rows, sym)
        ts = [r.ts for r in rows]
        companion: dict[str, Any] = {}
        if type(get_strategy(strategy)).needs_companion:
            comp_ticker, comp = await companion_series(self.session, self.config, sym, tf, ts)
            # without companion bars SMT never confirms, so the strategy stays flat
            companion = {"companion_symbol": comp_ticker, **(comp or {})}
        news = news_series(self.config, sym, tf)
        snap = SignalSnapshot(
            ts=ts, **px, **companion, news_ts=news["news_ts"], news_end=news["news_end"]
        )
        before, after = bt.config.get("news_window_minutes") or [60, 60]
        inp = SignalInput(
            symbol=sym.ticker,
            as_of=as_of,
            asset_class=sym.asset_class,
            timeframe=tf,
            strategy=strategy,
            params=bt.params,
            backtest_id=bt.id,
            backtest_status=bt.status,
            deflated_sharpe=float(bt.summary.get("deflated_sharpe", 0.0)),
            avoid_news=bool(bt.config.get("avoid_news", False)),
            news_before_minutes=before,
            news_after_minutes=after,
        )
        agent = SignalAgent()
        out = agent.run(inp, snap)
        run = await _record(
            self.session,
            agent,
            sym.ticker,
            tf,
            as_of,
            {
                "input": inp.model_dump(mode="json"),
                "bars": len(rows),
                "snapshot_sha256": sha256_of(snap.model_dump(mode="json")),
            },
            out,
            job_id,
        )
        self.session.add(
            Signal(
                symbol_id=sym.id,
                timeframe=tf,
                backtest_id=bt.id,
                as_of=as_of,
                direction=out.direction,
                state=out.state,
                age_bars=out.age_bars,
                signal_bar_ts=out.signal_bar_ts,
                stop_distance=out.stop_distance,
                agent_run_id=run.id,
            )
        )
        await self.session.commit()
        return run, out

    # ------------------------------------------------------------------ decision (Agent 8)

    async def _output(self, run_id: str | None, model: type[BaseModel]) -> Any:
        if not run_id:
            return None
        run = await self.session.get(AgentRun, uuid.UUID(run_id))
        if run is None or run.output_payload is None or run.status is AgentRunStatus.FAILED:
            return None
        return model.model_validate(run.output_payload)

    async def _events(self, sym: Symbol, as_of: datetime) -> list[UpcomingEvent]:
        cfg = self.config.decision.event_window_hours
        lo, hi = as_of - timedelta(hours=cfg.before), as_of + timedelta(hours=cfg.after)
        out: list[UpcomingEvent] = []
        # Scheduled events known at as_of (retrieved on or before it).
        econ = await self.session.scalars(
            select(EconomicEvent)
            .where(
                EconomicEvent.scheduled_at >= lo,
                EconomicEvent.scheduled_at <= hi,
                EconomicEvent.retrieved_at <= as_of,
                EconomicEvent.impact == ImpactLevel.HIGH,
            )
            .order_by(EconomicEvent.scheduled_at, EconomicEvent.id)
        )
        out += [
            UpcomingEvent(
                kind="ECONOMIC",
                name=e.event_name,
                at=e.scheduled_at,
                impact=e.impact,
                key=e.currency or e.country,
            )
            for e in econ
        ]
        if sym.asset_class is AssetClass.STOCK:
            earn = await self.session.scalars(
                select(EarningsEvent)
                .where(
                    EarningsEvent.ticker == sym.ticker,
                    EarningsEvent.scheduled_at >= lo,
                    EarningsEvent.scheduled_at <= hi,
                    EarningsEvent.retrieved_at <= as_of,
                )
                .order_by(EarningsEvent.scheduled_at)
            )
            out += [
                UpcomingEvent(
                    kind="EARNINGS",
                    name=f"{e.ticker} earnings",
                    at=e.scheduled_at,
                    impact=ImpactLevel.HIGH,
                    key=e.ticker,
                )
                for e in earn
            ]
        return out

    async def build_snapshot(
        self, sym: Symbol, tf: Timeframe, as_of: datetime, ids: dict[str, str]
    ) -> DecisionSnapshot:
        last = await completed_bars(self.session, self.registry, sym, tf, as_of, 1)
        last_close = None
        if last:
            last_close = bar_end_time(sym.asset_class, tf, last[-1].ts)
        return DecisionSnapshot(
            technical=await self._output(ids.get("technical"), TechnicalOutput),
            fundamental=await self._output(ids.get("fundamental"), FundamentalOutput),
            news=await self._output(ids.get("news"), NewsSentimentOutput),
            forecast=await self._output(ids.get("forecast"), ForecastOutput),
            signal=await self._output(ids.get("signal"), SignalOutput),
            risk=await self._output(ids.get("risk"), RiskOutput),
            validated_backtest_exists=await self.latest_validated(sym, tf, as_of) is not None,
            events=await self._events(sym, as_of),
            last_bar_close=last_close,
            output_ids={k: v for k, v in ids.items() if v},
        )

    async def decide(
        self,
        ticker: str,
        tf: Timeframe,
        as_of: datetime,
        ids: dict[str, str],
        job_id: uuid.UUID | None = None,
    ) -> tuple[Recommendation, DecisionOutput]:
        as_of = ensure_utc(as_of)
        sym = await get_symbol(self.session, ticker)
        snap = await self.build_snapshot(sym, tf, as_of, ids)
        inp = DecisionInput(
            symbol=sym.ticker,
            as_of=as_of,
            asset_class=sym.asset_class,
            timeframe=tf,
            base_currency=sym.base_currency,
            quote_currency=sym.quote_currency,
        )
        agent = DecisionAgent(self.config.decision)
        out = agent.run(inp, snap)
        run = await _record(
            self.session,
            agent,
            sym.ticker,
            tf,
            as_of,
            {
                "input": inp.model_dump(mode="json"),
                "snapshot": snap.model_dump(mode="json"),
                "config": self.config.decision.model_dump(mode="json"),
            },
            out,
            job_id,
        )
        rec = Recommendation(
            id=uuid.uuid4(),
            symbol_id=sym.id,
            timeframe=tf,
            as_of=as_of,
            action=out.action,
            entry_price=out.entry_price,
            entry_type=out.entry_type,
            stop_loss=out.stop_loss,
            take_profit=[t.model_dump(mode="json") for t in out.take_profit],
            position_size=out.position_size,
            confidence_score=out.confidence_score,
            score=out.score,
            score_breakdown=[c.model_dump(mode="json") for c in out.score_breakdown],
            gates=[g.model_dump(mode="json") for g in out.gates],
            reasoning=out.reasoning,
            agent_output_ids=out.agent_output_ids,
            disclaimer=out.disclaimer,
            output=out.model_dump(mode="json"),
            agent_run_id=run.id,
            job_id=job_id,
        )
        self.session.add(rec)
        await self.session.commit()
        return rec, out

    async def replay(self, rec: Recommendation) -> dict[str, Any]:
        """Recompute a recommendation from the stored decision input and compare."""
        run = await self.session.get(AgentRun, rec.agent_run_id)
        assert run is not None
        inp = DecisionInput.model_validate(run.input_payload["input"])
        snap = DecisionSnapshot.model_validate(run.input_payload["snapshot"])
        # The stored snapshot holds the agent outputs as they were; also re-read them by id.
        fresh = await self.build_snapshot(
            await self.session.get(Symbol, rec.symbol_id),  # type: ignore[arg-type]
            rec.timeframe,
            rec.as_of,
            rec.agent_output_ids,
        )
        same_inputs = fresh.model_dump(
            exclude={"events", "validated_backtest_exists", "last_bar_close"}
        ) == snap.model_dump(exclude={"events", "validated_backtest_exists", "last_bar_close"})
        out = DecisionAgent(self.config.decision).run(inp, snap)
        recomputed = out.model_dump(mode="json")
        stored = rec.output
        # Fields added to the output after this recommendation was stored (for
        # example ``setup``) are not part of what it promised; compare the rest.
        diffs = sorted(k for k in stored if recomputed.get(k) != stored.get(k))
        return {
            "reproducible": not diffs and same_inputs,
            "differences": diffs,
            "stored_outputs_unchanged": same_inputs,
            "action": out.action,
        }

    # ------------------------------------------------------------------ reads

    async def list_recommendations(
        self,
        *,
        ticker: str | None,
        action: str | None,
        timeframe: Timeframe | None,
        start: datetime | None,
        end: datetime | None,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Recommendation, str]], int]:
        stmt = select(Recommendation, Symbol.ticker).join(
            Symbol, Symbol.id == Recommendation.symbol_id
        )
        if ticker:
            stmt = stmt.where(Symbol.ticker == ticker.upper())
        if action:
            stmt = stmt.where(Recommendation.action == action.upper())
        if timeframe:
            stmt = stmt.where(Recommendation.timeframe == timeframe)
        if start:
            stmt = stmt.where(Recommendation.as_of >= start)
        if end:
            stmt = stmt.where(Recommendation.as_of <= end)
        total = await self.session.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = await self.session.execute(
            stmt.order_by(Recommendation.as_of.desc(), Recommendation.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return [(r, t) for r, t in rows.all()], int(total or 0)

    async def list_forecasts(
        self, *, ticker: str | None, timeframe: Timeframe | None, limit: int, offset: int
    ) -> tuple[list[tuple[Forecast, str]], int]:
        stmt = select(Forecast, Symbol.ticker).join(Symbol, Symbol.id == Forecast.symbol_id)
        if ticker:
            stmt = stmt.where(Symbol.ticker == ticker.upper())
        if timeframe:
            stmt = stmt.where(Forecast.timeframe == timeframe)
        total = await self.session.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = await self.session.execute(
            stmt.order_by(Forecast.as_of.desc(), Forecast.id.desc()).limit(limit).offset(offset)
        )
        return [(f, t) for f, t in rows.all()], int(total or 0)
