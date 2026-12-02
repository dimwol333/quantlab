"""News adapters: RSS/Atom feeds and Finnhub news.

Only items that carry a publication time are kept, because point-in-time use
needs it. Article text is the feed's description or summary (an excerpt), with
HTML stripped. Full article pages are not scraped.
"""

from __future__ import annotations

import calendar
from datetime import UTC, date, datetime
from typing import Any

import feedparser

from app.agents.news.text import strip_html
from app.providers.base import (
    NewsArticleRecord,
    NewsBatch,
    NewsProvider,
    ProviderError,
    ProviderRequestError,
    ProviderUnavailableError,
)
from app.providers.http import HttpStatusError
from app.providers.registry import register_provider

FINNHUB = "https://finnhub.io/api/v1"


def parse_feed(
    body: str, *, source: str, publisher: str, category: str | None, tickers: list[str]
) -> tuple[list[NewsArticleRecord], int]:
    """Parse RSS/Atom text. Returns (articles, items skipped for lack of a date or link)."""
    parsed = feedparser.parse(body)
    out: list[NewsArticleRecord] = []
    skipped = 0
    for entry in parsed.entries:
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        link = entry.get("link")
        title = strip_html(entry.get("title", ""))
        if not stamp or not link or not title:
            skipped += 1
            continue
        published = datetime.fromtimestamp(calendar.timegm(stamp), tz=UTC)
        text = strip_html(entry.get("summary", "") or entry.get("description", ""))
        out.append(
            NewsArticleRecord(
                source=source,
                external_id=str(entry.get("id") or link),
                url=str(link),
                title=title,
                publisher=publisher,
                published_at=published,
                text=text,
                category=category,
                related_tickers=tickers,
            )
        )
    return out, skipped


@register_provider
class RssNews(NewsProvider):
    name = "rss"

    async def fetch_news(self, start: datetime, end: datetime, tickers: list[str]) -> NewsBatch:
        cfg = self.config.news
        headers = {"User-Agent": cfg.http_user_agent}
        jobs: list[tuple[str, str, str, str | None, list[str]]] = [
            (f.name, f.url, f.publisher, f.category, []) for f in cfg.rss_feeds
        ]
        for tf in cfg.ticker_feeds:
            jobs += [
                (tf.name, tf.url_template.format(ticker=t), tf.publisher, "company", [t])
                for t in tickers
            ]
        articles: list[NewsArticleRecord] = []
        warnings: list[str] = []
        failures = 0
        for feed_name, url, publisher, category, feed_tickers in jobs:
            try:
                body = await self.http.get_text(url, headers=headers)
            except HttpStatusError as exc:
                failures += 1
                warnings.append(f"feed {feed_name} failed: HTTP {exc.status_code}")
                continue
            items, skipped = parse_feed(
                body,
                source=f"rss:{feed_name}",
                publisher=publisher,
                category=category,
                tickers=feed_tickers,
            )
            if skipped:
                warnings.append(f"feed {feed_name}: {skipped} item(s) without date/link skipped")
            articles += [a for a in items if start <= a.published_at <= end]
        if jobs and failures == len(jobs):
            raise ProviderRequestError("rss: every feed failed; " + "; ".join(warnings))
        return NewsBatch(articles=articles, warnings=warnings)


def parse_finnhub_news(items: list[dict[str, Any]], ticker: str | None) -> list[NewsArticleRecord]:
    out: list[NewsArticleRecord] = []
    for it in items:
        if not it.get("url") or not it.get("headline") or not it.get("datetime"):
            continue
        related = [ticker] if ticker else []
        related += [t.strip().upper() for t in str(it.get("related") or "").split(",") if t.strip()]
        out.append(
            NewsArticleRecord(
                source="finnhub_news",
                external_id=str(it.get("id") or it["url"]),
                url=str(it["url"]),
                title=strip_html(str(it["headline"])),
                publisher=str(it.get("source") or "Finnhub"),
                published_at=datetime.fromtimestamp(int(it["datetime"]), tz=UTC),
                text=strip_html(str(it.get("summary") or "")),
                category=it.get("category"),
                related_tickers=sorted(set(related)),
            )
        )
    return out


@register_provider
class FinnhubNews(NewsProvider):
    name = "finnhub_news"
    required_secrets = ("finnhub_api_key",)

    async def _get(self, path: str, params: dict[str, str]) -> Any:
        try:
            return await self.http.get_json(
                f"{FINNHUB}{path}",
                params=params,
                headers={"X-Finnhub-Token": self._secret("finnhub_api_key")},
            )
        except HttpStatusError as exc:
            if exc.status_code in (401, 403):
                raise ProviderUnavailableError("finnhub_news: access denied") from exc
            raise ProviderRequestError(f"finnhub_news: HTTP {exc.status_code}") from exc

    async def fetch_news(self, start: datetime, end: datetime, tickers: list[str]) -> NewsBatch:
        frm: date = start.date()
        to: date = end.date()
        articles: list[NewsArticleRecord] = []
        warnings: list[str] = []
        for t in tickers:
            try:
                items = await self._get(
                    "/company-news", {"symbol": t, "from": frm.isoformat(), "to": to.isoformat()}
                )
            except ProviderUnavailableError:
                raise
            except ProviderError as exc:
                warnings.append(f"{t}: {exc}")
                continue
            articles += parse_finnhub_news(items or [], t)
        general = await self._get("/news", {"category": "forex"})
        articles += parse_finnhub_news(general or [], None)
        return NewsBatch(
            articles=[a for a in articles if start <= a.published_at <= end], warnings=warnings
        )
