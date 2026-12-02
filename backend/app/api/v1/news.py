"""/api/v1/news — articles (with source links), Agent 4 sentiment, ingest jobs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator

from app.agents.news.models import NewsSentimentOutput, Source
from app.api.deps import (
    ConfigDep,
    CurrentUser,
    DispatcherDep,
    PageDep,
    RegistryDep,
    SessionDep,
    SettingsDep,
)
from app.api.schemas import JobAccepted, Page
from app.api.v1.market_data import enqueue_job
from app.core.enums import ImpactLevel
from app.core.timeutil import utcnow
from app.models import NewsArticle, NewsSentiment
from app.services.news import NewsService

router = APIRouter(prefix="/news", tags=["news"])


class ArticleSentimentOut(BaseModel):
    model_version: str
    sentiment_score: float = Field(examples=[0.62])
    label: str = Field(examples=["POSITIVE"])
    probabilities: dict[str, float]
    impact_level: ImpactLevel
    affected_assets: list[str] = Field(examples=[["AAPL"]])
    currencies: list[str]
    confidence: float
    summary: str
    summary_method: str = Field(examples=["extractive"])
    summary_sources: list[int]


class ArticleOut(BaseModel):
    id: int
    title: str
    text: str
    category: str | None
    related_tickers: list[str]
    duplicate_of: int | None
    sources: list[Source] = Field(description="Always present: url, publisher, published_at")
    sentiment: ArticleSentimentOut | None


class SentimentRequest(BaseModel):
    symbol: str = Field(examples=["AAPL"])
    as_of: datetime | None = Field(default=None, examples=["2024-06-28T21:00:00Z"])

    @model_validator(mode="after")
    def _check(self) -> SentimentRequest:
        if self.as_of is not None and (self.as_of.tzinfo is None or self.as_of > utcnow()):
            raise ValueError("as_of must be timezone-aware and not in the future")
        return self


class SentimentRunOut(BaseModel):
    agent_run_id: uuid.UUID
    output: NewsSentimentOutput


class ModelStatusOut(BaseModel):
    sentiment_model_available: bool
    sentiment_model_version: str | None
    model_dir: str
    reason: str | None
    summarizer: str
    warnings: list[str]


def _article(a: NewsArticle, s: NewsSentiment | None) -> ArticleOut:
    sentiment = None
    if s is not None:
        sentiment = ArticleSentimentOut(
            model_version=s.model_version,
            sentiment_score=s.sentiment_score,
            label=s.label,
            probabilities={
                "positive": s.prob_positive,
                "negative": s.prob_negative,
                "neutral": s.prob_neutral,
            },
            impact_level=s.impact_level,
            affected_assets=s.affected_assets,
            currencies=s.currencies,
            confidence=s.confidence,
            summary=s.summary,
            summary_method=s.summary_method,
            summary_sources=s.summary_source_ids,
        )
    return ArticleOut(
        id=a.id,
        title=a.title,
        text=a.text,
        category=a.category,
        related_tickers=a.related_tickers,
        duplicate_of=a.duplicate_of,
        sources=[Source(url=a.url, publisher=a.publisher, published_at=a.published_at)],
        sentiment=sentiment,
    )


def _service(
    session: SessionDep, registry: RegistryDep, config: ConfigDep, settings: SettingsDep
) -> NewsService:
    return NewsService(session, registry, config, settings)


@router.get("", response_model=Page[ArticleOut], summary="Stored articles with source links")
async def list_news(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    settings: SettingsDep,
    _: CurrentUser,
    page: PageDep,
    symbol: Annotated[str | None, Query(examples=["AAPL"])] = None,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
    impact: Annotated[ImpactLevel | None, Query()] = None,
    include_duplicates: Annotated[bool, Query()] = False,
) -> Page[ArticleOut]:
    rows, total = await _service(session, registry, config, settings).list_articles(
        ticker=symbol,
        start=start,
        end=end,
        impact=impact,
        include_duplicates=include_duplicates,
        limit=page.limit,
        offset=page.offset,
    )
    return Page(
        items=[_article(a, s) for a, s in rows], total=total, limit=page.limit, offset=page.offset
    )


@router.get(
    "/model", response_model=ModelStatusOut, summary="Sentiment model and summariser status"
)
async def model_status(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    settings: SettingsDep,
    _: CurrentUser,
) -> ModelStatusOut:
    svc = _service(session, registry, config, settings)
    st = svc.model_status
    return ModelStatusOut(
        sentiment_model_available=st.available,
        sentiment_model_version=st.version,
        model_dir=st.model_dir,
        reason=st.reason,
        summarizer=svc.summarizer.method,
        warnings=svc.summarizer_warnings,
    )


@router.post(
    "/sentiment", response_model=SentimentRunOut, summary="Run Agent 4 (per-asset sentiment)"
)
async def run_sentiment(
    body: SentimentRequest,
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    settings: SettingsDep,
    _: CurrentUser,
) -> SentimentRunOut:
    run, out = await _service(session, registry, config, settings).run_sentiment(
        body.symbol, body.as_of or utcnow()
    )
    return SentimentRunOut(agent_run_id=run.id, output=out)


@router.get("/sentiment/latest", response_model=SentimentRunOut)
async def latest_sentiment(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    settings: SettingsDep,
    _: CurrentUser,
    symbol: Annotated[str, Query(examples=["AAPL"])],
) -> SentimentRunOut:
    run = await _service(session, registry, config, settings).latest_run(symbol)
    if run is None or run.output_payload is None:
        raise HTTPException(status_code=404, detail="no news sentiment run")
    return SentimentRunOut(
        agent_run_id=run.id, output=NewsSentimentOutput.model_validate(run.output_payload)
    )


@router.post(
    "/refresh",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Fetch, dedupe and score news (async job)",
)
async def refresh(session: SessionDep, dispatcher: DispatcherDep, user: CurrentUser) -> JobAccepted:
    return await enqueue_job(session, dispatcher, "news_ingest", {}, user.username)


@router.post(
    "/score",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Score stored articles that have no sentiment yet (async job)",
)
async def score(session: SessionDep, dispatcher: DispatcherDep, user: CurrentUser) -> JobAccepted:
    return await enqueue_job(session, dispatcher, "news_score", {}, user.username)


@router.get("/{article_id}", response_model=ArticleOut)
async def get_article(
    article_id: int,
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    settings: SettingsDep,
    _: CurrentUser,
) -> ArticleOut:
    a = await session.get(NewsArticle, article_id)
    if a is None:
        raise HTTPException(status_code=404, detail="article not found")
    rows, _total = await _service(session, registry, config, settings).list_articles(
        ticker=None,
        start=a.published_at,
        end=a.published_at,
        impact=None,
        include_duplicates=True,
        limit=500,
        offset=0,
    )
    match = next(((x, s) for x, s in rows if x.id == article_id), (a, None))
    return _article(*match)
