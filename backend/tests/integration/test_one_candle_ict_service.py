"""The ICT one-candle strategies through the backtest service, with an SMT companion."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import UniverseEntry, YamlConfig, get_settings
from app.core.enums import AssetClass, Timeframe
from app.core.market_calendar import expected_bar_starts
from app.models import OHLCV, Symbol
from app.providers.registry import ProviderRegistry
from app.services import jobs as jobs_svc
from app.services.backtests import BacktestService, CompanionDataError, companion_series
from app.services.job_runner import JobContext, execute_job
from app.services.symbols import sync_universe

START = datetime(2024, 1, 7, 22, tzinfo=UTC)
AS_OF = START + timedelta(days=120)


async def add_bars(session: AsyncSession, ticker: str, base: float, seed: int) -> list[datetime]:
    sym = await session.scalar(select(Symbol).where(Symbol.ticker == ticker))
    assert sym is not None
    ts = expected_bar_starts(AssetClass.FX, Timeframe.M15, START, AS_OF - timedelta(minutes=15))
    rng = np.random.default_rng(seed)
    c = base * np.exp(np.cumsum(rng.normal(0, 0.0015, len(ts))))
    o = np.concatenate([[c[0]], c[:-1]])
    rows = [
        {
            "symbol_id": sym.id,
            "timeframe": Timeframe.M15,
            "ts": t,
            "open": Decimal(f"{oo:.4f}"),
            "high": Decimal(f"{max(oo, cc) * 1.0008:.4f}"),
            "low": Decimal(f"{min(oo, cc) * 0.9992:.4f}"),
            "close": Decimal(f"{cc:.4f}"),
            "volume": None,
            "volume_type": "TICK",
            "source": "histdata",
        }
        for t, oo, cc in zip(ts, o, c, strict=True)
    ]
    for i in range(0, len(rows), 2000):
        await session.execute(OHLCV.__table__.insert(), rows[i : i + 2000])
    await session.commit()
    return ts


async def test_smt_strategy_needs_and_uses_the_companion(
    session: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
) -> None:
    await sync_universe(
        session,
        [UniverseEntry(ticker=t, asset_class=AssetClass.FX) for t in ("XAU_USD", "XAG_USD")],
    )
    await session.commit()
    ts = await add_bars(session, "XAU_USD", 2000.0, 1)
    svc = BacktestService(session, registry, test_config)
    grid = {"trigger": ["cisd"], "target_mult": [2.0]}
    with pytest.raises(CompanionDataError, match="XAG_USD has no 15m bars"):
        await svc.run(
            strategy="one_candle_ict_smt",
            ticker="XAU_USD",
            timeframe=Timeframe.M15,
            as_of=AS_OF,
            grid=grid,
        )
    await session.rollback()  # release the failed run's uncommitted strategy rows
    # in a scan, a missing companion only fails the SMT strategy
    async with sessionmaker() as s2:
        job = await jobs_svc.create_job(
            s2,
            "scan",
            {
                "timeframe": "15m",
                "symbols": ["XAU_USD"],
                "strategies": ["one_candle_ict_smt", "one_candle_ict"],
            },
            created_by="t",
        )
        await s2.commit()
    ctx = JobContext(sessionmaker, get_settings(), test_config, registry, clock=lambda: AS_OF)
    done = await execute_job(ctx, job.id)
    assert done.result is not None
    by = {r["strategy"]: r for r in done.result["rows"]}
    assert by["one_candle_ict_smt"]["status"] == "ERROR"
    assert "XAG_USD" in by["one_candle_ict_smt"]["error"]
    assert by["one_candle_ict"]["status"] in ("VALIDATED", "REJECTED")
    # the plain version needs no companion
    bt, res = await svc.run(
        strategy="one_candle_ict", ticker="XAU_USD", timeframe=Timeframe.M15, as_of=AS_OF, grid=grid
    )
    assert bt.timeframe is Timeframe.M15
    assert res.output.status in ("VALIDATED", "REJECTED")

    await add_bars(session, "XAG_USD", 25.0, 2)
    xau = await session.scalar(select(Symbol).where(Symbol.ticker == "XAU_USD"))
    assert xau is not None
    ticker, comp = await companion_series(session, test_config, xau, Timeframe.M15, ts[:5])
    assert ticker == "XAG_USD"
    assert comp is not None
    assert len(comp["companion_close"]) == 5
    assert all(v is not None for v in comp["companion_close"])
    bt2, _ = await svc.run(
        strategy="one_candle_ict_smt",
        ticker="XAU_USD",
        timeframe=Timeframe.M15,
        as_of=AS_OF,
        grid=grid,
    )
    assert bt2.status in ("VALIDATED", "REJECTED")
    # a symbol without a configured companion
    usd_jpy = Symbol(ticker="USD_JPY", asset_class=AssetClass.FX)
    assert await companion_series(session, test_config, usd_jpy, Timeframe.M15, ts) == (None, None)
