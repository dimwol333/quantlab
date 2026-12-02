"""Seed the end-to-end test database with SYNTHETIC data (never real market data).

Used only by the `e2e` compose profile (`make e2e`). It (re)creates the database
named in DATABASE_URL, migrates it, bootstraps the admin user and universe, and
inserts clearly labelled synthetic inputs:

* ~3 years of daily bars for EUR_USD and XAU_USD from a seeded random walk
  (source ``synthetic-e2e``), ending yesterday;
* three news articles with example.com URLs (source ``synthetic-e2e``);
* one high-impact economic event two days ahead;
* one paper portfolio.

Every agent output the E2E tests look at is produced by the real agents from
these inputs through the API and the Celery worker.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import asyncpg
import numpy as np
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.cli import bootstrap
from app.core.db import make_engine, make_sessionmaker
from app.core.enums import ImpactLevel, Timeframe, VolumeType
from app.models.calendar import EconomicEvent
from app.models.market import OHLCV, Symbol
from app.models.news import NewsArticle
from app.models.research import Portfolio

SOURCE = "synthetic-e2e"


async def recreate_database(url: str) -> None:
    sa_url = make_url(url)
    name = sa_url.database
    if not name or not name.endswith("_e2e"):
        raise SystemExit(f"refusing to recreate {name!r}: e2e database names must end in _e2e")
    admin = sa_url.set(drivername="postgresql", database="postgres")
    conn = await asyncpg.connect(admin.render_as_string(hide_password=False))
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()
    db = await asyncpg.connect(
        sa_url.set(drivername="postgresql").render_as_string(hide_password=False)
    )
    try:
        await db.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    finally:
        await db.close()


def weekdays(end: datetime, n: int) -> list[datetime]:
    out: list[datetime] = []
    day = end
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day -= timedelta(days=1)
    return out[::-1]


def random_walk(
    seed: int, n: int, start: float, vol: float, decimals: int
) -> list[tuple[Decimal, ...]]:
    rng = np.random.default_rng(seed)
    closes = start * np.exp(np.cumsum(rng.normal(0.0002, vol, n)))
    rows: list[tuple[Decimal, ...]] = []
    prev = start
    for c in closes:
        o = prev
        hi = max(o, c) * (1 + abs(rng.normal(0, vol / 2)))
        lo = min(o, c) * (1 - abs(rng.normal(0, vol / 2)))
        rows.append(tuple(Decimal(f"{x:.{decimals}f}") for x in (o, hi, lo, c)))
        prev = float(c)
    return rows


async def seed() -> dict[str, int]:
    """Insert the synthetic rows into the freshly migrated database."""
    url = os.environ["DATABASE_URL"]
    await bootstrap()

    now = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    engine = make_engine(url, pooled=False)
    counts: dict[str, int] = {}
    try:
        async with make_sessionmaker(engine)() as session:
            ids = dict((await session.execute(select(Symbol.ticker, Symbol.id))).tuples().all())
            days = weekdays(now - timedelta(days=1), 780)
            specs = [
                ("EUR_USD", 1, 1.08, 0.005, 5, VolumeType.TICK),
                ("XAU_USD", 2, 2400.0, 0.01, 2, VolumeType.TICK),
            ]
            for ticker, seed_, start, vol, dec, vtype in specs:
                for ts, (o, h, lo, c) in zip(
                    days, random_walk(seed_, len(days), start, vol, dec), strict=True
                ):
                    adj = vtype is VolumeType.REAL
                    session.add(
                        OHLCV(
                            symbol_id=ids[ticker],
                            timeframe=Timeframe.D1,
                            ts=ts,
                            open=o,
                            high=h,
                            low=lo,
                            close=c,
                            adj_open=o if adj else None,
                            adj_high=h if adj else None,
                            adj_low=lo if adj else None,
                            adj_close=c if adj else None,
                            volume=1_000_000 if adj else 5_000,
                            volume_type=vtype,
                            source=SOURCE,
                        )
                    )
                counts[f"bars_{ticker}"] = len(days)
            articles = [
                ("EUR_USD", "Synthetic: euro area inflation cools in test scenario", "macro"),
                ("EUR_USD", "Synthetic: central bank holds rates in test scenario", "macro"),
                ("XAU_USD", "Synthetic: gold demand rises in test scenario", "commodities"),
            ]
            for i, (ticker, title, category) in enumerate(articles):
                text = (
                    f"{title}. This article is synthetic test data for QuantLab end-to-end tests."
                )
                session.add(
                    NewsArticle(
                        source=SOURCE,
                        external_id=f"e2e-{i}",
                        url=f"https://example.com/quantlab-e2e/{i}",
                        title=title,
                        publisher="Synthetic Wire",
                        category=category,
                        published_at=now - timedelta(hours=6 * (i + 1)),
                        text=text,
                        content_hash=hashlib.sha256(text.encode()).hexdigest(),
                        related_tickers=[ticker],
                    )
                )
            counts["articles"] = len(articles)
            session.add(
                EconomicEvent(
                    source=SOURCE,
                    external_id="e2e-nfp",
                    event_name="Synthetic Nonfarm Payrolls (test)",
                    country="US",
                    currency="USD",
                    impact=ImpactLevel.HIGH,
                    scheduled_at=now + timedelta(days=2, hours=13),
                    actual=None,
                    forecast=None,
                    previous=None,
                    unit=None,
                    published_at=None,
                    retrieved_at=now,
                )
            )
            session.add(
                Portfolio(
                    name="e2e-research",
                    account_currency="USD",
                    initial_equity=Decimal("100000"),
                    equity=Decimal("98000"),
                    peak_equity=Decimal("100000"),
                )
            )
            await session.commit()
    finally:
        await engine.dispose()
    return counts


def main() -> None:
    asyncio.run(recreate_database(os.environ["DATABASE_URL"]))
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True, cwd="/app")
    print(asyncio.run(seed()))


if __name__ == "__main__":
    main()
