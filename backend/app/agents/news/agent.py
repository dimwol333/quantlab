"""Agent 4 — News and Sentiment.

Two deterministic steps:

1. ``analyze_item``: one stored article, its sentiment probabilities (FinBERT)
   and a summary -> affected assets, impact level, sentiment and confidence.
2. ``NewsSentimentAgent.run``: aggregate the scored items for one symbol over
   a window ending at ``as_of``, with recency decay.

Formulas (also in docs/scoring.md)
----------------------------------
Item:

* sentiment_score = P(positive) - P(negative)
* confidence = max(P)
* impact: HIGH if the title has a high-impact keyword and an asset is
  affected; MEDIUM if an affected asset is named in the title or the title has
  a medium keyword; LOW otherwise

Aggregate (articles with published_at in (as_of - window, as_of], duplicates
already removed):

* direction d = +1 for stocks. For FX: +1 if only the base currency is
  mentioned, -1 if only the quote currency is; mentioning both is ambiguous
  and excluded
* w = 0.5 ** (age_hours / half_life) x impact_weight x item_confidence
* score = sum(w x d x s) / sum(w), in [-1, 1]
* consistency = |sum(w x d x s)| / sum(w x |s|) (0 when the denominator is 0)
* coverage = 1 - exp(-sum(w) / coverage_scale)
* confidence = coverage x consistency
* bias = BULLISH if score >= t, BEARISH if score <= -t, else NEUTRAL

A summary that does not cite a stored article is rejected: the item is excluded
and the rejection reported.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import timedelta

from app.agents.base import Agent
from app.agents.news.models import (
    SCHEMA_VERSION,
    ContributingItem,
    ItemAnalysis,
    NewsItem,
    NewsSentimentInput,
    NewsSentimentOutput,
    NewsSentimentSnapshot,
    SentimentProbs,
    Source,
    Summary,
)
from app.agents.news.text import UniverseSymbol, impact_level, match_assets
from app.core.config import AggregationConfig, ImpactConfig
from app.core.enums import AssetClass, Bias


def analyze_item(
    *,
    article_id: int,
    title: str,
    text: str,
    related_tickers: Sequence[str],
    source: Source,
    probs: SentimentProbs,
    summary: Summary,
    universe: Sequence[UniverseSymbol],
    currency_keywords: Mapping[str, Sequence[str]],
    impact: ImpactConfig,
) -> ItemAnalysis:
    if article_id not in summary.source_article_ids:
        raise ValueError("item summary must cite its own article")
    affected, currencies = match_assets(title, text, related_tickers, universe, currency_keywords)
    # Assets named in the title itself (provider tags don't count here).
    title_assets, _ = match_assets(title, "", [], universe, currency_keywords)
    level = impact_level(
        title,
        affected,
        impact.high_keywords,
        impact.medium_keywords,
        mentioned_in_title=bool(title_assets),
    )
    return ItemAnalysis(
        article_id=article_id,
        sentiment_score=round(probs.score, 6),
        label=probs.label,
        probabilities=probs,
        impact_level=level,
        affected_assets=affected,
        currencies=currencies,
        confidence=round(max(probs.positive, probs.negative, probs.neutral), 6),
        summary=summary,
        sources=[source],
    )


class NewsSentimentAgent(Agent[NewsSentimentInput, NewsSentimentSnapshot, NewsSentimentOutput]):
    name = "news_sentiment"
    version = "1.0.0"
    schema_version = SCHEMA_VERSION

    def __init__(self, config: AggregationConfig) -> None:
        self.cfg = config

    def _direction(self, inp: NewsSentimentInput, item: NewsItem) -> int | None:
        if inp.asset_class is AssetClass.STOCK:
            return 1
        base = inp.base_currency in item.currencies
        quote = inp.quote_currency in item.currencies
        if base and not quote:
            return 1
        if quote and not base:
            return -1
        return None  # both (or the pair itself) mentioned: direction ambiguous

    def run(self, inp: NewsSentimentInput, snapshot: NewsSentimentSnapshot) -> NewsSentimentOutput:
        cfg = self.cfg
        start = inp.as_of - timedelta(hours=cfg.window_hours)
        stored = set(snapshot.stored_article_ids)
        warnings: list[str] = []
        rejected = ambiguous = 0
        rows: list[tuple[NewsItem, int, float]] = []
        for item in sorted(snapshot.items, key=lambda i: (i.published_at, i.article_id)):
            if item.published_at > inp.as_of:
                raise ValueError("snapshot contains an article published after as_of")
            if item.published_at <= start or inp.symbol not in item.affected_assets:
                continue
            if not set(item.summary.source_article_ids) <= stored or not item.sources:
                rejected += 1
                continue
            d = self._direction(inp, item)
            if d is None:
                ambiguous += 1
                continue
            age_h = (inp.as_of - item.published_at).total_seconds() / 3600.0
            w = (
                (0.5 ** (age_h / cfg.half_life_hours))
                * cfg.impact_weights.get(item.impact_level, 1.0)
                * item.confidence
            )
            rows.append((item, d, w))

        if rejected:
            warnings.append(f"{rejected} item(s) rejected: summary does not cite stored articles")
        if ambiguous:
            warnings.append(
                f"{ambiguous} item(s) mention both currencies; direction ambiguous, excluded"
            )
        total_w = sum(w for _, _, w in rows)
        signed = sum(w * d * i.sentiment_score for i, d, w in rows)
        abs_sum = sum(w * abs(i.sentiment_score) for i, _, w in rows)
        score = signed / total_w if total_w > 0 else 0.0
        consistency = abs(signed) / abs_sum if abs_sum > 0 else 0.0
        coverage = 1.0 - math.exp(-total_w / cfg.coverage_scale)
        confidence = coverage * consistency
        if score >= cfg.bias_threshold:
            bias = Bias.BULLISH
        elif score <= -cfg.bias_threshold:
            bias = Bias.BEARISH
        else:
            bias = Bias.NEUTRAL
        if not rows:
            warnings.append(f"no scored news for {inp.symbol} in the last {cfg.window_hours}h")

        top = sorted(rows, key=lambda r: (-r[2], r[0].article_id))[: cfg.max_items_in_output]
        items = [
            ContributingItem(
                article_id=i.article_id,
                title=i.title,
                published_at=i.published_at,
                sentiment_score=i.sentiment_score,
                direction=d,
                impact_level=i.impact_level,
                weight=round(w, 6),
                summary=i.summary.text,
                sources=i.sources,
            )
            for i, d, w in top
        ]
        reasoning = [
            f"{len(rows)} article(s) in ({start.isoformat()}, {inp.as_of.isoformat()}], "
            f"half-life {cfg.half_life_hours:g}h",
            f"Weighted sentiment {score:+.3f} -> {bias.value}; coverage {coverage:.2f} "
            f"(sum of weights {total_w:.2f}), consistency {consistency:.2f}, "
            f"confidence {confidence:.3f}",
        ]
        reasoning.extend(
            f"[{c.article_id}] {c.published_at:%Y-%m-%d %H:%M}Z {c.impact_level.value} "
            f"sentiment {c.sentiment_score:+.2f} x direction {c.direction:+d} "
            f"(weight {c.weight:.3f}): {c.title} — {c.sources[0].publisher}"
            for c in items
        )
        return NewsSentimentOutput(
            schema_version=SCHEMA_VERSION,
            symbol=inp.symbol,
            as_of=inp.as_of,
            data_sources=sorted({s.publisher for i, _, _ in rows for s in i.sources}),
            warnings=warnings,
            asset_class=inp.asset_class,
            window_start=start,
            window_end=inp.as_of,
            sentiment_score=round(max(-1.0, min(1.0, score)), 6),
            sentiment_bias=bias,
            confidence=round(confidence, 6),
            article_count=len(rows),
            ambiguous_excluded=ambiguous,
            rejected_items=rejected,
            model_versions=sorted({i.model_version for i, _, _ in rows}),
            items=items,
            reasoning=reasoning,
        )
