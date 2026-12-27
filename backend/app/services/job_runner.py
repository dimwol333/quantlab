"""Executes jobs by type. Called from Celery tasks; testable without Celery."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.strategy.strategies import STRATEGIES
from app.core.config import Settings, YamlConfig
from app.core.enums import AssetClass, Timeframe
from app.core.timeutil import utcnow
from app.models import Job
from app.providers.http import HttpClient
from app.providers.registry import ProviderRegistry
from app.services import jobs as jobs_svc
from app.services.backtests import BacktestDataError, BacktestService, CompanionDataError
from app.services.calendars import CalendarService
from app.services.fundamentals_ingest import FundamentalsIngestService
from app.services.market_data import MarketDataService
from app.services.news import NewsService
from app.services.pipeline import PipelineDeps, new_state, run_pipeline
from app.services.symbols import active_symbols, sync_universe

logger = logging.getLogger(__name__)

Handler = Callable[["JobContext", Job], Awaitable[tuple[dict[str, Any], bool]]]


class JobContext:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        settings: Settings,
        config: YamlConfig,
        registry: ProviderRegistry,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.settings = settings
        self.config = config
        self.registry = registry
        self.clock = clock


def _dt(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


async def _ohlcv_ingest(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    p = job.params
    async with ctx.sessionmaker() as session:
        svc = MarketDataService(session, ctx.registry, ctx.config)
        result = await svc.ingest(
            p["symbol"],
            Timeframe(p["timeframe"]),
            as_of=ctx.clock(),
            start=_dt(p.get("start")),
            end=_dt(p.get("end")),
            job_id=job.id,
        )
    return result.model_dump(mode="json"), False


async def _ohlcv_update_all(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    timeframes = [Timeframe(t) for t in job.params.get("timeframes", [])] or list(
        ctx.config.market_data.timeframes
    )
    async with ctx.sessionmaker() as session:
        symbols = [(s.ticker, s.asset_class) for s in await active_symbols(session)]
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for ticker, asset_class in symbols:
        for tf in timeframes:
            if not ctx.registry.ohlcv_providers(AssetClass(asset_class), tf):
                errors.append({"symbol": ticker, "timeframe": tf.value, "error": "no provider"})
                continue
            async with ctx.sessionmaker() as session:
                try:
                    res = await MarketDataService(session, ctx.registry, ctx.config).ingest(
                        ticker, tf, as_of=ctx.clock(), job_id=job.id
                    )
                    results.append(res.model_dump(mode="json"))
                except Exception as exc:
                    logger.exception("ingest %s %s failed", ticker, tf)
                    await session.rollback()
                    errors.append({"symbol": ticker, "timeframe": tf.value, "error": str(exc)})
    failed = bool(errors) and not results
    return {"ingested": results, "errors": errors}, failed


async def _calendars_refresh(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    async with ctx.sessionmaker() as session:
        res = await CalendarService(session, ctx.registry, ctx.config).refresh(
            as_of=ctx.clock(), job_id=job.id
        )
    failed = res.economic_source is None and res.earnings_source is None
    return res.model_dump(mode="json"), failed


async def _gap_scan(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    async with ctx.sessionmaker() as session:
        series = await MarketDataService(session, ctx.registry, ctx.config).series()
    out: list[dict[str, Any]] = []
    for s in series:
        async with ctx.sessionmaker() as session:
            gaps = await MarketDataService(session, ctx.registry, ctx.config).scan_gaps(
                s.symbol, s.timeframe, as_of=ctx.clock(), job_id=job.id
            )
        out.append({"symbol": s.symbol, "timeframe": s.timeframe.value, "open_gaps": gaps})
    return {"series": out}, False


async def _universe_sync(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    async with ctx.sessionmaker() as session:
        n = await sync_universe(session, ctx.config.universe.symbols, deactivate_missing=True)
        await session.commit()
    return {"symbols": n}, False


async def _fundamentals_refresh(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    tickers: list[str] = list(job.params.get("symbols") or [])
    if not tickers:
        async with ctx.sessionmaker() as session:
            tickers = [
                s.ticker for s in await active_symbols(session) if s.asset_class is AssetClass.STOCK
            ]
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for ticker in tickers:
        async with ctx.sessionmaker() as session:
            try:
                res = await FundamentalsIngestService(
                    session, ctx.registry, ctx.config
                ).refresh_company(ticker)
                results.append(res.model_dump(mode="json"))
            except Exception as exc:
                logger.exception("fundamentals %s failed", ticker)
                await session.rollback()
                errors.append({"symbol": ticker, "error": f"{type(exc).__name__}: {exc}"})
    return {"refreshed": results, "errors": errors}, bool(errors) and not results


async def _macro_refresh(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    async with ctx.sessionmaker() as session:
        res = await FundamentalsIngestService(session, ctx.registry, ctx.config).refresh_macro(
            job.params.get("series_ids") or None
        )
    return res.model_dump(mode="json"), bool(res.errors) and not res.series


async def _news_ingest(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    async with ctx.sessionmaker() as session:
        res = await NewsService(session, ctx.registry, ctx.config, ctx.settings).ingest(
            as_of=ctx.clock(), job_id=job.id
        )
    return res.model_dump(mode="json"), False


async def _news_score(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    async with ctx.sessionmaker() as session:
        res = await NewsService(session, ctx.registry, ctx.config, ctx.settings).score_pending(
            job_id=job.id
        )
    return res.model_dump(mode="json"), not res.model_available


async def _backtest(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    p = job.params
    async with ctx.sessionmaker() as session:
        bt, result = await BacktestService(session, ctx.registry, ctx.config).run(
            strategy=p["strategy"],
            ticker=p["symbol"],
            timeframe=Timeframe(p["timeframe"]),
            as_of=ctx.clock(),
            start=_dt(p.get("start")),
            end=_dt(p.get("end")),
            grid=p.get("grid"),
            avoid_news=bool(p.get("avoid_news", False)),
            job_id=job.id,
        )
    out = result.output
    return {
        "backtest_id": str(bt.id),
        "status": out.status,
        "reasons": out.reasons,
        "best_params": out.best_params,
        "trades": len(result.trades),
    }, False


async def _set_progress(ctx: JobContext, job_id: uuid.UUID, progress: dict[str, Any]) -> None:
    async with ctx.sessionmaker() as session:
        row = await jobs_svc.get_job(session, job_id)
        if row is not None:
            row.result = progress
            await session.commit()


async def _scan(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    """Backtest every strategy on every active symbol (optionally filtered), one at a time.

    Each backtest is stored like a manual one, so the leaderboard
    (``GET /backtests/leaderboard``) ranks scan and Strategy Lab results together.
    Progress is written to the job's result while it runs.
    """
    p = job.params
    tf = Timeframe(p.get("timeframe", "1d"))
    names = list(p.get("strategies") or sorted(STRATEGIES))
    wanted = {t.upper() for t in p.get("symbols") or []}
    async with ctx.sessionmaker() as session:
        tickers = [
            s.ticker
            for s in await active_symbols(session)
            if (not p.get("asset_class") or s.asset_class.value == p["asset_class"])
            and (not wanted or s.ticker in wanted)
        ]
    total = len(tickers) * len(names)
    rows: list[dict[str, Any]] = []
    counts = {"VALIDATED": 0, "REJECTED": 0, "ERROR": 0}
    done = 0
    for ticker in tickers:
        for name in names:
            symbol_unusable = False
            try:
                async with ctx.sessionmaker() as session:
                    bt, res = await BacktestService(session, ctx.registry, ctx.config).run(
                        strategy=name,
                        ticker=ticker,
                        timeframe=tf,
                        as_of=ctx.clock(),
                        avoid_news=bool(p.get("avoid_news", False)),
                        job_id=job.id,
                    )
                status = res.output.status
                rows.append(
                    {
                        "symbol": ticker,
                        "strategy": name,
                        "status": status,
                        "backtest_id": str(bt.id),
                    }
                )
                counts[status] += 1
                done += 1
            except CompanionDataError as exc:
                # only this strategy needs the companion market
                rows.append(
                    {"symbol": ticker, "strategy": name, "status": "ERROR", "error": str(exc)}
                )
                counts["ERROR"] += 1
                done += 1
            except BacktestDataError as exc:
                # Missing data affects every strategy of this symbol: record once, move on.
                skipped = len(names) - names.index(name)
                rows.append(
                    {"symbol": ticker, "strategy": "*", "status": "ERROR", "error": str(exc)}
                )
                counts["ERROR"] += skipped
                done += skipped
                symbol_unusable = True
            except Exception as exc:  # one bad unit must not end a multi-hour scan
                logger.exception("scan %s %s %s failed", ticker, name, tf.value)
                error = f"{type(exc).__name__}: {exc}"
                rows.append({"symbol": ticker, "strategy": name, "status": "ERROR", "error": error})
                counts["ERROR"] += 1
                done += 1
            await _set_progress(
                ctx, job.id, {"timeframe": tf.value, "done": done, "total": total, **counts}
            )
            if symbol_unusable:
                break
    result = {"timeframe": tf.value, "done": done, "total": total, **counts, "rows": rows}
    return result, total > 0 and counts["ERROR"] == total


async def _pipeline(ctx: JobContext, job: Job) -> tuple[dict[str, Any], bool]:
    p = job.params
    as_of = _dt(p.get("as_of")) or ctx.clock()
    deps = PipelineDeps(ctx.sessionmaker, ctx.registry, ctx.config, ctx.settings)
    state = await run_pipeline(
        deps,
        new_state(
            p["symbol"],
            Timeframe(p["timeframe"]),
            as_of,
            portfolio_id=p.get("portfolio_id"),
            job_id=str(job.id),
        ),
    )
    return state, "recommendation_id" not in state


HANDLERS: dict[str, Handler] = {
    "ohlcv_ingest": _ohlcv_ingest,
    "ohlcv_update_all": _ohlcv_update_all,
    "calendars_refresh": _calendars_refresh,
    "gap_scan": _gap_scan,
    "universe_sync": _universe_sync,
    "fundamentals_refresh": _fundamentals_refresh,
    "macro_refresh": _macro_refresh,
    "news_ingest": _news_ingest,
    "news_score": _news_score,
    "backtest": _backtest,
    "pipeline": _pipeline,
    "scan": _scan,
}


async def execute_job(ctx: JobContext, job_id: uuid.UUID) -> Job:
    """Run a job to completion, recording status, result and error on its row."""
    async with ctx.sessionmaker() as session:
        job = await jobs_svc.get_job(session, job_id)
        if job is None:
            raise LookupError(f"job {job_id} not found")
        jobs_svc.mark_running(job)
        await session.commit()

    try:
        result, failed = await HANDLERS[job.job_type](ctx, job)
        error = "all units of work failed" if failed else None
    except Exception as exc:
        logger.exception("job %s failed", job_id)
        result, failed, error = {}, True, f"{type(exc).__name__}: {exc}"

    async with ctx.sessionmaker() as session:
        job_row = await jobs_svc.get_job(session, job_id)
        assert job_row is not None
        jobs_svc.mark_finished(job_row, result, failed=failed, error=error)
        await session.commit()
        return job_row


def build_registry(settings: Settings, config: YamlConfig, http: HttpClient) -> ProviderRegistry:
    return ProviderRegistry(settings, config, http)
