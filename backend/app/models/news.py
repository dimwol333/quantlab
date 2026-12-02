"""Phase 3 tables: news_articles and news_sentiment."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import ImpactLevel
from app.models.base import Base, created_at_column, str_enum


class NewsArticle(Base):
    """A stored article (URL + text excerpt). Duplicates point at their canonical article."""

    __tablename__ = "news_articles"
    __table_args__ = (
        UniqueConstraint("url", name="uq_news_articles_url"),
        Index("ix_news_articles_published_at", "published_at"),
        Index("ix_news_articles_content_hash", "content_hash"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(64))
    external_id: Mapped[str] = mapped_column(String(512))
    url: Mapped[str] = mapped_column(String(2048))
    title: Mapped[str] = mapped_column(String(1024))
    publisher: Mapped[str] = mapped_column(String(128))
    category: Mapped[str | None] = mapped_column(String(64))
    published_at: Mapped[datetime]
    text: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    related_tickers: Mapped[list[str]] = mapped_column(JSONB)
    duplicate_of: Mapped[int | None] = mapped_column(
        ForeignKey("news_articles.id", ondelete="SET NULL")
    )
    duplicate_similarity: Mapped[float | None] = mapped_column(Float)
    retrieved_at: Mapped[datetime] = created_at_column()


class NewsSentiment(Base):
    """Per-article analysis (Agent 4, item step). One row per article and model version."""

    __tablename__ = "news_sentiment"
    __table_args__ = (
        UniqueConstraint("article_id", "model_version", name="uq_news_sentiment_article_model"),
        Index("ix_news_sentiment_affected_assets", "affected_assets", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("news_articles.id", ondelete="CASCADE"))
    model_version: Mapped[str] = mapped_column(String(64))
    sentiment_score: Mapped[float] = mapped_column(Float)
    label: Mapped[str] = mapped_column(String(16))
    prob_positive: Mapped[float] = mapped_column(Float)
    prob_negative: Mapped[float] = mapped_column(Float)
    prob_neutral: Mapped[float] = mapped_column(Float)
    impact_level: Mapped[ImpactLevel] = mapped_column(str_enum(ImpactLevel, "impact_level"))
    affected_assets: Mapped[list[str]] = mapped_column(JSONB)
    currencies: Mapped[list[str]] = mapped_column(JSONB)
    confidence: Mapped[float] = mapped_column(Float)
    summary: Mapped[str] = mapped_column(Text)
    summary_method: Mapped[str] = mapped_column(String(64))
    summary_source_ids: Mapped[list[int]] = mapped_column(JSONB)
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="SET NULL")
    )
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    computed_at: Mapped[datetime] = created_at_column()
