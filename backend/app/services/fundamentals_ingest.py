"""Ingestion of stock fundamentals (SEC) and macro series (FRED) into point-in-time tables."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from pydantic import BaseModel
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import YamlConfig
from app.core.enums import AssetClass
from app.models import Fundamental, MacroObservation
from app.providers.base import ProviderError, ProviderUnavailableError
from app.providers.registry import ProviderRegistry
from app.services.symbols import get_symbol

logger = logging.getLogger(__name__)
_CHUNK = 1000


class FundamentalsRefreshResult(BaseModel):
    symbol: str
    source: str
    cik: str
    facts_received: int
    facts_new: int


class MacroRefreshResult(BaseModel):
    source: str
    series: dict[str, int]
    rows_written: int
    errors: dict[str, str]
    warnings: list[str]


class FundamentalsIngestService:
    def __init__(
        self, session: AsyncSession, registry: ProviderRegistry, config: YamlConfig
    ) -> None:
        self.session = session
        self.registry = registry
        self.config = config

    async def refresh_company(self, ticker: str) -> FundamentalsRefreshResult:
        symbol = await get_symbol(self.session, ticker)
        if symbol.asset_class is not AssetClass.STOCK:
            raise ValueError(f"{ticker} is not a stock")
        providers = self.registry.fundamentals_providers()
        if not providers:
            raise ProviderUnavailableError("no enabled fundamentals provider")
        concepts = {c for lst in self.config.fundamental.stocks.concepts.values() for c in lst}
        provider = providers[0]
        facts = await provider.fetch_company_facts(symbol.ticker, concepts)
        symbol.cik = facts.cik or symbol.cik
        new = 0
        for i in range(0, len(facts.facts), _CHUNK):
            rows = [
                {"symbol_id": symbol.id, "source": provider.name, **f.model_dump()}
                for f in facts.facts[i : i + _CHUNK]
            ]
            stmt = (
                insert(Fundamental)
                .values(rows)
                .on_conflict_do_nothing(constraint="uq_fundamentals_fact")
                .returning(Fundamental.id)
            )
            new += len((await self.session.execute(stmt)).all())
        await self.session.commit()
        return FundamentalsRefreshResult(
            symbol=symbol.ticker,
            source=provider.name,
            cik=facts.cik,
            facts_received=len(facts.facts),
            facts_new=new,
        )

    async def refresh_macro(self, series_ids: list[str] | None = None) -> MacroRefreshResult:
        providers = self.registry.macro_providers()
        if not providers:
            raise ProviderUnavailableError("no enabled macro provider")
        provider = providers[0]
        configured = self.config.macro.all_series()
        wanted = series_ids or sorted(configured)
        start = date.fromisoformat(self.config.macro.observation_start)
        counts: dict[str, int] = {}
        errors: dict[str, str] = {}
        warnings: list[str] = []
        new = 0
        for sid in wanted:
            cfg = configured.get(sid)
            if cfg is None:
                errors[sid] = "series not configured in config/macro.yaml"
                continue
            try:
                batch = await provider.fetch_series(
                    sid, start, vintages=cfg.vintages, publication_lag_days=cfg.publication_lag_days
                )
            except ProviderError as exc:
                logger.warning("macro series %s: %s", sid, exc)
                errors[sid] = str(exc)
                continue
            warnings.extend(batch.warnings)
            counts[sid] = len(batch.observations)
            new += await self._upsert_macro(
                provider.name, [o.model_dump() for o in batch.observations]
            )
            await self.session.commit()
        return MacroRefreshResult(
            source=provider.name, series=counts, rows_written=new, errors=errors, warnings=warnings
        )

    async def _upsert_macro(self, source: str, rows: list[dict[str, Any]]) -> int:
        new = 0
        for i in range(0, len(rows), _CHUNK):
            chunk = [{"source": source, **r} for r in rows[i : i + _CHUNK]]
            ins = insert(MacroObservation).values(chunk)
            upsert = ins.on_conflict_do_update(
                constraint="uq_macro_series_vintage",
                set_={"value": ins.excluded.value, "vintage_end": ins.excluded.vintage_end},
            ).returning(MacroObservation.id)
            new += len((await self.session.execute(upsert)).all())
        return new
