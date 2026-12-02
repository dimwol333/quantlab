from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.agents.news.agent import NewsSentimentAgent, analyze_item
from app.agents.news.models import (
    NewsItem,
    NewsSentimentInput,
    NewsSentimentSnapshot,
    SentimentProbs,
    Source,
    Summary,
)
from app.agents.news.text import (
    Candidate,
    UniverseSymbol,
    company_core_name,
    content_hash,
    extractive_summary,
    find_duplicate,
    impact_level,
    jaccard,
    match_assets,
    normalize,
    shingles,
    strip_html,
)
from app.core.config import get_yaml_config
from app.core.enums import AssetClass, Bias, ImpactLevel

CFG = get_yaml_config().news
UNIVERSE = [
    UniverseSymbol("AAPL", "STOCK", "Apple Inc.", None, None),
    UniverseSymbol("JPM", "STOCK", "JPMorgan Chase & Co.", None, None),
    UniverseSymbol("EUR_USD", "FX", "EUR_USD", "EUR", "USD"),
    UniverseSymbol("USD_JPY", "FX", "USD_JPY", "USD", "JPY"),
    UniverseSymbol("AUD_USD", "FX", "AUD_USD", "AUD", "USD"),
]
NOW = datetime(2024, 6, 1, 12, tzinfo=UTC)


# ----------------------------------------------------------------- text


def test_html_normalise_and_hash() -> None:
    assert strip_html("<p>Hello&nbsp;<b>world</b> &amp; co</p>") == "Hello world & co"
    assert normalize("  Fed  HIKES, rates!! ") == "fed hikes rates"
    assert content_hash("Fed hikes", "Rates up.") == content_hash("FED   hikes", "rates up")
    assert content_hash("Fed hikes", "a") != content_hash("Fed cuts", "a")


def test_shingles_jaccard_and_duplicates() -> None:
    a = shingles("the fed raised rates by a quarter point on wednesday", 3)
    b = shingles("the fed raised rates by a quarter point on thursday", 3)
    assert 0.7 < jaccard(a, b) < 1.0
    assert shingles("", 3) == frozenset()
    assert jaccard(frozenset(), a) == 0.0
    assert shingles("two words", 3) == frozenset({"two words"})
    cands = [Candidate(5, "h5", b), Candidate(2, "h2", b), Candidate(9, "same", frozenset())]
    assert find_duplicate("same", a, cands, 0.99) == (9, 1.0)
    assert find_duplicate("x", a, cands, 0.7) == (2, pytest.approx(jaccard(a, b)))  # lowest id
    assert find_duplicate("x", a, cands, 0.95) is None


def test_company_names_and_asset_matching() -> None:
    assert company_core_name("Apple Inc.") == "Apple"
    assert company_core_name("JPMorgan Chase & Co.") == "JPMorgan Chase"
    assert company_core_name("XO") is None
    kw = CFG.currency_keywords
    assets, cur = match_assets("Apple beats estimates", "", [], UNIVERSE, kw)
    assert assets == ["AAPL"]
    assert cur == []
    assert match_assets("Pineapple prices rise", "", [], UNIVERSE, kw)[0] == []
    assert match_assets("Shares climb", "", ["jpm"], UNIVERSE, kw)[0] == ["JPM"]
    assert match_assets("AAPL slides", "", [], UNIVERSE, kw)[0] == ["AAPL"]
    assets, cur = match_assets("ECB signals cut", "", [], UNIVERSE, kw)
    assert assets == ["EUR_USD"]
    assert cur == ["EUR"]
    assets, cur = match_assets("Yen weakens", "as the Federal Reserve holds", [], UNIVERSE, kw)
    assert assets == ["AUD_USD", "EUR_USD", "USD_JPY"]
    assert cur == ["JPY", "USD"]
    assets, cur = match_assets("EUR/USD slips", "", [], UNIVERSE, kw)
    assert "EUR_USD" in assets
    assert cur == ["EUR", "USD"]


def test_impact_levels() -> None:
    hi, med = CFG.impact.high_keywords, CFG.impact.medium_keywords
    assert impact_level("Fed announces rate hike", ["EUR_USD"], hi, med, False) is ImpactLevel.HIGH
    assert impact_level("Fed announces rate hike", [], hi, med, False) is ImpactLevel.LOW
    assert impact_level("Apple opens store", ["AAPL"], hi, med, True) is ImpactLevel.MEDIUM
    assert impact_level("Dividend news", [], hi, med, False) is ImpactLevel.MEDIUM
    assert impact_level("Weather is fine", ["AAPL"], hi, med, False) is ImpactLevel.LOW


def test_extractive_summary() -> None:
    s = extractive_summary(
        "Apple beats", "Apple beats. Revenue rose 10%. Margins widened a lot.", 40
    )
    assert s == "Apple beats. Revenue rose 10%."
    assert extractive_summary("T", "", 80) == "T"
    assert extractive_summary("", "", 80) == "(no text)"
    long = extractive_summary("x" * 100, "", 50)
    assert len(long) == 50
    assert long.endswith("…")


# ----------------------------------------------------------------- item + aggregate


def probs(p: float, n: float) -> SentimentProbs:
    return SentimentProbs(positive=p, negative=n, neutral=round(1 - p - n, 6))


def src(ts: datetime) -> Source:
    return Source(url="https://x.test/a", publisher="Wire", published_at=ts)


def test_analyze_item() -> None:
    summary = Summary(text="Apple beats", source_article_ids=[7], method="extractive")
    out = analyze_item(
        article_id=7,
        title="Apple earnings beat",
        text="",
        related_tickers=[],
        source=src(NOW),
        probs=probs(0.8, 0.1),
        summary=summary,
        universe=UNIVERSE,
        currency_keywords=CFG.currency_keywords,
        impact=CFG.impact,
    )
    assert out.affected_assets == ["AAPL"]
    assert out.impact_level is ImpactLevel.HIGH
    assert out.sentiment_score == pytest.approx(0.7)
    assert out.label == "POSITIVE"
    assert out.confidence == 0.8
    with pytest.raises(ValueError, match="cite"):
        analyze_item(
            article_id=8,
            title="x",
            text="",
            related_tickers=[],
            source=src(NOW),
            probs=probs(0.1, 0.1),
            summary=summary,
            universe=UNIVERSE,
            currency_keywords=CFG.currency_keywords,
            impact=CFG.impact,
        )
    with pytest.raises(ValueError, match="sum to 1"):
        SentimentProbs(positive=0.5, negative=0.5, neutral=0.5)
    assert probs(0.1, 0.2).label == "NEUTRAL"


def item(
    i: int,
    hours_ago: float,
    score: float,
    assets: list[str],
    currencies: list[str] = (),
    impact: ImpactLevel = ImpactLevel.MEDIUM,
    cites: list[int] | None = None,
) -> NewsItem:  # type: ignore[assignment]
    ts = NOW - timedelta(hours=hours_ago)
    return NewsItem(
        article_id=i,
        title=f"t{i}",
        published_at=ts,
        sentiment_score=score,
        impact_level=impact,
        confidence=1.0,
        affected_assets=assets,
        currencies=list(currencies),
        summary=Summary(text="s", source_article_ids=cites or [i], method="extractive"),
        sources=[src(ts)],
        model_version="m1",
    )


def run(items: list[NewsItem], symbol: str = "AAPL", stored: list[int] | None = None):  # type: ignore[no-untyped-def]
    fx = symbol.count("_") == 1
    inp = NewsSentimentInput(
        symbol=symbol,
        as_of=NOW,
        asset_class=AssetClass.FX if fx else AssetClass.STOCK,
        base_currency=symbol[:3] if fx else None,
        quote_currency=symbol[4:] if fx else None,
    )
    ids = stored if stored is not None else [i.article_id for i in items]
    return NewsSentimentAgent(CFG.aggregation).run(
        inp, NewsSentimentSnapshot(items=items, stored_article_ids=ids)
    )


def test_stock_aggregation_with_decay() -> None:
    out = run(
        [
            item(1, 1, 0.8, ["AAPL"]),
            item(2, 48, -0.8, ["AAPL"]),
            item(3, 1, 0.9, ["JPM"]),
            item(4, 100, -1.0, ["AAPL"]),
        ]
    )
    # recent positive outweighs 2-day-old negative (decay 0.25); 100h-old item outside window
    w1, w2 = 0.5 ** (1 / 24), 0.5**2
    assert out.sentiment_score == pytest.approx((w1 * 0.8 - w2 * 0.8) / (w1 + w2), abs=1e-6)
    assert out.article_count == 2
    assert out.sentiment_bias is Bias.BULLISH
    assert out.items[0].article_id == 1
    assert out.items[0].sources[0].url
    assert 0 < out.confidence < 1
    assert any("Wire" in r for r in out.reasoning)
    assert out.data_sources == ["Wire"]
    assert out.model_versions == ["m1"]


def test_fx_direction_ambiguity_and_rejections() -> None:
    out = run(
        [
            item(1, 1, 0.6, ["EUR_USD"], ["EUR"]),
            item(2, 1, 0.6, ["EUR_USD"], ["USD"]),
            item(3, 1, 0.6, ["EUR_USD"], ["EUR", "USD"]),
            item(4, 1, 0.6, ["EUR_USD"], ["USD"], cites=[999]),
        ],
        symbol="EUR_USD",
    )
    assert [c.direction for c in sorted(out.items, key=lambda c: c.article_id)] == [1, -1]
    assert out.sentiment_score == pytest.approx(0.0)
    assert out.ambiguous_excluded == 1
    assert out.rejected_items == 1
    assert len(out.warnings) == 2
    assert out.sentiment_bias is Bias.NEUTRAL
    bearish = run(
        [item(1, 2, 0.7, ["EUR_USD"], ["USD"], impact=ImpactLevel.HIGH)], symbol="EUR_USD"
    )
    assert bearish.sentiment_bias is Bias.BEARISH
    assert bearish.confidence > 0


def test_empty_future_and_determinism() -> None:
    empty = run([])
    assert empty.sentiment_bias is Bias.NEUTRAL
    assert empty.confidence == 0
    assert "no scored news" in empty.warnings[0]
    with pytest.raises(ValueError, match="after as_of"):
        run([item(1, -1, 0.5, ["AAPL"])])
    items = [item(i, i, (-1) ** i * 0.5, ["AAPL"]) for i in range(1, 8)]
    assert run(items).model_dump_json() == run(list(reversed(items))).model_dump_json()
