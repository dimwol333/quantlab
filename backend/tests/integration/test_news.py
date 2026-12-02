from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import UniverseEntry, YamlConfig, get_settings, get_yaml_config
from app.core.enums import AssetClass, Bias, JobStatus
from app.models import AgentRun, NewsArticle, NewsSentiment
from app.providers.base import ProviderUnavailableError
from app.providers.registry import ProviderRegistry
from app.services import jobs as jobs_svc
from app.services.job_runner import JobContext, execute_job
from app.services.news import NewsService
from app.services.news_summarizer import SummaryRejectedError
from app.services.symbols import sync_universe
from tests.conftest import RecordingDispatcher
from tests.fakes import FakeNews, article, fake_config
from tests.fixtures import tiny_finbert

NOW = datetime(2024, 6, 12, 20, tzinfo=UTC)


def utc_h(hours_ago: float) -> datetime:
    return NOW - timedelta(hours=hours_ago)


@pytest.fixture
def model_dir(tmp_path: Path) -> Path:
    return tiny_finbert.build(tmp_path / "finbert")


def with_model(cfg: YamlConfig, model_dir: Path) -> YamlConfig:
    news = cfg.news.model_copy(
        update={"sentiment": cfg.news.sentiment.model_copy(update={"model_dir": model_dir})}
    )
    return cfg.model_copy(update={"news": news})


async def seed_universe(session: AsyncSession) -> None:
    await sync_universe(
        session,
        [
            UniverseEntry(ticker="AAPL", asset_class=AssetClass.STOCK, name="Apple Inc."),
            UniverseEntry(ticker="EUR_USD", asset_class=AssetClass.FX),
        ],
    )
    await session.commit()


def seed_articles() -> None:
    body = "Apple reported good profit and revenue that beats every estimate this quarter"
    FakeNews.articles = [
        article(
            "https://w.test/1", "Apple earnings beats estimates", utc_h(2), body + ".", ["AAPL"]
        ),
        # same story syndicated with a different URL -> exact duplicate
        article(
            "https://w.test/1-copy",
            "Apple earnings beats estimates",
            utc_h(1.5),
            body + ".",
            ["AAPL"],
        ),
        # near duplicate (one word changed)
        article(
            "https://w.test/1-near",
            "Apple earnings beats estimates",
            utc_h(1),
            body + " too.",
            ["AAPL"],
        ),
        article(
            "https://w.test/2", "Apple misses on loss in services", utc_h(30), "bad loss", ["AAPL"]
        ),
        article(
            "https://w.test/3", "ECB signals good profit for euro area banks", utc_h(3), "good"
        ),
        article("https://w.test/4", "Fed and ECB both on hold", utc_h(3), "dollar and euro flat"),
        article("https://w.test/5", "Old story", utc_h(500), "outside lookback"),
    ]


async def test_ingest_dedupes_scores_and_aggregates(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig, model_dir: Path
) -> None:
    await seed_universe(session)
    seed_articles()
    cfg = with_model(test_config, model_dir)
    svc = NewsService(
        session, ProviderRegistry(registry.settings, cfg, registry.http), cfg, get_settings()
    )
    res = await svc.ingest(as_of=NOW)
    assert res.fetched == 6
    assert res.new_articles == 4
    assert res.duplicates == 2
    assert res.scored == 4
    assert res.pending == 0
    assert res.model_available
    assert "fake_news: fake note" in res.warnings
    dup = await session.scalar(
        select(NewsArticle).where(NewsArticle.url == "https://w.test/1-near")
    )
    assert dup is not None
    assert dup.duplicate_of is not None
    assert 0.85 <= (dup.duplicate_similarity or 0) < 1
    again = await svc.ingest(as_of=NOW)
    assert again.already_stored == 6
    assert again.new_articles == 0
    assert again.scored == 0

    rows = (await session.scalars(select(NewsSentiment))).all()
    assert len(rows) == 4
    assert all(r.summary_source_ids == [r.article_id] for r in rows)
    apple = next(r for r in rows if r.affected_assets == ["AAPL"] and r.sentiment_score > 0)
    assert apple.label == "POSITIVE"
    assert apple.impact_level.value == "HIGH"
    items_run = await session.scalar(select(AgentRun).where(AgentRun.agent_name == "news_items"))
    assert items_run is not None
    assert items_run.output_payload["labels"]["POSITIVE"] >= 1

    run, out = await svc.run_sentiment("AAPL", NOW)
    assert out.article_count == 2
    assert out.sentiment_bias is Bias.BULLISH
    assert out.items[0].sources[0].url == "https://w.test/1"
    assert run.input_payload["items"] == 2
    _, eur = await svc.run_sentiment("EUR_USD", NOW)
    assert eur.article_count == 1
    assert eur.ambiguous_excluded == 1
    assert eur.sentiment_score > 0
    _, past = await svc.run_sentiment("AAPL", utc_h(10))  # only the 30h-old negative story
    assert past.sentiment_bias is Bias.BEARISH
    assert past.article_count == 1
    assert (await svc.latest_run("aapl")) is not None

    listed, total = await svc.list_articles(
        ticker="AAPL",
        start=None,
        end=None,
        impact=None,
        include_duplicates=False,
        limit=10,
        offset=0,
    )
    assert total == 2
    assert listed[0][1] is not None
    _, with_dups = await svc.list_articles(
        ticker=None, start=None, end=None, impact=None, include_duplicates=True, limit=10, offset=0
    )
    assert with_dups == 6


async def test_without_model_articles_wait_then_score(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig, model_dir: Path
) -> None:
    await seed_universe(session)
    seed_articles()
    no_model = NewsService(session, registry, test_config, get_settings())
    assert not no_model.model_status.available
    res = await no_model.ingest(as_of=NOW)
    assert res.scored == 0
    assert res.pending == 4
    assert not res.model_available
    assert any("make finbert" in w for w in res.warnings)
    _, out = await no_model.run_sentiment("AAPL", NOW)
    assert out.article_count == 0
    assert "no scored news yet" in out.warnings

    cfg = with_model(test_config, model_dir)
    scored = await NewsService(session, registry, cfg, get_settings()).score_pending(limit=3)
    assert scored.scored == 3
    assert scored.pending == 1
    # later reads without a model fall back to the stored model version
    _, later = await NewsService(session, registry, test_config, get_settings()).run_sentiment(
        "AAPL", NOW
    )
    assert any("not loaded" in w for w in later.warnings)


async def test_summary_rejection_falls_back(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig, model_dir: Path
) -> None:
    await seed_universe(session)
    FakeNews.articles = [
        article("https://w.test/9", "Apple good profit", utc_h(1), "good", ["AAPL"])
    ]

    class Failing:
        method = "claude:test"

        async def summarize(self, articles: list[object]) -> object:
            raise SummaryRejectedError("no")

    cfg = with_model(test_config, model_dir)
    reg = ProviderRegistry(registry.settings, cfg, registry.http)
    svc = NewsService(session, reg, cfg, get_settings(), summarizer=Failing())  # type: ignore[arg-type]
    res = await svc.ingest(as_of=NOW)
    assert res.scored == 1
    assert any("claude:test rejected" in w for w in res.warnings)
    row = await session.scalar(select(NewsSentiment))
    assert row is not None
    assert row.summary_method == "extractive"


async def test_provider_failures(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed_universe(session)
    FakeNews.fail = True
    with pytest.raises(ProviderUnavailableError, match="every news provider failed"):
        await NewsService(session, registry, test_config, get_settings()).ingest(as_of=NOW)
    cfg = test_config.model_copy(
        update={"providers": test_config.providers.model_copy(update={"news": []})}
    )
    with pytest.raises(ProviderUnavailableError):
        await NewsService(
            session, ProviderRegistry(registry.settings, cfg, registry.http), cfg, get_settings()
        ).ingest(as_of=NOW)


async def test_news_jobs(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
) -> None:
    async with sessionmaker() as s:
        await seed_universe(s)
    seed_articles()
    ctx = JobContext(sessionmaker, get_settings(), test_config, registry, clock=lambda: NOW)

    async def job(t: str) -> uuid.UUID:
        async with sessionmaker() as s:
            j = await jobs_svc.create_job(s, t, {}, created_by="t")
            await s.commit()
            return j.id

    ingest = await execute_job(ctx, await job("news_ingest"))
    assert ingest.status is JobStatus.SUCCEEDED
    assert ingest.result["new_articles"] == 4
    score = await execute_job(ctx, await job("news_score"))
    assert score.status is JobStatus.FAILED  # no model in the test container


async def test_news_api(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    session: AsyncSession,
    dispatcher: RecordingDispatcher,
    model_dir: Path,
) -> None:
    await seed_universe(session)
    seed_articles()
    cfg = with_model(fake_config(get_yaml_config()), model_dir)
    reg = ProviderRegistry(get_settings(), cfg, client.app.state.registry.http)  # type: ignore[attr-defined]
    await NewsService(session, reg, cfg, get_settings()).ingest(as_of=NOW)
    h = auth_headers
    r = await client.get("/api/v1/news", headers=h, params={"symbol": "AAPL"})
    assert r.status_code == 200
    assert r.json()["total"] == 2
    first = r.json()["items"][0]
    assert first["sources"][0]["url"].startswith("https://w.test/")
    assert first["sentiment"]["summary_sources"] == [first["id"]]
    hi = await client.get(
        "/api/v1/news", headers=h, params={"impact": "HIGH", "include_duplicates": True}
    )
    assert hi.json()["total"] >= 1
    one = await client.get(f"/api/v1/news/{first['id']}", headers=h)
    assert one.json()["sentiment"]["label"] in ("POSITIVE", "NEGATIVE", "NEUTRAL")
    assert (await client.get("/api/v1/news/999999", headers=h)).status_code == 404
    status = (await client.get("/api/v1/news/model", headers=h)).json()
    assert status["sentiment_model_available"] is False
    assert status["summarizer"] == "extractive"

    s = await client.post(
        "/api/v1/news/sentiment", headers=h, json={"symbol": "AAPL", "as_of": NOW.isoformat()}
    )
    assert s.status_code == 200, s.text
    assert s.json()["output"]["article_count"] == 2  # stored scores used although no model loaded
    latest = await client.get("/api/v1/news/sentiment/latest", headers=h, params={"symbol": "AAPL"})
    assert latest.json()["agent_run_id"] == s.json()["agent_run_id"]
    assert (
        await client.get("/api/v1/news/sentiment/latest", headers=h, params={"symbol": "EUR_USD"})
    ).status_code == 404
    bad = await client.post(
        "/api/v1/news/sentiment",
        headers=h,
        json={"symbol": "AAPL", "as_of": "2999-01-01T00:00:00Z"},
    )
    assert bad.status_code == 422
    assert (await client.post("/api/v1/news/refresh", headers=h)).status_code == 202
    assert (await client.post("/api/v1/news/score", headers=h)).status_code == 202
    assert len(dispatcher.dispatched) == 2
    assert await session.scalar(select(func.count()).select_from(NewsArticle)) == 6
