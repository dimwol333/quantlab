"""Market data ingestion (fetch -> Agent 1 -> persist) and read queries."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.market_data.agent import MarketDataAgent, bars_fingerprint
from app.agents.market_data.models import (
    Bar,
    MarketDataInput,
    MarketDataOutput,
    MarketDataSnapshot,
    RawBar,
)
from app.core.config import YamlConfig
from app.core.enums import AgentRunStatus, AssetClass, Timeframe, VolumeType
from app.core.timeutil import ensure_utc, utcnow
from app.models import OHLCV, CorporateAction, DataGap, Symbol
from app.providers.base import (
    CorporateActionRecord,
    OHLCVBatch,
    OHLCVProvider,
    ProviderError,
    ProviderUnavailableError,
)
from app.providers.registry import ProviderRegistry
from app.services.agent_runs import record_agent_run
from app.services.symbols import get_symbol

logger = logging.getLogger(__name__)
_CHUNK = 1000


class IngestResult(BaseModel):
    symbol: str
    timeframe: Timeframe
    source: str
    agent_run_id: uuid.UUID
    window_start: datetime
    window_end: datetime
    bars_received: int
    bars_accepted: int
    bars_rejected: int
    bars_written: int
    open_gaps_in_window: int
    new_corporate_actions: int
    adjustment_refresh: bool
    warnings: list[str]


class SeriesInfo(BaseModel):
    symbol: str
    asset_class: AssetClass
    timeframe: Timeframe
    source: str
    bar_count: int
    first_ts: datetime
    last_ts: datetime
    open_gaps: int


@dataclass(slots=True)
class _SeriesState:
    first_ts: datetime | None = None
    last_ts: datetime | None = None
    source: str | None = None


class MarketDataService:
    def __init__(
        self,
        session: AsyncSession,
        registry: ProviderRegistry,
        config: YamlConfig,
        agent: MarketDataAgent | None = None,
    ) -> None:
        self.session = session
        self.registry = registry
        self.config = config
        self.agent = agent or MarketDataAgent()

    # ------------------------------------------------------------------ state

    async def _series_state(self, symbol_id: int, timeframe: Timeframe) -> _SeriesState:
        row = (
            await self.session.execute(
                select(func.min(OHLCV.ts), func.max(OHLCV.ts)).where(
                    OHLCV.symbol_id == symbol_id, OHLCV.timeframe == timeframe
                )
            )
        ).one()
        state = _SeriesState(first_ts=row[0], last_ts=row[1])
        if state.last_ts is not None:
            state.source = await self.session.scalar(
                select(OHLCV.source).where(
                    OHLCV.symbol_id == symbol_id,
                    OHLCV.timeframe == timeframe,
                    OHLCV.ts == state.last_ts,
                )
            )
        return state

    async def _stored_ts(
        self, symbol_id: int, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[datetime]:
        rows = await self.session.scalars(
            select(OHLCV.ts)
            .where(
                OHLCV.symbol_id == symbol_id,
                OHLCV.timeframe == timeframe,
                OHLCV.ts >= start,
                OHLCV.ts <= end,
            )
            .order_by(OHLCV.ts)
        )
        return list(rows)

    def _candidates(
        self, symbol: Symbol, timeframe: Timeframe, source: str | None
    ) -> list[OHLCVProvider]:
        providers = self.registry.ohlcv_providers(symbol.asset_class, timeframe)
        if source is not None:
            providers = [p for p in providers if p.name == source]
            if not providers:
                raise ProviderUnavailableError(
                    f"{symbol.ticker} {timeframe}: series was built from {source!r}, which is "
                    "not enabled; refusing to mix data sources in one series"
                )
        if not providers:
            raise ProviderUnavailableError(
                f"no enabled OHLCV provider for {symbol.asset_class} {timeframe}"
            )
        return providers

    # ------------------------------------------------------------------ ingest

    async def ingest(
        self,
        ticker: str,
        timeframe: Timeframe,
        *,
        as_of: datetime,
        start: datetime | None = None,
        end: datetime | None = None,
        job_id: uuid.UUID | None = None,
        allow_adjustment_refresh: bool = True,
    ) -> IngestResult:
        as_of = ensure_utc(as_of)
        symbol = await get_symbol(self.session, ticker)
        state = await self._series_state(symbol.id, timeframe)
        providers = self._candidates(symbol, timeframe, state.source)

        window_end = min(ensure_utc(end), as_of) if end else as_of
        if start is not None:
            window_start = ensure_utc(start)
        elif state.last_ts is not None:
            overlap = self.config.market_data.incremental_overlap_bars * timeframe.duration
            window_start = state.last_ts - overlap
        else:
            days = self.config.market_data.backfill_lookback_days[symbol.asset_class][timeframe]
            window_start = as_of - timedelta(days=days)
        if window_start > window_end:
            raise ValueError("start must be before end")

        inp = MarketDataInput(
            symbol=symbol.ticker,
            as_of=as_of,
            asset_class=symbol.asset_class,
            timeframe=timeframe,
            window_start=window_start,
            window_end=window_end,
        )
        started = utcnow()
        batch, provider, skipped = await self._fetch(providers, symbol, timeframe, inp)
        if batch is None or provider is None:
            message = "; ".join(skipped) or "no provider"
            await self._record_failure(inp, started, message, job_id)
            raise ProviderUnavailableError(message)

        existing = await self._stored_ts(symbol.id, timeframe, window_start, window_end)
        snapshot = MarketDataSnapshot(
            source=provider.name,
            volume_type=provider.volume_type,
            fx_daily_alignment=provider.fx_daily_alignment,
            raw_bars=batch.bars,
            existing_ts=existing,
            provider_warnings=skipped + batch.warnings,
        )
        result = self.agent.process(inp, snapshot)
        output = result.output

        written = await self._upsert_bars(symbol, timeframe, provider, result.accepted_bars)
        new_actions = await self._upsert_actions(symbol, provider.name, batch.corporate_actions)
        open_gaps = await self._sync_gaps(symbol.id, timeframe, provider.name, output)

        run = await record_agent_run(
            self.session,
            agent_name=self.agent.name,
            agent_version=self.agent.version,
            schema_version=self.agent.schema_version,
            symbol=symbol.ticker,
            timeframe=timeframe,
            as_of=as_of,
            input_payload=_input_payload(inp, snapshot),
            output=output,
            status=AgentRunStatus.PARTIAL if output.bars_rejected else AgentRunStatus.SUCCESS,
            started_at=started,
            finished_at=utcnow(),
            job_id=job_id,
        )
        await self.session.commit()

        refreshed = False
        if (
            new_actions
            and allow_adjustment_refresh
            and state.first_ts is not None
            and state.first_ts < window_start
        ):
            # A new split/dividend changes every earlier adjusted price.
            logger.info("%s: new corporate action, refreshing adjusted history", ticker)
            await self.ingest(
                ticker,
                timeframe,
                as_of=as_of,
                start=state.first_ts,
                end=window_end,
                job_id=job_id,
                allow_adjustment_refresh=False,
            )
            refreshed = True

        return IngestResult(
            symbol=symbol.ticker,
            timeframe=timeframe,
            source=provider.name,
            agent_run_id=run.id,
            window_start=window_start,
            window_end=window_end,
            bars_received=output.bars_received,
            bars_accepted=output.bars_accepted,
            bars_rejected=output.bars_rejected,
            bars_written=written,
            open_gaps_in_window=open_gaps,
            new_corporate_actions=new_actions,
            adjustment_refresh=refreshed,
            warnings=output.warnings,
        )

    async def _fetch(
        self,
        providers: list[OHLCVProvider],
        symbol: Symbol,
        timeframe: Timeframe,
        inp: MarketDataInput,
    ) -> tuple[OHLCVBatch | None, OHLCVProvider | None, list[str]]:
        skipped: list[str] = []
        for provider in providers:
            try:
                batch = await provider.fetch_ohlcv(
                    symbol.ticker, symbol.asset_class, timeframe, inp.window_start, inp.window_end
                )
            except ProviderUnavailableError as exc:
                logger.warning("provider %s unavailable: %s", provider.name, exc)
                skipped.append(f"{provider.name} unavailable: {exc}")
                continue
            except ProviderError as exc:
                logger.warning("provider %s failed: %s", provider.name, exc)
                skipped.append(f"{provider.name} failed: {exc}")
                continue
            return batch, provider, skipped
        return None, None, skipped

    async def _record_failure(
        self, inp: MarketDataInput, started: datetime, error: str, job_id: uuid.UUID | None
    ) -> None:
        await record_agent_run(
            self.session,
            agent_name=self.agent.name,
            agent_version=self.agent.version,
            schema_version=self.agent.schema_version,
            symbol=inp.symbol,
            timeframe=inp.timeframe,
            as_of=inp.as_of,
            input_payload={"input": inp.model_dump(mode="json")},
            output=None,
            status=AgentRunStatus.FAILED,
            started_at=started,
            finished_at=utcnow(),
            error=error,
            job_id=job_id,
        )
        await self.session.commit()

    async def _upsert_bars(
        self, symbol: Symbol, timeframe: Timeframe, provider: OHLCVProvider, bars: list[RawBar]
    ) -> int:
        written = 0
        for i in range(0, len(bars), _CHUNK):
            rows = [
                {
                    "symbol_id": symbol.id,
                    "timeframe": timeframe,
                    "ts": b.ts,
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "adj_open": b.adj_open,
                    "adj_high": b.adj_high,
                    "adj_low": b.adj_low,
                    "adj_close": b.adj_close,
                    "volume": b.volume,
                    "volume_type": provider.volume_type,
                    "source": provider.name,
                }
                for b in bars[i : i + _CHUNK]
            ]
            stmt = insert(OHLCV).values(rows)
            cols = [
                "open",
                "high",
                "low",
                "close",
                "adj_open",
                "adj_high",
                "adj_low",
                "adj_close",
                "volume",
                "volume_type",
                "source",
            ]
            stmt = stmt.on_conflict_do_update(
                index_elements=["symbol_id", "timeframe", "ts"],
                set_={**{c: stmt.excluded[c] for c in cols}, "ingested_at": func.now()},
            )
            await self.session.execute(stmt)
            written += len(rows)
        return written

    async def _upsert_actions(
        self, symbol: Symbol, source: str, actions: list[CorporateActionRecord]
    ) -> int:
        if not actions:
            return 0
        stmt = (
            insert(CorporateAction)
            .values(
                [
                    {
                        "symbol_id": symbol.id,
                        "ex_date": a.ex_date,
                        "action_type": a.action_type,
                        "value": a.value,
                        "source": source,
                    }
                    for a in actions
                ]
            )
            .on_conflict_do_nothing(index_elements=["symbol_id", "ex_date", "action_type"])
            .returning(CorporateAction.id)
        )
        return len((await self.session.execute(stmt)).all())

    async def _sync_gaps(
        self, symbol_id: int, timeframe: Timeframe, source: str, output: MarketDataOutput
    ) -> int:
        now = utcnow()
        starts = [g.start for g in output.gaps]
        for gap in output.gaps:
            stmt = insert(DataGap).values(
                symbol_id=symbol_id,
                timeframe=timeframe,
                gap_start=gap.start,
                gap_end=gap.end,
                missing_bars=gap.missing_bars,
                source=source,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["symbol_id", "timeframe", "gap_start"],
                set_={
                    "gap_end": stmt.excluded.gap_end,
                    "missing_bars": stmt.excluded.missing_bars,
                    "resolved_at": None,
                },
            )
            await self.session.execute(stmt)
        resolve = (
            update(DataGap)
            .where(
                DataGap.symbol_id == symbol_id,
                DataGap.timeframe == timeframe,
                DataGap.resolved_at.is_(None),
                DataGap.gap_start >= output.window_start,
                DataGap.gap_start <= output.window_end,
            )
            .values(resolved_at=now)
        )
        if starts:
            resolve = resolve.where(DataGap.gap_start.not_in(starts))
        await self.session.execute(resolve)
        return len(starts)

    # ------------------------------------------------------------------ gap scan

    async def scan_gaps(
        self, ticker: str, timeframe: Timeframe, *, as_of: datetime, job_id: uuid.UUID | None = None
    ) -> int:
        """Re-run gap detection over the whole stored series. Returns open gaps."""
        symbol = await get_symbol(self.session, ticker)
        state = await self._series_state(symbol.id, timeframe)
        if state.first_ts is None or state.last_ts is None or state.source is None:
            return 0
        provider = self.registry.get(state.source)
        assert isinstance(provider, OHLCVProvider)
        inp = MarketDataInput(
            symbol=symbol.ticker,
            as_of=as_of,
            asset_class=symbol.asset_class,
            timeframe=timeframe,
            window_start=state.first_ts,
            window_end=state.last_ts,
        )
        snapshot = MarketDataSnapshot(
            source=state.source,
            volume_type=provider.volume_type,
            fx_daily_alignment=provider.fx_daily_alignment,
            raw_bars=[],
            existing_ts=await self._stored_ts(symbol.id, timeframe, state.first_ts, state.last_ts),
        )
        started = utcnow()
        output = self.agent.run(inp, snapshot)
        open_gaps = await self._sync_gaps(symbol.id, timeframe, state.source, output)
        await record_agent_run(
            self.session,
            agent_name=self.agent.name,
            agent_version=self.agent.version,
            schema_version=self.agent.schema_version,
            symbol=symbol.ticker,
            timeframe=timeframe,
            as_of=as_of,
            input_payload=_input_payload(inp, snapshot),
            output=output,
            status=AgentRunStatus.SUCCESS,
            started_at=started,
            finished_at=utcnow(),
            job_id=job_id,
        )
        await self.session.commit()
        return open_gaps

    # ------------------------------------------------------------------ queries

    async def list_bars(
        self,
        ticker: str,
        timeframe: Timeframe,
        *,
        start: datetime | None,
        end: datetime | None,
        adjusted: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[Bar], int]:
        symbol = await get_symbol(self.session, ticker)
        conds = [OHLCV.symbol_id == symbol.id, OHLCV.timeframe == timeframe]
        if start is not None:
            conds.append(OHLCV.ts >= start)
        if end is not None:
            conds.append(OHLCV.ts <= end)
        total = await self.session.scalar(select(func.count()).select_from(OHLCV).where(*conds))
        rows = await self.session.scalars(
            select(OHLCV).where(*conds).order_by(OHLCV.ts).limit(limit).offset(offset)
        )
        return [_to_bar(symbol.ticker, r, adjusted) for r in rows], int(total or 0)

    async def series(self) -> list[SeriesInfo]:
        open_gaps = (
            select(DataGap.symbol_id, DataGap.timeframe, func.count().label("n"))
            .where(DataGap.resolved_at.is_(None))
            .group_by(DataGap.symbol_id, DataGap.timeframe)
            .subquery()
        )
        agg = (
            select(
                OHLCV.symbol_id,
                OHLCV.timeframe,
                func.count().label("bars"),
                func.min(OHLCV.ts).label("first_ts"),
                func.max(OHLCV.ts).label("last_ts"),
                func.max(OHLCV.source).label("source"),
            )
            .group_by(OHLCV.symbol_id, OHLCV.timeframe)
            .subquery()
        )
        stmt = (
            select(Symbol.ticker, Symbol.asset_class, agg, func.coalesce(open_gaps.c.n, 0))
            .join(agg, agg.c.symbol_id == Symbol.id)
            .outerjoin(
                open_gaps,
                and_(
                    open_gaps.c.symbol_id == agg.c.symbol_id,
                    open_gaps.c.timeframe == agg.c.timeframe,
                ),
            )
            .order_by(Symbol.ticker, agg.c.timeframe)
        )
        out: list[SeriesInfo] = []
        for row in (await self.session.execute(stmt)).all():
            out.append(
                SeriesInfo(
                    symbol=row[0],
                    asset_class=row[1],
                    timeframe=row.timeframe,
                    source=row.source,
                    bar_count=row.bars,
                    first_ts=row.first_ts,
                    last_ts=row.last_ts,
                    open_gaps=row[-1],
                )
            )
        return out


def _input_payload(inp: MarketDataInput, snapshot: MarketDataSnapshot) -> dict[str, Any]:
    """Audit record of what the agent saw. Bars are fingerprinted, not copied."""
    return {
        "input": inp.model_dump(mode="json"),
        "snapshot": {
            "source": snapshot.source,
            "volume_type": snapshot.volume_type.value,
            "fx_daily_alignment": snapshot.fx_daily_alignment.value,
            "raw_bar_count": len(snapshot.raw_bars),
            "raw_bars_sha256": bars_fingerprint(snapshot.raw_bars),
            "existing_ts_count": len(snapshot.existing_ts),
            "provider_warnings": snapshot.provider_warnings,
        },
    }


def _to_bar(ticker: str, row: OHLCV, adjusted: bool) -> Bar:
    use_adj = adjusted and row.adj_close is not None
    if use_adj:
        assert row.adj_open is not None
        assert row.adj_high is not None
        assert row.adj_low is not None
        assert row.adj_close is not None
        o, h, low, c = row.adj_open, row.adj_high, row.adj_low, row.adj_close
    else:
        o, h, low, c = row.open, row.high, row.low, row.close
    return Bar(
        symbol=ticker,
        timeframe=row.timeframe,
        ts=row.ts,
        open=o,
        high=h,
        low=low,
        close=c,
        volume=row.volume,
        volume_type=VolumeType(row.volume_type),
        adjusted=use_adj,
        source=row.source,
    )
