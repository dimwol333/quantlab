"""Backtest service: load data, run Agent 5, persist the results."""

from __future__ import annotations

import bisect
import uuid
from datetime import UTC, datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.strategy.agent import BacktestAgent, BacktestResult
from app.agents.strategy.models import BacktestInput, BacktestSnapshot
from app.agents.strategy.strategies import STRATEGIES, get_strategy
from app.core.config import YamlConfig
from app.core.enums import AgentRunStatus, AssetClass, Direction, FxDailyAlignment, Timeframe
from app.core.hashing import sha256_of
from app.core.market_calendar import bar_end_time
from app.core.timeutil import ensure_utc, utcnow
from app.core.version import git_commit
from app.models import (
    OHLCV,
    Backtest,
    BacktestMetric,
    EquityCurvePoint,
    Strategy,
    StrategyVersion,
    Symbol,
    TradeLog,
)
from app.providers.base import OHLCVProvider
from app.providers.registry import ProviderRegistry
from app.services.agent_runs import record_agent_run
from app.services.risk import quote_currency
from app.services.symbols import get_symbol

_CHUNK = 1000
MAX_STORED_EQUITY_POINTS = 20_000
METRIC_FIELDS = (
    "total_return",
    "cagr",
    "sharpe",
    "sortino",
    "max_drawdown",
    "profit_factor",
    "expectancy",
    "win_rate",
    "avg_r_multiple",
    "trade_count",
    "exposure_pct",
)


async def companion_series(
    session: AsyncSession,
    config: YamlConfig,
    sym: Symbol,
    tf: Timeframe,
    ts: list[datetime],
) -> tuple[str | None, dict[str, list[float | None]] | None]:
    """The configured SMT companion's high/low/close aligned to ``ts`` (None where it has
    no bar). Returns (companion ticker or None, arrays or None if it has no bars)."""
    ticker = config.backtest.smt_companions.get(sym.ticker)
    if ticker is None or not ts:
        return ticker, None
    other = await session.scalar(select(Symbol).where(Symbol.ticker == ticker))
    if other is None:
        return ticker, None
    rows = await session.execute(
        select(OHLCV.ts, OHLCV.high, OHLCV.low, OHLCV.close).where(
            OHLCV.symbol_id == other.id,
            OHLCV.timeframe == tf,
            OHLCV.ts >= ts[0],
            OHLCV.ts <= ts[-1],
        )
    )
    by_ts = {r[0]: r for r in rows.all()}
    if not by_ts:
        return ticker, None

    def col(i: int) -> list[float | None]:
        return [float(by_ts[t][i]) if t in by_ts else None for t in ts]

    return ticker, {"companion_high": col(1), "companion_low": col(2), "companion_close": col(3)}


def news_series(config: YamlConfig, sym: Symbol, timeframe: Timeframe) -> dict[str, Any]:
    """Snapshot fields with the scheduled high-impact news that counts for the symbol.

    FX up to 1h bars: every red-folder event of every currency. Slower bars: the main US
    releases only, also for crosses without the dollar (with several red events a day, a
    window of a whole 4h or daily bar around each would leave no entries).
    """
    cal = config.news_calendar
    if sym.asset_class is AssetClass.FX and cal.events and timeframe.intraday_fixed:
        until = cal.events_complete_until
        return {
            "news_ts": cal.all_times(),
            "news_start": datetime.combine(cal.coverage_start, time.min, tzinfo=UTC),
            "news_end": datetime.combine(cal.coverage_end, time.max, tzinfo=UTC),
            "news_complete_until": (
                datetime.combine(until, time.max, tzinfo=UTC) if until else None
            ),
        }
    currencies = {c for c in (sym.base_currency, quote_currency(sym)) if c}
    if sym.asset_class is AssetClass.FX:
        currencies.add("USD")
    return {
        "news_ts": cal.times_for(currencies),
        "news_start": datetime.combine(cal.coverage_start, time.min, tzinfo=UTC),
        "news_end": datetime.combine(cal.coverage_end, time.max, tzinfo=UTC),
    }


class BacktestDataError(LookupError):
    pass


class CompanionDataError(BacktestDataError):
    """The strategy's SMT companion market has no bars (only that strategy is affected)."""


def _dec(x: float) -> Decimal:
    return Decimal(repr(round(float(x), 10)))


class BacktestService:
    def __init__(
        self, session: AsyncSession, registry: ProviderRegistry, config: YamlConfig
    ) -> None:
        self.session = session
        self.registry = registry
        self.config = config

    def _alignment(self, source: str) -> FxDailyAlignment:
        try:
            provider = self.registry.get(source)
        except KeyError:
            return FxDailyAlignment.NY17
        return (
            provider.fx_daily_alignment
            if isinstance(provider, OHLCVProvider)
            else FxDailyAlignment.NY17
        )

    async def strategy_version(self, name: str) -> StrategyVersion:
        cls = type(get_strategy(name))
        strat = await self.session.scalar(select(Strategy).where(Strategy.name == name))
        if strat is None:
            strat = Strategy(name=name, description=cls.description)
            self.session.add(strat)
            await self.session.flush()
        code = cls.code_hash()
        ver = await self.session.scalar(
            select(StrategyVersion).where(
                StrategyVersion.strategy_id == strat.id,
                StrategyVersion.version == cls.version,
                StrategyVersion.code_hash == code,
            )
        )
        if ver is None:
            ver = StrategyVersion(
                strategy_id=strat.id,
                version=cls.version,
                code_hash=code,
                params_schema=cls.Params.model_json_schema(),
                default_grid=cls.grid,
            )
            self.session.add(ver)
            await self.session.flush()
        return ver

    async def _bars(
        self,
        sym: Symbol,
        tf: Timeframe,
        as_of: datetime,
        start: datetime | None,
        end: datetime | None,
    ) -> list[OHLCV]:
        stmt = select(OHLCV).where(
            OHLCV.symbol_id == sym.id, OHLCV.timeframe == tf, OHLCV.ts <= as_of
        )
        if start is not None:
            stmt = stmt.where(OHLCV.ts >= start)
        if end is not None:
            stmt = stmt.where(OHLCV.ts <= end)
        rows = list(await self.session.scalars(stmt.order_by(OHLCV.ts)))
        if rows:
            align = self._alignment(rows[0].source)
            rows = [r for r in rows if bar_end_time(sym.asset_class, tf, r.ts, align) <= as_of]
        return rows

    async def _conversion(
        self,
        quote: str,
        ts: list[datetime],
        closes: list[float],
        sym: Symbol,
        tf: Timeframe,
        as_of: datetime,
    ) -> list[float]:
        acct = self.config.backtest.account_currency
        if quote == acct:
            return [1.0] * len(ts)
        if sym.asset_class is AssetClass.FX and sym.base_currency == acct:
            return [1.0 / c for c in closes]
        for pair, invert in ((f"{quote}_{acct}", False), (f"{acct}_{quote}", True)):
            other = await self.session.scalar(select(Symbol).where(Symbol.ticker == pair))
            if other is None:
                continue
            bars = await self._bars(other, Timeframe.D1, as_of, None, None)
            if not bars:
                continue
            # rate known at each bar = the latest daily close completed by then (no lookahead)
            ends = [bar_end_time(other.asset_class, Timeframe.D1, b.ts) for b in bars]
            out: list[float] = []
            for t in ts:
                i = bisect.bisect_right(ends, t) - 1
                if i < 0:
                    i = 0  # before the first known rate: use the earliest (documented)
                v = float(bars[i].close)
                out.append(1.0 / v if invert else v)
            return out
        raise BacktestDataError(
            f"no {quote}->{acct} conversion series (need {quote}_{acct} or {acct}_{quote})"
        )

    async def run(
        self,
        *,
        strategy: str,
        ticker: str,
        timeframe: Timeframe,
        as_of: datetime,
        start: datetime | None = None,
        end: datetime | None = None,
        grid: dict[str, list[Any]] | None = None,
        avoid_news: bool = False,
        job_id: uuid.UUID | None = None,
    ) -> tuple[Backtest, BacktestResult]:
        as_of = ensure_utc(as_of)
        sym = await get_symbol(self.session, ticker)
        ver = await self.strategy_version(strategy)
        rows = await self._bars(sym, timeframe, as_of, start, end)
        if not rows:
            raise BacktestDataError(f"{sym.ticker} {timeframe}: no completed bars")
        adjusted = sym.asset_class is AssetClass.STOCK and all(
            r.adj_close is not None for r in rows
        )

        def px(r: OHLCV, f: str) -> float:
            v = getattr(r, f"adj_{f}") if adjusted else getattr(r, f)
            return float(v)

        ts = [r.ts for r in rows]
        closes = [px(r, "close") for r in rows]
        quote = quote_currency(sym)
        q2a = await self._conversion(
            quote, ts, [float(r.close) for r in rows], sym, timeframe, as_of
        )
        companion: dict[str, Any] = {}
        if type(get_strategy(strategy)).needs_companion:
            comp_ticker, comp = await companion_series(
                self.session, self.config, sym, timeframe, ts
            )
            if comp is None:
                raise CompanionDataError(
                    f"{strategy} reads a companion market for SMT: "
                    f"{comp_ticker or 'none configured'} has no {timeframe} bars "
                    "(see smt_companions in config/backtest.yaml)"
                )
            companion = {"companion_symbol": comp_ticker, **comp}
        snap = BacktestSnapshot(
            ts=ts,
            open=[px(r, "open") for r in rows],
            high=[px(r, "high") for r in rows],
            low=[px(r, "low") for r in rows],
            close=closes,
            quote_to_account=q2a,
            source=rows[-1].source,
            adjusted=adjusted,
            **companion,
            **news_series(self.config, sym, timeframe),
        )
        inp = BacktestInput(
            symbol=sym.ticker,
            as_of=as_of,
            asset_class=sym.asset_class,
            timeframe=timeframe,
            quote_currency=quote,
            account_currency=self.config.backtest.account_currency,
            strategy=strategy,
            strategy_version=f"{ver.version}+{ver.code_hash}",
            grid=grid,
            avoid_news=avoid_news,
            news_before_minutes=self.config.news_calendar.before_minutes,
            news_after_minutes=self.config.news_calendar.after_minutes,
        )
        agent = BacktestAgent(self.config.backtest, self.config.risk, self.config.technical)
        started = utcnow()
        result = agent.process(inp, snap)
        out = result.output
        cfg_payload = {
            "backtest": self.config.backtest.model_dump(mode="json"),
            "risk": self.config.risk.model_dump(mode="json"),
            "avoid_news": avoid_news,
            "news_window_minutes": [inp.news_before_minutes, inp.news_after_minutes],
        }
        run = await record_agent_run(
            self.session,
            agent_name=agent.name,
            agent_version=agent.version,
            schema_version=agent.schema_version,
            symbol=sym.ticker,
            timeframe=timeframe,
            as_of=as_of,
            input_payload={
                "input": inp.model_dump(mode="json"),
                "bars": len(ts),
                "snapshot_sha256": sha256_of(snap.model_dump(mode="json")),
                "config_sha256": sha256_of(cfg_payload),
            },
            output=out,
            status=AgentRunStatus.SUCCESS,
            started_at=started,
            finished_at=utcnow(),
            job_id=job_id,
        )
        bt = Backtest(
            id=uuid.uuid4(),
            strategy_version_id=ver.id,
            symbol_id=sym.id,
            timeframe=timeframe,
            status=out.status,
            params=out.best_params,
            grid=grid or type(get_strategy(strategy)).grid,
            config=cfg_payload,
            data_start=out.data_start,
            data_end=out.data_end,
            holdout_start=out.holdout_start,
            reasons=out.reasons,
            summary=out.model_dump(mode="json"),
            git_commit=git_commit(),
            agent_run_id=run.id,
            job_id=job_id,
        )
        self.session.add(bt)
        await self.session.flush()
        metric_rows = []
        for segment, m in (
            ("IN_SAMPLE", out.metrics_in_sample),
            ("OUT_OF_SAMPLE", out.metrics_out_of_sample),
            ("FULL", out.metrics_full),
        ):
            md = m.model_dump()
            metric_rows += [
                {
                    "backtest_id": bt.id,
                    "segment": segment,
                    "name": k,
                    "value": None if md[k] is None else float(md[k]),
                }
                for k in METRIC_FIELDS
            ]
        await self.session.execute(insert(BacktestMetric).values(metric_rows))
        trades = [
            {
                "backtest_id": bt.id,
                "seq": i,
                "segment": t.segment,
                "direction": Direction.LONG if t.direction > 0 else Direction.SHORT,
                "entry_ts": t.entry_ts,
                "exit_ts": t.exit_ts,
                "units": t.units,
                "entry_price": _dec(t.entry_price),
                "exit_price": _dec(t.exit_price),
                "stop_price": _dec(t.stop_price),
                "gross_pnl": _dec(t.gross_pnl),
                "costs": _dec(t.costs),
                "net_pnl": _dec(t.net_pnl),
                "r_multiple": t.r_multiple,
                "exit_reason": t.exit_reason,
            }
            for i, t in enumerate(result.trades)
        ]
        for i in range(0, len(trades), _CHUNK):
            await self.session.execute(insert(TradeLog).values(trades[i : i + _CHUNK]))
        # Metrics are computed on the full curve above; very long curves (5m/15m bars)
        # are stored thinned for charts: evenly spaced, keeping first, last and deepest point.
        points = list(result.equity_curve)
        if len(points) > MAX_STORED_EQUITY_POINTS:
            step = -(-len(points) // MAX_STORED_EQUITY_POINTS)
            keep = set(range(0, len(points), step)) | {len(points) - 1}
            keep.add(max(range(len(points)), key=lambda i: points[i][2]))
            points = [points[i] for i in sorted(keep)]
        curve = [
            {"backtest_id": bt.id, "ts": t, "equity": _dec(e), "drawdown": d} for t, e, d in points
        ]
        for i in range(0, len(curve), _CHUNK):
            await self.session.execute(insert(EquityCurvePoint).values(curve[i : i + _CHUNK]))
        await self.session.commit()
        return bt, result

    # ------------------------------------------------------------------ reads

    async def list_backtests(
        self,
        *,
        ticker: str | None,
        strategy: str | None,
        status: str | None,
        timeframe: Timeframe | None,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Backtest, str, str]], int]:
        stmt = (
            select(Backtest, Symbol.ticker, Strategy.name)
            .join(Symbol, Symbol.id == Backtest.symbol_id)
            .join(StrategyVersion, StrategyVersion.id == Backtest.strategy_version_id)
            .join(Strategy, Strategy.id == StrategyVersion.strategy_id)
        )
        if ticker:
            stmt = stmt.where(Symbol.ticker == ticker.upper())
        if strategy:
            stmt = stmt.where(Strategy.name == strategy)
        if status:
            stmt = stmt.where(Backtest.status == status.upper())
        if timeframe:
            stmt = stmt.where(Backtest.timeframe == timeframe)
        total = await self.session.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = await self.session.execute(
            stmt.order_by(Backtest.created_at.desc()).limit(limit).offset(offset)
        )
        return [(b, t, s) for b, t, s in rows.all()], int(total or 0)

    async def leaderboard(
        self, *, timeframe: Timeframe, asset_class: AssetClass | None, status: str | None
    ) -> list[dict[str, Any]]:
        """Latest backtest per (symbol, strategy, news filter) on ``timeframe``, best first.

        Only active symbols are ranked (symbols dropped from the universe keep their
        backtests, which stay visible in the backtest list).

        Ranked by: VALIDATED before REJECTED, then validation checks passed, then
        holdout (out-of-sample) Sharpe.
        """
        filtered = func.coalesce(Backtest.config["avoid_news"].as_boolean(), False)
        stmt = (
            select(Backtest, Symbol.ticker, Symbol.asset_class, Strategy.name)
            .join(Symbol, Symbol.id == Backtest.symbol_id)
            .join(StrategyVersion, StrategyVersion.id == Backtest.strategy_version_id)
            .join(Strategy, Strategy.id == StrategyVersion.strategy_id)
            .where(Backtest.timeframe == timeframe, Symbol.is_active.is_(True))
            .distinct(Backtest.symbol_id, Strategy.id, filtered)
            .order_by(Backtest.symbol_id, Strategy.id, filtered, Backtest.created_at.desc())
        )
        if asset_class is not None:
            stmt = stmt.where(Symbol.asset_class == asset_class)
        entries: list[dict[str, Any]] = []
        for bt, ticker, ac, name in (await self.session.execute(stmt)).all():
            if status and bt.status != status.upper():
                continue
            out = bt.summary
            checks = out.get("checks", [])
            oos = out.get("metrics_out_of_sample", {})
            ins = out.get("metrics_in_sample", {})
            entries.append(
                {
                    "backtest_id": bt.id,
                    "symbol": ticker,
                    "asset_class": ac,
                    "strategy": name,
                    "timeframe": bt.timeframe,
                    "status": bt.status,
                    "checks_passed": sum(1 for c in checks if c.get("passed")),
                    "checks_total": len(checks),
                    "failed_checks": [c["name"] for c in checks if not c.get("passed")],
                    "oos_sharpe": oos.get("sharpe"),
                    "oos_total_return": oos.get("total_return"),
                    "oos_trades": oos.get("trade_count"),
                    "is_trades": ins.get("trade_count"),
                    "deflated_sharpe": out.get("deflated_sharpe"),
                    "avoid_news": bool(bt.config.get("avoid_news", False)),
                    "params": bt.params,
                    "data_end": bt.data_end,
                    "created_at": bt.created_at,
                }
            )
        entries.sort(
            key=lambda e: (
                e["status"] != "VALIDATED",
                -e["checks_passed"],
                -(e["oos_sharpe"] if e["oos_sharpe"] is not None else float("-inf")),
            )
        )
        return entries

    async def get(self, backtest_id: uuid.UUID) -> tuple[Backtest, str, str] | None:
        row = (
            await self.session.execute(
                select(Backtest, Symbol.ticker, Strategy.name)
                .join(Symbol, Symbol.id == Backtest.symbol_id)
                .join(StrategyVersion, StrategyVersion.id == Backtest.strategy_version_id)
                .join(Strategy, Strategy.id == StrategyVersion.strategy_id)
                .where(Backtest.id == backtest_id)
            )
        ).first()
        return None if row is None else (row[0], row[1], row[2])

    async def trades(
        self, backtest_id: uuid.UUID, limit: int, offset: int
    ) -> tuple[list[TradeLog], int]:
        base = select(TradeLog).where(TradeLog.backtest_id == backtest_id)
        total = await self.session.scalar(select(func.count()).select_from(base.subquery()))
        rows = await self.session.scalars(base.order_by(TradeLog.seq).limit(limit).offset(offset))
        return list(rows), int(total or 0)

    async def equity(
        self, backtest_id: uuid.UUID, limit: int, offset: int
    ) -> tuple[list[EquityCurvePoint], int]:
        base = select(EquityCurvePoint).where(EquityCurvePoint.backtest_id == backtest_id)
        total = await self.session.scalar(select(func.count()).select_from(base.subquery()))
        rows = await self.session.scalars(
            base.order_by(EquityCurvePoint.ts).limit(limit).offset(offset)
        )
        return list(rows), int(total or 0)

    async def equity_overview(
        self, backtest_id: uuid.UUID, max_points: int
    ) -> tuple[list[EquityCurvePoint], int]:
        """The whole curve thinned to about ``max_points`` evenly spaced points, always
        keeping the first and last point and the deepest drawdown (for charts)."""
        rows = list(
            await self.session.scalars(
                select(EquityCurvePoint)
                .where(EquityCurvePoint.backtest_id == backtest_id)
                .order_by(EquityCurvePoint.ts)
            )
        )
        n = len(rows)
        if n <= max_points:
            return rows, n
        step = -(-n // max_points)  # ceil
        keep = set(range(0, n, step)) | {n - 1}
        keep.add(max(range(n), key=lambda i: rows[i].drawdown))
        return [rows[i] for i in sorted(keep)], n


def strategy_catalog() -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "version": cls.version,
            "code_hash": cls.code_hash(),
            "description": cls.description,
            "params_schema": cls.Params.model_json_schema(),
            "default_grid": cls.grid,
            "grid_combinations": len(cls.combinations()),
        }
        for name, cls in sorted(STRATEGIES.items())
    ]
