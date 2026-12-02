"""FinBERT ONNX runtime (tiny model), summarisers (fake Claude client), feed adapters (respx)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
import respx
from pydantic import SecretStr

from app.agents.news.models import Summary
from app.core.config import HttpConfig, get_settings, get_yaml_config
from app.providers.adapters.news_feeds import FinnhubNews, RssNews, parse_feed, parse_finnhub_news
from app.providers.base import ProviderRequestError, ProviderUnavailableError
from app.providers.http import HttpClient
from app.services.news_summarizer import (
    ArticleText,
    ClaudeSummarizer,
    ExtractiveSummarizer,
    SummaryRejectedError,
    build_summarizer,
    summarize_with_fallback,
    validate_summary,
)
from app.services.sentiment_model import FinBertOnnx, load_sentiment_model
from tests.fixtures import tiny_finbert

CFG = get_yaml_config()


# ----------------------------------------------------------------- FinBERT runtime


def test_onnx_runtime_predicts(tmp_path: Path) -> None:
    d = tiny_finbert.build(tmp_path / "m")
    model, status = load_sentiment_model(d, 32, 2)
    assert model is not None
    assert status.available
    assert status.version == model.version
    out = model.predict(["Good profit", "bad loss today", "nothing here", "beats", "misses"])
    assert [p.label for p in out] == ["POSITIVE", "NEGATIVE", "NEUTRAL", "POSITIVE", "NEGATIVE"]
    assert all(abs(p.positive + p.negative + p.neutral - 1) < 1e-9 for p in out)
    assert out[0].score > 0.9
    assert out[1].score < -0.9
    assert model.predict(["Good profit"]) == out[:1]  # deterministic across batches
    assert FinBertOnnx(d, 32, 8).version == model.version


def test_onnx_without_token_type_ids_and_bad_models(tmp_path: Path) -> None:
    d = tiny_finbert.build(tmp_path / "no_tt", with_token_type_ids=False)
    assert FinBertOnnx(d, 16, 4).predict(["good"])[0].label == "POSITIVE"
    model, status = load_sentiment_model(tmp_path / "missing", 16, 4)
    assert model is None
    assert not status.available
    assert "make finbert" in (status.reason or "")
    bad = tiny_finbert.build(tmp_path / "bad", labels=("up", "down", "flat"))
    assert load_sentiment_model(bad, 16, 4)[0] is None


# ----------------------------------------------------------------- summarisers


ARTS = [
    ArticleText(1, "Apple beats", "Apple beats estimates. Revenue rose.", "Wire"),
    ArticleText(2, "Apple guidance", "Outlook raised.", "Wire"),
]


async def test_extractive_and_validation() -> None:
    s = await ExtractiveSummarizer(200).summarize(ARTS)
    assert s.source_article_ids == [1, 2]
    assert s.method == "extractive"
    assert s.text.startswith("Apple beats")
    with pytest.raises(SummaryRejectedError):
        await ExtractiveSummarizer(200).summarize([])
    with pytest.raises(SummaryRejectedError, match="unknown"):
        validate_summary(Summary(text="x", source_article_ids=[3], method="m"), ARTS, 100)
    with pytest.raises(SummaryRejectedError, match="too long"):
        validate_summary(Summary(text="x" * 500, source_article_ids=[1], method="m"), ARTS, 100)


class FakeMessages:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def fake_client(result: Any) -> tuple[Any, FakeMessages]:
    msgs = FakeMessages(result)
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs)), msgs


def reply(text: str, stop: str = "end_turn") -> Any:
    return SimpleNamespace(
        stop_reason=stop,
        content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)],
    )


async def test_claude_summarizer_success_and_request_shape() -> None:
    client, msgs = fake_client(
        reply(json.dumps({"summary": "Apple beat estimates.", "source_article_ids": [1]}))
    )
    summ = ClaudeSummarizer(CFG.news.summarizer, "k", client=client)
    s = await summ.summarize(ARTS)
    assert s.text == "Apple beat estimates."
    assert s.source_article_ids == [1]
    assert s.method == "claude:claude-opus-5-5"
    call = msgs.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert "temperature" not in call
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["fallbacks"] == "default"
    assert call["betas"] == ["server-side-fallback-2026-07-01"]
    assert '<article id="1"' in call["messages"][0]["content"]


@pytest.mark.parametrize(
    ("result", "match"),
    [
        (reply("{}", stop="refusal"), "declined"),
        (reply("{}", stop="max_tokens"), "truncated"),
        (reply("not json"), "invalid"),
        (reply(json.dumps({"summary": "x", "source_article_ids": [42]})), "unknown"),
        (reply(json.dumps({"summary": "x", "source_article_ids": []})), "at least 1"),
        (SimpleNamespace(stop_reason="end_turn", content=[]), "no text"),
    ],
)
async def test_claude_summarizer_rejections(result: Any, match: str) -> None:
    client, _ = fake_client(result)
    with pytest.raises((SummaryRejectedError, ValueError), match=match):
        await ClaudeSummarizer(CFG.news.summarizer, "k", client=client).summarize(ARTS)


async def test_claude_api_errors_and_fallback() -> None:
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    errors = [
        anthropic.APIConnectionError(request=req),
        anthropic.RateLimitError(
            "slow down", response=httpx2.Response(429, request=req), body=None
        ),
        anthropic.InternalServerError(
            "boom", response=httpx2.Response(500, request=req), body=None
        ),
    ]
    for err in errors:
        client, _ = fake_client(err)
        summ = ClaudeSummarizer(CFG.news.summarizer, "k", client=client)
        with pytest.raises(SummaryRejectedError):
            await summ.summarize(ARTS)
        s, warn = await summarize_with_fallback(summ, ExtractiveSummarizer(200), ARTS)
        assert s.method == "extractive"
        assert warn is not None
    with pytest.raises(SummaryRejectedError):
        await ClaudeSummarizer(CFG.news.summarizer, "k", client=fake_client(None)[0]).summarize([])
    ex = ExtractiveSummarizer(200)
    with pytest.raises(SummaryRejectedError):
        await summarize_with_fallback(ex, ex, [])


def test_build_summarizer() -> None:
    cfg = CFG.news.summarizer
    s, w = build_summarizer(cfg, get_settings())
    assert s.method == "extractive"
    assert w == []
    claude_cfg = cfg.model_copy(update={"kind": "anthropic"})
    s, w = build_summarizer(claude_cfg, get_settings())
    assert s.method == "extractive"
    assert "ANTHROPIC_API_KEY" in w[0]
    keyed = get_settings().model_copy(update={"anthropic_api_key": SecretStr("sk-test")})
    s, w = build_summarizer(claude_cfg, keyed)
    assert isinstance(s, ClaudeSummarizer)
    assert w == []


# ----------------------------------------------------------------- feeds

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Fed</title>
<item><title>Federal Reserve issues FOMC statement</title><link>https://fed.test/a</link>
<description>&lt;p&gt;The Committee decided to &lt;b&gt;maintain&lt;/b&gt;
the target range.&lt;/p&gt;</description>
<pubDate>Wed, 12 Jun 2024 18:00:00 GMT</pubDate><guid>fed-a</guid></item>
<item><title>No date</title><link>https://fed.test/b</link></item>
<item><title>Old item</title><link>https://fed.test/c</link>
<pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_parse_feed() -> None:
    items, skipped = parse_feed(
        RSS, source="rss:fed", publisher="Federal Reserve", category="central_bank", tickers=[]
    )
    assert skipped == 1
    assert len(items) == 2
    a = items[0]
    assert a.published_at == datetime(2024, 6, 12, 18, tzinfo=UTC)
    assert a.external_id == "fed-a"
    assert a.text == "The Committee decided to maintain the target range."


@pytest.fixture
async def http() -> AsyncIterator[HttpClient]:
    c = HttpClient(HttpConfig(timeout_seconds=5, max_retries=0, backoff_seconds=0))
    yield c
    await c.aclose()


@respx.mock
async def test_rss_provider(http: HttpClient) -> None:
    fed = respx.get(CFG.news.rss_feeds[0].url).mock(return_value=httpx.Response(200, text=RSS))
    respx.get(CFG.news.rss_feeds[1].url).mock(return_value=httpx.Response(503))
    respx.get(url__startswith="https://feeds.finance.yahoo.com").mock(
        return_value=httpx.Response(200, text=RSS.replace("fed.test", "yahoo.test"))
    )
    prov = RssNews(get_settings(), CFG, http)
    batch = await prov.fetch_news(
        datetime(2024, 6, 1, tzinfo=UTC), datetime(2024, 6, 30, tzinfo=UTC), ["AAPL"]
    )
    urls = sorted(a.url for a in batch.articles)
    assert urls == ["https://fed.test/a", "https://yahoo.test/a"]
    assert next(a for a in batch.articles if "yahoo" in a.url).related_tickers == ["AAPL"]
    assert fed.calls[0].request.headers["User-Agent"] == CFG.news.http_user_agent
    assert any("ecb_press failed" in w for w in batch.warnings)
    respx.get(CFG.news.rss_feeds[0].url).mock(return_value=httpx.Response(500))
    with pytest.raises(ProviderRequestError, match="every feed failed"):
        await prov.fetch_news(
            datetime(2024, 6, 1, tzinfo=UTC), datetime(2024, 6, 30, tzinfo=UTC), []
        )


FH = [
    {
        "category": "company",
        "datetime": 1718215200,
        "headline": "Apple beats",
        "id": 11,
        "related": "AAPL,MSFT",
        "source": "Reuters",
        "summary": "<b>Strong</b> quarter",
        "url": "https://n.test/1",
    },
    {"headline": "missing url", "datetime": 1718215200},
]


def test_parse_finnhub_news() -> None:
    out = parse_finnhub_news(FH, "AAPL")
    assert len(out) == 1
    assert out[0].related_tickers == ["AAPL", "MSFT"]
    assert out[0].text == "Strong quarter"
    assert out[0].publisher == "Reuters"


@respx.mock
async def test_finnhub_news_provider(http: HttpClient) -> None:
    keyed = get_settings().model_copy(update={"finnhub_api_key": SecretStr("fh")})
    company = respx.get("https://finnhub.io/api/v1/company-news").mock(
        side_effect=[httpx.Response(200, json=FH), httpx.Response(500)]
    )
    respx.get("https://finnhub.io/api/v1/news").mock(return_value=httpx.Response(200, json=[]))
    prov = FinnhubNews(keyed, CFG, http)
    start, end = datetime(2024, 6, 1, tzinfo=UTC), datetime(2024, 6, 30, tzinfo=UTC)
    batch = await prov.fetch_news(start, end, ["AAPL", "MSFT"])
    assert [a.url for a in batch.articles] == ["https://n.test/1"]
    assert company.calls[0].request.headers["X-Finnhub-Token"] == "fh"
    assert batch.warnings
    assert batch.warnings[0].startswith("MSFT")
    respx.get("https://finnhub.io/api/v1/company-news").mock(return_value=httpx.Response(403))
    with pytest.raises(ProviderUnavailableError):
        await prov.fetch_news(start, end, ["AAPL"])
    assert not FinnhubNews(get_settings(), CFG, http).status().enabled
