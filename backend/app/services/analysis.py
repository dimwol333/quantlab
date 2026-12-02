"""Runs Agents 2 and 3 on point-in-time snapshots read from the database."""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.fundamental.agent import FundamentalAgent
from app.agents.fundamental.models import (
    FactPoint,
    FundamentalInput,
    FundamentalOutput,
    FxFundamentalSnapshot,
    MacroPoint,
    PricePoint,
    StockFundamentalSnapshot,
)
from app.agents.technical.agent import TechnicalAgent, compute_indicator_series
from app.agents.technical.models import PriceBar, TechnicalInput, TechnicalOutput, TechnicalSnapshot
from app.core.config import YamlConfig
from app.core.enums import AgentRunStatus, AssetClass, FxDailyAlignment, Timeframe, VolumeType
from app.core.hashing import sha256_of
from app.core.market_calendar import bar_end_time, expected_bar_starts
from app.core.symbols import price_decimals
from app.core.timeutil import NEW_YORK, ensure_utc, utcnow
from app.models import OHLCV, AgentRun, Fundamental, IndicatorValues, MacroObservation, Symbol
from app.providers.base import OHLCVProvider
from app.providers.registry import ProviderRegistry
from app.services.agent_runs import record_agent_run
from app.services.symbols import get_symbol

_CHUNK = 500


class NoDataError(LookupError):
    pass


class AnalysisService:
    def __init__(
        self, session: AsyncSession, registry: ProviderRegistry, config: YamlConfig
    ) -> None:
        self.session = session
        self.registry = registry
        self.config = config

    # ------------------------------------------------------------------ helpers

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

    async def _completed_bars(
        self, symbol: Symbol, timeframe: Timeframe, as_of: datetime, limit: int
    ) -> list[OHLCV]:
        rows = list(
            await self.session.scalars(
                select(OHLCV)
                .where(
                    OHLCV.symbol_id == symbol.id, OHLCV.timeframe == timeframe, OHLCV.ts <= as_of
                )
                .order_by(OHLCV.ts.desc())
                .limit(limit + 5)
            )
        )
        if not rows:
            return []
        alignment = self._alignment(rows[0].source)
        done = [
            r for r in rows if bar_end_time(symbol.asset_class, timeframe, r.ts, alignment) <= as_of
        ]
        return list(reversed(done[:limit]))

    async def _record(
        self,
        agent_name: str,
        version: str,
        schema: str,
        symbol: str,
        timeframe: Timeframe | None,
        as_of: datetime,
        payload: dict[str, Any],
        output: Any,
        error: str | None,
        started: datetime,
        job_id: uuid.UUID | None,
    ) -> AgentRun:
        run = await record_agent_run(
            self.session,
            agent_name=agent_name,
            agent_version=version,
            schema_version=schema,
            symbol=symbol,
            timeframe=timeframe,
            as_of=as_of,
            input_payload=payload,
            output=output,
            status=AgentRunStatus.FAILED if error else AgentRunStatus.SUCCESS,
            started_at=started,
            finished_at=utcnow(),
            error=error,
            job_id=job_id,
        )
        await self.session.commit()
        return run

    # ------------------------------------------------------------------ technical

    async def run_technical(
        self, ticker: str, timeframe: Timeframe, as_of: datetime, job_id: uuid.UUID | None = None
    ) -> tuple[AgentRun, TechnicalOutput]:
        as_of = ensure_utc(as_of)
        cfg = self.config.technical
        symbol = await get_symbol(self.session, ticker)
        started = utcnow()
        rows = await self._completed_bars(symbol, timeframe, as_of, cfg.lookback_bars)
        agent = TechnicalAgent(cfg)
        md_run = await self.session.scalar(
            select(AgentRun.id)
            .where(
                AgentRun.agent_name == "market_data",
                AgentRun.symbol == symbol.ticker,
                AgentRun.timeframe == timeframe,
                AgentRun.as_of <= as_of,
                AgentRun.status != AgentRunStatus.FAILED,
            )
            .order_by(AgentRun.as_of.desc())
            .limit(1)
        )
        inp = TechnicalInput(
            symbol=symbol.ticker,
            as_of=as_of,
            asset_class=symbol.asset_class,
            timeframe=timeframe,
            market_data_run_id=md_run,
        )
        if not rows:
            await self._record(
                agent.name,
                agent.version,
                agent.schema_version,
                symbol.ticker,
                timeframe,
                as_of,
                {"input": inp.model_dump(mode="json")},
                None,
                "no completed bars at as_of",
                started,
                job_id,
            )
            raise NoDataError(f"{symbol.ticker} {timeframe}: no completed bars at {as_of}")

        adjusted = symbol.asset_class is AssetClass.STOCK and all(
            r.adj_close is not None for r in rows
        )
        bars = [
            PriceBar(
                ts=r.ts,
                open=(r.adj_open if adjusted and r.adj_open is not None else r.open),
                high=(r.adj_high if adjusted and r.adj_high is not None else r.high),
                low=(r.adj_low if adjusted and r.adj_low is not None else r.low),
                close=(r.adj_close if adjusted and r.adj_close is not None else r.close),
                volume=r.volume,
            )
            for r in rows
        ]
        source = rows[-1].source
        expected = expected_bar_starts(
            symbol.asset_class, timeframe, rows[0].ts, rows[-1].ts, self._alignment(source)
        )
        snapshot = TechnicalSnapshot(
            bars=bars,
            source=source,
            volume_type=VolumeType(rows[-1].volume_type),
            adjusted=adjusted,
            price_decimals=price_decimals(symbol.asset_class, symbol.ticker, float(bars[-1].close)),
            missing_bars_in_window=max(0, len(expected) - len(bars)),
            session_keys=[b.ts.astimezone(NEW_YORK).date().isoformat() for b in bars],
        )
        payload = {
            "input": inp.model_dump(mode="json"),
            "snapshot": {
                "source": source,
                "adjusted": adjusted,
                "bars": len(bars),
                "first_ts": bars[0].ts.isoformat(),
                "last_ts": bars[-1].ts.isoformat(),
                "bars_sha256": sha256_of([b.model_dump(mode="json") for b in bars]),
                "missing_bars_in_window": snapshot.missing_bars_in_window,
                "price_decimals": snapshot.price_decimals,
            },
            "config_sha256": sha256_of(cfg.model_dump(mode="json")),
        }
        try:
            output = agent.run(inp, snapshot)
        except ValueError as exc:
            await self._record(
                agent.name,
                agent.version,
                agent.schema_version,
                symbol.ticker,
                timeframe,
                as_of,
                payload,
                None,
                str(exc),
                started,
                job_id,
            )
            raise
        await self._store_indicators(symbol, timeframe, snapshot, adjusted)
        run = await self._record(
            agent.name,
            agent.version,
            agent.schema_version,
            symbol.ticker,
            timeframe,
            as_of,
            payload,
            output,
            None,
            started,
            job_id,
        )
        return run, output

    def indicator_params_hash(self) -> str:
        return sha256_of(self.config.technical.indicators.model_dump(mode="json"))[:16]

    async def _store_indicators(
        self, symbol: Symbol, timeframe: Timeframe, snapshot: TechnicalSnapshot, adjusted: bool
    ) -> None:
        series = compute_indicator_series(
            snapshot, self.config.technical, symbol.asset_class, timeframe
        )
        params = self.indicator_params_hash()
        rows = []
        for i, bar in enumerate(snapshot.bars):
            values = {
                k: (None if math.isnan(float(v[i])) else round(float(v[i]), 10))
                for k, v in series.items()
            }
            rows.append(
                {
                    "symbol_id": symbol.id,
                    "timeframe": timeframe,
                    "ts": bar.ts,
                    "params_hash": params,
                    "adjusted": adjusted,
                    "values": values,
                }
            )
        for i in range(0, len(rows), _CHUNK):
            stmt = insert(IndicatorValues).values(rows[i : i + _CHUNK])
            stmt = stmt.on_conflict_do_update(
                index_elements=["symbol_id", "timeframe", "ts", "params_hash"],
                set_={
                    "values": stmt.excluded["values"],
                    "adjusted": stmt.excluded.adjusted,
                    "computed_at": func.now(),
                },
            )
            await self.session.execute(stmt)

    async def indicator_rows(
        self,
        ticker: str,
        timeframe: Timeframe,
        start: datetime | None,
        end: datetime | None,
        limit: int,
        offset: int,
    ) -> tuple[list[IndicatorValues], int]:
        symbol = await get_symbol(self.session, ticker)
        conds = [
            IndicatorValues.symbol_id == symbol.id,
            IndicatorValues.timeframe == timeframe,
            IndicatorValues.params_hash == self.indicator_params_hash(),
        ]
        if start is not None:
            conds.append(IndicatorValues.ts >= start)
        if end is not None:
            conds.append(IndicatorValues.ts <= end)
        total = await self.session.scalar(
            select(func.count()).select_from(IndicatorValues).where(*conds)
        )
        rows = await self.session.scalars(
            select(IndicatorValues)
            .where(*conds)
            .order_by(IndicatorValues.ts)
            .limit(limit)
            .offset(offset)
        )
        return list(rows), int(total or 0)

    # ------------------------------------------------------------------ fundamental

    async def run_fundamental(
        self, ticker: str, as_of: datetime, job_id: uuid.UUID | None = None
    ) -> tuple[AgentRun, FundamentalOutput]:
        as_of = ensure_utc(as_of)
        symbol = await get_symbol(self.session, ticker)
        agent = FundamentalAgent(self.config.fundamental, self.config.macro)
        inp = FundamentalInput(symbol=symbol.ticker, as_of=as_of, asset_class=symbol.asset_class)
        started = utcnow()
        snapshot: StockFundamentalSnapshot | FxFundamentalSnapshot
        if symbol.asset_class is AssetClass.STOCK:
            snapshot = await self._stock_snapshot(symbol, as_of)
            fingerprint = {
                "facts": len(snapshot.facts),
                "prices": len(snapshot.prices),
                "facts_sha256": sha256_of([f.model_dump(mode="json") for f in snapshot.facts]),
            }
        else:
            snapshot = await self._fx_snapshot(symbol, as_of)
            fingerprint = {
                sid: {
                    "points": len(pts),
                    "sha256": sha256_of([p.model_dump(mode="json") for p in pts]),
                }
                for sid, pts in sorted(snapshot.observations.items())
            }
        payload = {
            "input": inp.model_dump(mode="json"),
            "snapshot": fingerprint,
            "config_sha256": sha256_of(
                [
                    self.config.fundamental.model_dump(mode="json"),
                    self.config.macro.model_dump(mode="json"),
                ]
            ),
        }
        try:
            output = agent.run(inp, snapshot)
        except ValueError as exc:
            await self._record(
                agent.name,
                agent.version,
                agent.schema_version,
                symbol.ticker,
                None,
                as_of,
                payload,
                None,
                str(exc),
                started,
                job_id,
            )
            raise
        run = await self._record(
            agent.name,
            agent.version,
            agent.schema_version,
            symbol.ticker,
            None,
            as_of,
            payload,
            output,
            None,
            started,
            job_id,
        )
        return run, output

    async def _stock_snapshot(self, symbol: Symbol, as_of: datetime) -> StockFundamentalSnapshot:
        concepts = {c for lst in self.config.fundamental.stocks.concepts.values() for c in lst}
        facts = await self.session.scalars(
            select(Fundamental)
            .where(
                Fundamental.symbol_id == symbol.id,
                Fundamental.published_at <= as_of,
                Fundamental.concept.in_(concepts),
            )
            .order_by(
                Fundamental.concept,
                Fundamental.period_end,
                Fundamental.published_at,
                Fundamental.accession,
                Fundamental.unit,
            )
        )
        points = [
            FactPoint(
                concept=f.concept,
                unit=f.unit,
                period_start=f.period_start,
                period_end=f.period_end,
                form=f.form,
                value=f.value,
                accession=f.accession,
                filed_at=f.published_at,
            )
            for f in facts
        ]
        horizon = as_of - timedelta(days=366 * (self.config.fundamental.stocks.history_years + 2))
        bars = await self.session.scalars(
            select(OHLCV)
            .where(
                OHLCV.symbol_id == symbol.id,
                OHLCV.timeframe == Timeframe.D1,
                OHLCV.ts >= horizon,
                OHLCV.ts <= as_of,
            )
            .order_by(OHLCV.ts)
        )
        prices = [
            PricePoint(ts=end, close=b.close)
            for b in bars
            if (end := bar_end_time(AssetClass.STOCK, Timeframe.D1, b.ts)) <= as_of
        ]
        return StockFundamentalSnapshot(facts=points, prices=prices)

    async def _fx_snapshot(self, symbol: Symbol, as_of: datetime) -> FxFundamentalSnapshot:
        base, quote = symbol.base_currency or "", symbol.quote_currency or ""
        ids: set[str] = set()
        for cur in (base, quote):
            cfg = self.config.macro.currencies.get(cur)
            if cfg is not None:
                ids.update(sc.series_id for sc in cfg.series().values())
        rows = await self.session.scalars(
            select(MacroObservation)
            .where(MacroObservation.series_id.in_(ids), MacroObservation.published_at <= as_of)
            .order_by(
                MacroObservation.series_id,
                MacroObservation.observation_date,
                MacroObservation.published_at,
            )
        )
        obs: dict[str, list[MacroPoint]] = {sid: [] for sid in sorted(ids)}
        for r in rows:
            obs[r.series_id].append(
                MacroPoint(
                    series_id=r.series_id,
                    observation_date=r.observation_date,
                    value=r.value,
                    published_at=r.published_at,
                )
            )
        return FxFundamentalSnapshot(base=base, quote=quote, observations=obs)

    # ------------------------------------------------------------------ reads

    async def latest_run(
        self, agent_name: str, ticker: str, timeframe: Timeframe | None
    ) -> AgentRun | None:
        stmt = select(AgentRun).where(
            AgentRun.agent_name == agent_name,
            AgentRun.symbol == ticker.upper(),
            AgentRun.status == AgentRunStatus.SUCCESS,
        )
        if timeframe is not None:
            stmt = stmt.where(AgentRun.timeframe == timeframe)
        run: AgentRun | None = await self.session.scalar(
            stmt.order_by(AgentRun.as_of.desc(), AgentRun.started_at.desc()).limit(1)
        )
        return run
