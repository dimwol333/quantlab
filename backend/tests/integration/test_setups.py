"""Live liquidity-sweep setups (service + API) on hand-built price histories."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import UniverseEntry, YamlConfig
from app.core.enums import AssetClass, Timeframe
from app.core.market_calendar import expected_bar_starts
from app.models import OHLCV, Symbol
from app.providers.registry import ProviderRegistry
from app.services.backtests import BacktestService
from app.services.setups import SetupError, SweepSetupService
from app.services.symbols import sync_universe

AS_OF = datetime(2024, 6, 1, tzinfo=UTC)
SWEEP = (104.0, 106.5, 103.5, 104.0)  # wick above the range high, close back inside
INSIDE = (103.8, 104.2, 102.9, 103.0)
ENDINGS: dict[str, list[tuple[float, float, float, float]]] = {
    "ACME": [SWEEP, INSIDE, (103.0, 103.4, 102.5, 102.8)],  # filled, still open
    "BETA": [SWEEP, (104.5, 108.0, 104.0, 107.5), (107.0, 107.5, 106.0, 106.5)],  # stopped
    # target reached; the close stays below the range low (otherwise it is a new sweep)
    "GAMMA": [SWEEP, (103.0, 103.5, 94.0, 94.2)],
    "DELTA": [SWEEP],  # sweep on the last bar: entry pending at the next open
    "OLDY": [SWEEP] + [INSIDE] * 15,  # too long ago for within=10
}


async def seed(session: AsyncSession) -> None:
    await sync_universe(
        session,
        [UniverseEntry(ticker=t, asset_class=AssetClass.STOCK, currency="USD") for t in ENDINGS]
        + [UniverseEntry(ticker="EUR_USD", asset_class=AssetClass.FX)],
    )
    await session.commit()
    starts = expected_bar_starts(
        AssetClass.STOCK, Timeframe.D1, AS_OF - timedelta(days=600), AS_OF - timedelta(days=1)
    )
    for ticker, ending in ENDINGS.items():
        sym = await session.scalar(select(Symbol).where(Symbol.ticker == ticker))
        assert sym is not None
        base = len(starts) - len(ending)
        c = [100 + 5 * math.sin(2 * math.pi * k / 20) for k in range(base)]
        o = [c[0], *c[:-1]]
        bars = [
            (a, max(a, b) + 0.3, min(a, b) - 0.3, b) for a, b in zip(o, c, strict=True)
        ] + ending
        for ts, (op, hi, lo, cl) in zip(starts, bars, strict=True):
            session.add(
                OHLCV(
                    symbol_id=sym.id,
                    timeframe=Timeframe.D1,
                    ts=ts,
                    open=Decimal(f"{op:.4f}"),
                    high=Decimal(f"{hi:.4f}"),
                    low=Decimal(f"{lo:.4f}"),
                    close=Decimal(f"{cl:.4f}"),
                    volume=1000,
                    volume_type="REAL",
                    source="fake_stock",
                )
            )
    await session.commit()


async def test_sweep_setups_report_levels_and_status(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed(session)
    svc = SweepSetupService(session, registry, test_config)
    rows = await svc.setups(
        strategy="liquidity_sweep", timeframe=Timeframe.D1, as_of=AS_OF, within=10
    )
    by = {r["symbol"]: r for r in rows}
    assert set(by) == {"ACME", "BETA", "GAMMA", "DELTA"}  # OLDY is outside the window
    assert {k: v["status"] for k, v in by.items()} == {
        "ACME": "ACTIVE",
        "BETA": "STOPPED",
        "GAMMA": "TARGET_HIT",
        "DELTA": "PENDING",
    }
    acme = by["ACME"]
    assert acme["direction"] == "SHORT"
    assert acme["swept_side"] == "BUYSIDE"
    assert acme["swept_level"] == acme["range_high"]
    assert 104.0 < acme["swept_level"] < 106.5
    assert acme["sweep_extreme"] == 106.5
    assert acme["entry"] == 103.8  # the open after the sweep
    assert acme["stop"] > 106.5  # beyond the wick plus the ATR buffer
    assert acme["target"] == pytest.approx(acme["range_low"])  # opposite external liquidity
    assert acme["risk_reward"] == pytest.approx(
        (acme["entry"] - acme["target"]) / (acme["stop"] - acme["entry"])
    )
    assert acme["bars_ago"] == 2
    assert acme["rr_below_min"] is False
    assert acme["backtest_status"] == "NOT_TESTED"
    assert by["DELTA"]["filled_at"] is None
    assert by["DELTA"]["entry"] == 104.0
    # open/pending setups come first
    assert [r["status"] for r in rows][:2] == ["PENDING", "ACTIVE"]

    # parameters and status come from the latest backtest of that strategy
    bt, _ = await BacktestService(session, registry, test_config).run(
        strategy="liquidity_sweep",
        ticker="ACME",
        timeframe=Timeframe.D1,
        as_of=AS_OF,
        grid={"range_period": [40], "swing": [2], "target_frac": [1.0]},
    )
    again = await svc.setups(
        strategy="liquidity_sweep", timeframe=Timeframe.D1, as_of=AS_OF, within=10
    )
    acme2 = next(r for r in again if r["symbol"] == "ACME")
    assert acme2["backtest_status"] == bt.status
    assert acme2["backtest_id"] == str(bt.id)
    assert (acme2["params"]["range_period"], acme2["params"]["swing"]) == (40, 2)
    assert acme2["target"] == pytest.approx(acme2["range_low"])
    # a midpoint target here pays less than min_rr (1.5) x the risk: no setup
    halfway = await BacktestService(session, registry, test_config).run(
        strategy="liquidity_sweep",
        ticker="ACME",
        timeframe=Timeframe.D1,
        as_of=AS_OF,
        grid={"range_period": [40], "swing": [2], "target_frac": [0.5]},
    )
    assert halfway
    filtered = await svc.setups(
        strategy="liquidity_sweep", timeframe=Timeframe.D1, as_of=AS_OF, within=10
    )
    assert "ACME" not in {r["symbol"] for r in filtered}

    assert (
        await svc.setups(
            strategy="liquidity_sweep",
            timeframe=Timeframe.D1,
            as_of=AS_OF,
            asset_class=AssetClass.FX,
        )
        == []
    )
    with pytest.raises(SetupError):
        await svc.setups(strategy="macd_trend", timeframe=Timeframe.D1, as_of=AS_OF)


async def test_sweep_setups_api(
    client: httpx.AsyncClient, auth_headers: dict[str, str], session: AsyncSession
) -> None:
    await seed(session)
    r = await client.get(
        "/api/v1/setups/sweeps",
        headers=auth_headers,
        params={"strategy": "liquidity_sweep", "timeframe": "1d", "within": 10},
    )
    assert r.status_code == 200
    body = r.json()
    assert {s["symbol"] for s in body} == {"ACME", "BETA", "GAMMA", "DELTA"}
    assert all(s["backtest_status"] == "NOT_TESTED" for s in body)
    session_sweeps = await client.get(
        "/api/v1/setups/sweeps", headers=auth_headers, params={"strategy": "session_sweep"}
    )
    assert session_sweeps.status_code == 200
    bad = await client.get(
        "/api/v1/setups/sweeps", headers=auth_headers, params={"strategy": "macd_trend"}
    )
    assert bad.status_code == 422
    assert (await client.get("/api/v1/setups/sweeps")).status_code == 401
