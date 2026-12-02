"""Pydantic models for Agent 4 (news and sentiment)."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field, field_validator, model_validator

from app.agents.base import AgentInput, AgentModel, AgentOutput
from app.core.enums import AssetClass, Bias, ImpactLevel
from app.core.timeutil import ensure_utc

SCHEMA_VERSION = "1.0"


class Source(AgentModel):
    url: str
    publisher: str
    published_at: datetime

    @field_validator("published_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class SentimentProbs(AgentModel):
    positive: float = Field(ge=0, le=1)
    negative: float = Field(ge=0, le=1)
    neutral: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _sums_to_one(self) -> SentimentProbs:
        if abs(self.positive + self.negative + self.neutral - 1.0) > 1e-4:
            raise ValueError("sentiment probabilities must sum to 1")
        return self

    @property
    def score(self) -> float:
        """positive - negative, in [-1, 1]."""
        return self.positive - self.negative

    @property
    def label(self) -> str:
        best = max(
            (("POSITIVE", self.positive), ("NEGATIVE", self.negative), ("NEUTRAL", self.neutral)),
            key=lambda kv: kv[1],
        )
        return best[0]


class Summary(AgentModel):
    """A summary must trace to at least one stored article."""

    text: str = Field(min_length=1)
    source_article_ids: list[int] = Field(min_length=1)
    method: str


class ItemAnalysis(AgentModel):
    """Per-article result (stored in news_sentiment)."""

    article_id: int
    sentiment_score: float = Field(ge=-1, le=1)
    label: str
    probabilities: SentimentProbs
    impact_level: ImpactLevel
    affected_assets: list[str]
    currencies: list[str]
    confidence: float = Field(ge=0, le=1)
    summary: Summary
    sources: list[Source] = Field(min_length=1)


class NewsItem(AgentModel):
    """A scored, canonical (non-duplicate) article as read back from storage."""

    article_id: int
    title: str
    published_at: datetime
    sentiment_score: float = Field(ge=-1, le=1)
    impact_level: ImpactLevel
    confidence: float = Field(ge=0, le=1)
    affected_assets: list[str]
    currencies: list[str]
    summary: Summary
    sources: list[Source]
    model_version: str

    @field_validator("published_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class NewsSentimentInput(AgentInput):
    schema_version: str = SCHEMA_VERSION
    asset_class: AssetClass
    base_currency: str | None = None
    quote_currency: str | None = None


class NewsSentimentSnapshot(AgentModel):
    items: list[NewsItem]
    stored_article_ids: list[int] = Field(description="Every article id the summaries may cite")


class ContributingItem(AgentModel):
    article_id: int
    title: str
    published_at: datetime
    sentiment_score: float
    direction: int = Field(description="+1 supports the symbol, -1 opposes (FX quote currency)")
    impact_level: ImpactLevel
    weight: float
    summary: str
    sources: list[Source]


class NewsSentimentOutput(AgentOutput):
    asset_class: AssetClass
    window_start: datetime
    window_end: datetime
    sentiment_score: float = Field(ge=-1, le=1)
    sentiment_bias: Bias
    confidence: float = Field(ge=0, le=1)
    article_count: int
    ambiguous_excluded: int
    rejected_items: int
    model_versions: list[str]
    items: list[ContributingItem]
    reasoning: list[str]
