"""News pipeline: ingest (fetch, dedupe, store), score (FinBERT and summaries),
and aggregate per asset (Agent 4)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.base import AgentOutput
from app.agents.news.agent import NewsSentimentAgent, analyze_item
from app.agents.news.models import (
    NewsItem,
    NewsSentimentInput,
    NewsSentimentOutput,
    NewsSentimentSnapshot,
    Source,
    Summary,
)
from app.agents.news.text import Candidate, UniverseSymbol, content_hash, find_duplicate, shingles
from app.core.config import Settings, YamlConfig
from app.core.enums import AgentRunStatus, AssetClass, ImpactLevel
from app.core.hashing import sha256_of
from app.core.timeutil import ensure_utc, utcnow
from app.models import AgentRun, NewsArticle, NewsSentiment
from app.providers.base import NewsArticleRecord, ProviderError, ProviderUnavailableError
from app.providers.registry import ProviderRegistry
from app.services.agent_runs import record_agent_run
from app.services.news_summarizer import (
    ArticleText,
    ExtractiveSummarizer,
    Summarizer,
    build_summarizer,
    summarize_with_fallback,
)
from app.services.sentiment_model import ModelStatus, SentimentModel, load_sentiment_model
from app.services.symbols import active_symbols, get_symbol

logger = logging.getLogger(__name__)

ITEMS_AGENT = "news_items"
ITEMS_AGENT_VERSION = "1.0.0"
SCHEMA_VERSION = "1.0"

ModelLoader = Callable[[Path, int, int], tuple[SentimentModel | None, ModelStatus]]


class NewsIngestResult(BaseModel):
    fetched: int
    new_articles: int
    duplicates: int
    already_stored: int
    scored: int
    pending: int
    model_available: bool
    warnings: list[str]


class NewsScoreResult(BaseModel):
    scored: int
    pending: int
    model_available: bool
    model_version: str | None
    agent_run_id: uuid.UUID | None
    warnings: list[str]


class NewsItemsRunOutput(AgentOutput):
    model_version: str
    summarizer: str
    article_ids: list[int]
    labels: dict[str, int]
    impact_levels: dict[str, int]


class NewsService:
    def __init__(
        self,
        session: AsyncSession,
        registry: ProviderRegistry,
        config: YamlConfig,
        settings: Settings,
        *,
        model_loader: ModelLoader = load_sentiment_model,
        summarizer: Summarizer | None = None,
    ) -> None:
        self.session = session
        self.registry = registry
        self.config = config
        self.cfg = config.news
        sc = self.cfg.sentiment
        self.model, self.model_status = model_loader(sc.model_dir, sc.max_length, sc.batch_size)
        self.extractive = ExtractiveSummarizer(self.cfg.summarizer.max_chars)
        if summarizer is None:
            summarizer, self.summarizer_warnings = build_summarizer(self.cfg.summarizer, settings)
        else:
            self.summarizer_warnings = []
        self.summarizer = summarizer

    # ------------------------------------------------------------------ ingest

    async def ingest(self, *, as_of: datetime, job_id: uuid.UUID | None = None) -> NewsIngestResult:
        as_of = ensure_utc(as_of)
        providers = self.registry.news_providers()
        if not providers:
            raise ProviderUnavailableError("no enabled news provider")
        start = as_of - timedelta(hours=self.cfg.lookback_hours)
        tickers = [
            s.ticker
            for s in await active_symbols(self.session)
            if s.asset_class is AssetClass.STOCK
        ]
        records: list[NewsArticleRecord] = []
        warnings: list[str] = []
        succeeded = 0
        for provider in providers:
            try:
                batch = await provider.fetch_news(start, as_of, tickers)
            except ProviderError as exc:
                logger.warning("news provider %s: %s", provider.name, exc)
                warnings.append(f"{provider.name}: {exc}")
                continue
            succeeded += 1
            records.extend(batch.articles)
            warnings.extend(f"{provider.name}: {w}" for w in batch.warnings)
        if not succeeded:
            raise ProviderUnavailableError("every news provider failed: " + "; ".join(warnings))
        new, dups, stored = await self._store(records)
        score = await self.score_pending(job_id=job_id)
        return NewsIngestResult(
            fetched=len(records),
            new_articles=new,
            duplicates=dups,
            already_stored=stored,
            scored=score.scored,
            pending=score.pending,
            model_available=score.model_available,
            warnings=warnings + score.warnings,
        )

    async def _store(self, records: list[NewsArticleRecord]) -> tuple[int, int, int]:
        if not records:
            return 0, 0, 0
        records = sorted(records, key=lambda r: (r.published_at, r.url))
        urls = list({r.url for r in records})
        existing = set(
            await self.session.scalars(select(NewsArticle.url).where(NewsArticle.url.in_(urls)))
        )
        d = self.cfg.dedup
        lo = records[0].published_at - timedelta(hours=d.window_hours)
        hi = records[-1].published_at + timedelta(hours=d.window_hours)
        rows = await self.session.execute(
            select(
                NewsArticle.id,
                NewsArticle.content_hash,
                NewsArticle.title,
                NewsArticle.text,
                NewsArticle.published_at,
            ).where(
                NewsArticle.duplicate_of.is_(None),
                NewsArticle.published_at >= lo,
                NewsArticle.published_at <= hi,
            )
        )
        pool: list[tuple[Candidate, datetime]] = [
            (
                Candidate(r.id, r.content_hash, shingles(f"{r.title} {r.text}", d.shingle_size)),
                r.published_at,
            )
            for r in rows
        ]
        new = dups = already = 0
        for rec in records:
            if rec.url in existing:
                already += 1
                continue
            existing.add(rec.url)
            h = content_hash(rec.title, rec.text)
            sh = shingles(f"{rec.title} {rec.text}", d.shingle_size)
            window = timedelta(hours=d.window_hours)
            near = [c for c, ts in pool if abs(ts - rec.published_at) <= window]
            exact = await self.session.scalar(
                select(NewsArticle.id)
                .where(NewsArticle.content_hash == h, NewsArticle.duplicate_of.is_(None))
                .order_by(NewsArticle.id)
                .limit(1)
            )
            match = (
                (exact, 1.0)
                if exact is not None
                else find_duplicate(h, sh, near, d.similarity_threshold)
            )
            article = NewsArticle(
                source=rec.source,
                external_id=rec.external_id[:512],
                url=rec.url,
                title=rec.title[:1024],
                publisher=rec.publisher[:128],
                category=rec.category,
                published_at=rec.published_at,
                text=rec.text,
                content_hash=h,
                related_tickers=rec.related_tickers,
                duplicate_of=match[0] if match else None,
                duplicate_similarity=round(match[1], 6) if match else None,
            )
            self.session.add(article)
            await self.session.flush()
            if match:
                dups += 1
            else:
                new += 1
                pool.append((Candidate(article.id, h, sh), rec.published_at))
        await self.session.commit()
        return new, dups, already

    # ------------------------------------------------------------------ score

    async def _universe(self) -> list[UniverseSymbol]:
        return [
            UniverseSymbol(s.ticker, s.asset_class.value, s.name, s.base_currency, s.quote_currency)
            for s in await active_symbols(self.session)
        ]

    def _pending_query(self, version: str) -> Any:
        scored = select(NewsSentiment.article_id).where(NewsSentiment.model_version == version)
        return select(NewsArticle).where(
            NewsArticle.duplicate_of.is_(None), NewsArticle.id.not_in(scored)
        )

    async def score_pending(
        self, *, job_id: uuid.UUID | None = None, limit: int = 500
    ) -> NewsScoreResult:
        warnings = list(self.summarizer_warnings)
        if self.model is None:
            pending = await self.session.scalar(
                select(func.count())
                .select_from(NewsArticle)
                .where(NewsArticle.duplicate_of.is_(None))
            )
            warnings.append(self.model_status.reason or "sentiment model unavailable")
            return NewsScoreResult(
                scored=0,
                pending=int(pending or 0),
                model_available=False,
                model_version=None,
                agent_run_id=None,
                warnings=warnings,
            )
        version = self.model.version
        query = self._pending_query(version)
        articles = list(
            await self.session.scalars(
                query.order_by(NewsArticle.published_at, NewsArticle.id).limit(limit)
            )
        )
        if not articles:
            return NewsScoreResult(
                scored=0,
                pending=0,
                model_available=True,
                model_version=version,
                agent_run_id=None,
                warnings=warnings,
            )
        started = utcnow()
        texts = [f"{a.title}. {a.text}" for a in articles]
        probs = await asyncio.to_thread(self.model.predict, texts)
        universe = await self._universe()
        analyses = []
        for article, p in zip(articles, probs, strict=True):
            summary, warn = await summarize_with_fallback(
                self.summarizer,
                self.extractive,
                [ArticleText(article.id, article.title, article.text, article.publisher)],
            )
            if warn:
                warnings.append(f"article {article.id}: {warn}")
            analyses.append(
                analyze_item(
                    article_id=article.id,
                    title=article.title,
                    text=article.text,
                    related_tickers=article.related_tickers,
                    source=Source(
                        url=article.url,
                        publisher=article.publisher,
                        published_at=article.published_at,
                    ),
                    probs=p,
                    summary=summary,
                    universe=universe,
                    currency_keywords=self.cfg.currency_keywords,
                    impact=self.cfg.impact,
                )
            )
        output = NewsItemsRunOutput(
            schema_version=SCHEMA_VERSION,
            symbol="ALL",
            as_of=started,
            data_sources=[version],
            warnings=warnings,
            model_version=version,
            summarizer=self.summarizer.method,
            article_ids=[a.article_id for a in analyses],
            labels=dict(sorted(Counter(a.label for a in analyses).items())),
            impact_levels=dict(sorted(Counter(a.impact_level.value for a in analyses).items())),
        )
        run = await record_agent_run(
            self.session,
            agent_name=ITEMS_AGENT,
            agent_version=ITEMS_AGENT_VERSION,
            schema_version=SCHEMA_VERSION,
            symbol="ALL",
            timeframe=None,
            as_of=started,
            input_payload={
                "article_ids": [a.id for a in articles],
                "texts_sha256": sha256_of(texts),
                "model_version": version,
                "config_sha256": sha256_of(self.cfg.model_dump(mode="json")),
            },
            output=output,
            status=AgentRunStatus.SUCCESS,
            started_at=started,
            finished_at=utcnow(),
            job_id=job_id,
        )
        for a in analyses:
            stmt = (
                insert(NewsSentiment)
                .values(
                    article_id=a.article_id,
                    model_version=version,
                    sentiment_score=a.sentiment_score,
                    label=a.label,
                    prob_positive=a.probabilities.positive,
                    prob_negative=a.probabilities.negative,
                    prob_neutral=a.probabilities.neutral,
                    impact_level=a.impact_level,
                    affected_assets=a.affected_assets,
                    currencies=a.currencies,
                    confidence=a.confidence,
                    summary=a.summary.text,
                    summary_method=a.summary.method,
                    summary_source_ids=a.summary.source_article_ids,
                    agent_run_id=run.id,
                    details={},
                )
                .on_conflict_do_nothing(constraint="uq_news_sentiment_article_model")
            )
            await self.session.execute(stmt)
        await self.session.commit()
        remaining = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        return NewsScoreResult(
            scored=len(analyses),
            pending=int(remaining or 0),
            model_available=True,
            model_version=version,
            agent_run_id=run.id,
            warnings=warnings,
        )

    # ------------------------------------------------------------------ aggregate (Agent 4)

    async def _version_for_reads(self) -> str | None:
        if self.model is not None:
            return self.model.version
        version: str | None = await self.session.scalar(
            select(NewsSentiment.model_version).order_by(NewsSentiment.computed_at.desc()).limit(1)
        )
        return version

    async def run_sentiment(
        self, ticker: str, as_of: datetime, job_id: uuid.UUID | None = None
    ) -> tuple[AgentRun, NewsSentimentOutput]:
        as_of = ensure_utc(as_of)
        symbol = await get_symbol(self.session, ticker)
        agent = NewsSentimentAgent(self.cfg.aggregation)
        start = as_of - timedelta(hours=self.cfg.aggregation.window_hours)
        version = await self._version_for_reads()
        items: list[NewsItem] = []
        cited: set[int] = set()
        if version is not None:
            rows = await self.session.execute(
                select(NewsSentiment, NewsArticle)
                .join(NewsArticle, NewsArticle.id == NewsSentiment.article_id)
                .where(
                    NewsSentiment.model_version == version,
                    NewsArticle.duplicate_of.is_(None),
                    NewsArticle.published_at > start,
                    NewsArticle.published_at <= as_of,
                    NewsSentiment.affected_assets.contains([symbol.ticker]),
                )
                .order_by(NewsArticle.published_at, NewsArticle.id)
            )
            for s, a in rows.all():
                items.append(
                    NewsItem(
                        article_id=a.id,
                        title=a.title,
                        published_at=a.published_at,
                        sentiment_score=s.sentiment_score,
                        impact_level=s.impact_level,
                        confidence=s.confidence,
                        affected_assets=s.affected_assets,
                        currencies=s.currencies,
                        summary=Summary(
                            text=s.summary,
                            source_article_ids=s.summary_source_ids,
                            method=s.summary_method,
                        ),
                        sources=[
                            Source(url=a.url, publisher=a.publisher, published_at=a.published_at)
                        ],
                        model_version=s.model_version,
                    )
                )
                cited.update(s.summary_source_ids)
        stored = (
            sorted(
                set(
                    await self.session.scalars(
                        select(NewsArticle.id).where(NewsArticle.id.in_(cited))
                    )
                )
            )
            if cited
            else []
        )
        inp = NewsSentimentInput(
            symbol=symbol.ticker,
            as_of=as_of,
            asset_class=symbol.asset_class,
            base_currency=symbol.base_currency,
            quote_currency=symbol.quote_currency,
        )
        snapshot = NewsSentimentSnapshot(items=items, stored_article_ids=stored)
        output = agent.run(inp, snapshot)
        if version is None:
            output = output.model_copy(
                update={"warnings": [*output.warnings, "no scored news yet"]}
            )
        elif self.model is None:
            output = output.model_copy(
                update={
                    "warnings": [
                        *output.warnings,
                        f"sentiment model not loaded; using stored scores from {version}",
                    ]
                }
            )
        started = utcnow()
        run = await record_agent_run(
            self.session,
            agent_name=agent.name,
            agent_version=agent.version,
            schema_version=agent.schema_version,
            symbol=symbol.ticker,
            timeframe=None,
            as_of=as_of,
            input_payload={
                "input": inp.model_dump(mode="json"),
                "model_version": version,
                "items": len(items),
                "items_sha256": sha256_of([i.model_dump(mode="json") for i in items]),
                "config_sha256": sha256_of(self.cfg.aggregation.model_dump(mode="json")),
            },
            output=output,
            status=AgentRunStatus.SUCCESS,
            started_at=started,
            finished_at=utcnow(),
            job_id=job_id,
        )
        await self.session.commit()
        return run, output

    # ------------------------------------------------------------------ reads

    async def list_articles(
        self,
        *,
        ticker: str | None,
        start: datetime | None,
        end: datetime | None,
        impact: ImpactLevel | None,
        include_duplicates: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[NewsArticle, NewsSentiment | None]], int]:
        latest = (
            select(NewsSentiment.id)
            .where(NewsSentiment.article_id == NewsArticle.id)
            .order_by(NewsSentiment.computed_at.desc(), NewsSentiment.id.desc())
            .limit(1)
            .correlate(NewsArticle)
            .scalar_subquery()
        )
        stmt = select(NewsArticle, NewsSentiment).outerjoin(
            NewsSentiment, NewsSentiment.id == latest
        )
        if not include_duplicates:
            stmt = stmt.where(NewsArticle.duplicate_of.is_(None))
        if ticker:
            sym = await get_symbol(self.session, ticker)
            stmt = stmt.where(NewsSentiment.affected_assets.contains([sym.ticker]))
        if start is not None:
            stmt = stmt.where(NewsArticle.published_at >= start)
        if end is not None:
            stmt = stmt.where(NewsArticle.published_at <= end)
        if impact is not None:
            stmt = stmt.where(NewsSentiment.impact_level == impact)
        total = await self.session.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = await self.session.execute(
            stmt.order_by(NewsArticle.published_at.desc(), NewsArticle.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return [(a, s) for a, s in rows.all()], int(total or 0)

    async def latest_run(self, ticker: str) -> AgentRun | None:
        run: AgentRun | None = await self.session.scalar(
            select(AgentRun)
            .where(
                AgentRun.agent_name == NewsSentimentAgent.name,
                AgentRun.symbol == ticker.upper(),
                AgentRun.status == AgentRunStatus.SUCCESS,
            )
            .order_by(AgentRun.as_of.desc(), AgentRun.started_at.desc())
            .limit(1)
        )
        return run
