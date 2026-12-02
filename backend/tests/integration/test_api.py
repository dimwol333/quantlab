from __future__ import annotations

from datetime import UTC, datetime

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import UniverseEntry, get_yaml_config
from app.core.enums import AssetClass, Timeframe
from app.providers.base import OHLCVBatch
from app.services.calendars import CalendarService
from app.services.market_data import MarketDataService
from app.services.symbols import sync_universe
from tests.conftest import RecordingDispatcher
from tests.fakes import FakeEcon, FakeStock, econ_event, fake_config, make_bars

AS_OF = datetime(2024, 1, 20, tzinfo=UTC)


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


async def _seed(client: httpx.AsyncClient, session: AsyncSession) -> None:
    await sync_universe(
        session,
        [
            UniverseEntry(
                ticker="ACME", asset_class=AssetClass.STOCK, sector="Tech", currency="USD"
            ),
            UniverseEntry(ticker="EUR_USD", asset_class=AssetClass.FX),
        ],
    )
    await session.commit()
    cfg = fake_config(get_yaml_config())
    from app.providers.registry import ProviderRegistry

    reg = ProviderRegistry(client.app.state.registry.settings, cfg, client.app.state.registry.http)  # type: ignore[attr-defined]
    bars = make_bars(
        AssetClass.STOCK, Timeframe.D1, utc(2024, 1, 2), utc(2024, 1, 12, 23), adjusted=True
    )
    FakeStock.batches[("ACME", Timeframe.D1)] = OHLCVBatch(bars=bars[:2] + bars[3:])
    await MarketDataService(session, reg, cfg).ingest(
        "ACME", Timeframe.D1, as_of=AS_OF, start=utc(2024, 1, 2)
    )
    FakeEcon.events = [econ_event(utc(2024, 1, 25, 13, 30))]
    await CalendarService(session, reg, cfg).refresh(as_of=AS_OF)


async def test_health_and_openapi(client: httpx.AsyncClient) -> None:
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json()["database"] is True
    assert r.json()["redis"] is True
    spec = (await client.get("/openapi.json")).json()
    for path in ("/api/v1/market-data/ohlcv", "/api/v1/jobs/{job_id}", "/api/v1/auth/token"):
        assert path in spec["paths"]
    assert "never places orders" in spec["info"]["description"]
    assert spec["components"]["schemas"]["BackfillRequest"]["properties"]["symbol"]["examples"] == [
        "EUR_USD"
    ]


async def test_auth_flow(client: httpx.AsyncClient, auth_headers: dict[str, str]) -> None:
    assert (await client.get("/api/v1/market-data/symbols")).status_code == 401
    bad = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401
    wrong = await client.post("/api/v1/auth/token", data={"username": "admin", "password": "wrong"})
    assert wrong.status_code == 401
    me = await client.get("/api/v1/auth/me", headers=auth_headers)
    assert me.json() == {"username": "admin", "is_admin": True}


async def test_symbols_endpoints(
    client: httpx.AsyncClient, auth_headers: dict[str, str], session: AsyncSession
) -> None:
    await _seed(client, session)
    r = await client.get(
        "/api/v1/market-data/symbols", params={"asset_class": "FX"}, headers=auth_headers
    )
    assert r.json()["total"] == 1
    assert r.json()["items"][0]["base_currency"] == "EUR"
    created = await client.post(
        "/api/v1/market-data/symbols",
        headers=auth_headers,
        json={"ticker": "USD_JPY", "asset_class": "FX"},
    )
    assert created.status_code == 201
    assert created.json()["quote_currency"] == "JPY"
    invalid = await client.post(
        "/api/v1/market-data/symbols",
        headers=auth_headers,
        json={"ticker": "usdjpy", "asset_class": "FX"},
    )
    assert invalid.status_code == 422
    detail = await client.get("/api/v1/market-data/symbols/acme", headers=auth_headers)
    assert detail.json()["sector"] == "Tech"
    assert (
        await client.get("/api/v1/market-data/symbols/NOPE", headers=auth_headers)
    ).status_code == 404


async def test_ohlcv_endpoint(
    client: httpx.AsyncClient, auth_headers: dict[str, str], session: AsyncSession
) -> None:
    await _seed(client, session)
    url = "/api/v1/market-data/ohlcv"
    r = await client.get(
        url, headers=auth_headers, params={"symbol": "ACME", "timeframe": "1d", "limit": 3}
    )
    body = r.json()
    assert r.status_code == 200
    assert body["total"] == 8
    assert len(body["items"]) == 3
    first = body["items"][0]
    assert first["ts"] == "2024-01-02T14:30:00Z"
    assert first["volume_type"] == "REAL"
    assert first["adjusted"] is False
    assert isinstance(first["close"], str)
    adj = await client.get(
        url,
        headers=auth_headers,
        params={
            "symbol": "ACME",
            "timeframe": "1d",
            "adjusted": "true",
            "start": "2024-01-03T00:00:00Z",
            "end": "2024-01-31T00:00:00Z",
            "offset": 1,
        },
    )
    assert adj.json()["total"] == 7
    assert adj.json()["items"][0]["adjusted"] is True
    naive = await client.get(
        url,
        headers=auth_headers,
        params={"symbol": "ACME", "timeframe": "1d", "start": "2024-01-03T00:00:00"},
    )
    assert naive.status_code == 422
    assert (
        await client.get(url, headers=auth_headers, params={"symbol": "ACME", "timeframe": "2h"})
    ).status_code == 422


async def test_series_gaps_actions_calendars_providers(
    client: httpx.AsyncClient, auth_headers: dict[str, str], session: AsyncSession
) -> None:
    await _seed(client, session)
    h = auth_headers
    series = (await client.get("/api/v1/market-data/series", headers=h)).json()
    assert series[0]["symbol"] == "ACME"
    assert series[0]["open_gaps"] == 1
    gaps = (
        await client.get(
            "/api/v1/market-data/gaps", headers=h, params={"symbol": "ACME", "timeframe": "1d"}
        )
    ).json()
    assert gaps["total"] == 1
    assert gaps["items"][0]["missing_bars"] == 1
    allg = await client.get(
        "/api/v1/market-data/gaps", headers=h, params={"symbol": "ACME", "include_resolved": "true"}
    )
    assert allg.json()["total"] == 1
    actions = await client.get(
        "/api/v1/market-data/corporate-actions", headers=h, params={"symbol": "ACME"}
    )
    assert actions.json() == []
    econ = await client.get(
        "/api/v1/market-data/economic-events",
        headers=h,
        params={"currency": "USD", "impact": "HIGH", "start": "2024-01-01T00:00:00Z"},
    )
    assert econ.json()["total"] == 1
    assert econ.json()["items"][0]["event_name"] == "CPI"
    earn = await client.get(
        "/api/v1/market-data/earnings-events", headers=h, params={"symbol": "ACME"}
    )
    assert earn.json()["total"] == 0
    providers = (await client.get("/api/v1/market-data/providers", headers=h)).json()
    by_name = {p["name"]: p for p in providers}
    assert by_name["yfinance"]["enabled"] is True
    assert by_name["oanda"] == {
        "name": "oanda",
        "capability": "ohlcv",
        "enabled": False,
        "reason": "missing OANDA_API_TOKEN",
    }


async def test_jobs_and_audit(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    session: AsyncSession,
    dispatcher: RecordingDispatcher,
) -> None:
    await _seed(client, session)
    h = auth_headers
    r = await client.post(
        "/api/v1/market-data/backfill",
        headers=h,
        json={"symbol": "eur_usd", "timeframe": "1h", "start": "2024-01-01T00:00:00Z"},
    )
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    assert dispatcher.dispatched == [job_id]
    assert r.json()["poll_url"] == f"/api/v1/jobs/{job_id}"
    job = (await client.get(f"/api/v1/jobs/{job_id}", headers=h)).json()
    assert job["status"] == "PENDING"
    assert job["params"]["symbol"] == "EUR_USD"
    assert job["params"]["start"] == "2024-01-01T00:00:00+00:00"
    bad = await client.post(
        "/api/v1/market-data/backfill",
        headers=h,
        json={
            "symbol": "EUR_USD",
            "timeframe": "1h",
            "start": "2024-01-02T00:00:00Z",
            "end": "2024-01-01T00:00:00Z",
        },
    )
    assert bad.status_code == 422
    naive = await client.post(
        "/api/v1/market-data/backfill",
        headers=h,
        json={"symbol": "EUR_USD", "timeframe": "1h", "start": "2024-01-02T00:00:00"},
    )
    assert naive.status_code == 422
    assert (
        await client.post(
            "/api/v1/market-data/backfill", headers=h, json={"symbol": "NOPE", "timeframe": "1h"}
        )
    ).status_code == 404
    assert (
        await client.post("/api/v1/market-data/calendars/refresh", headers=h)
    ).status_code == 202
    assert (await client.post("/api/v1/market-data/gap-scan", headers=h)).status_code == 202
    jobs = (await client.get("/api/v1/jobs", headers=h, params={"job_type": "gap_scan"})).json()
    assert jobs["total"] == 1
    assert (
        await client.get("/api/v1/jobs/00000000-0000-0000-0000-000000000000", headers=h)
    ).status_code == 404

    runs = (
        await client.get(
            "/api/v1/agent-runs", headers=h, params={"agent_name": "market_data", "symbol": "acme"}
        )
    ).json()
    assert runs["total"] == 1
    run_id = runs["items"][0]["id"]
    run = (await client.get(f"/api/v1/agent-runs/{run_id}", headers=h)).json()
    assert run["output_payload"]["symbol"] == "ACME"
    assert run["git_commit"]
    assert (await client.get("/api/v1/agent-runs", headers=h, params={"job_id": job_id})).json()[
        "total"
    ] == 0
    assert (
        await client.get("/api/v1/agent-runs/00000000-0000-0000-0000-000000000000", headers=h)
    ).status_code == 404


async def test_non_admin_cannot_create_symbols(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    from app.core.config import get_settings
    from app.core.security import create_access_token, hash_password
    from app.models import User

    session.add(
        User(
            username="viewer",
            password_hash=hash_password("pw-viewer"),
            is_admin=False,
            is_active=True,
        )
    )
    await session.commit()
    token, _ = create_access_token("viewer", get_settings())
    r = await client.post(
        "/api/v1/market-data/symbols",
        headers={"Authorization": f"Bearer {token}"},
        json={"ticker": "NVDA", "asset_class": "STOCK"},
    )
    assert r.status_code == 403
    ghost, _ = create_access_token("ghost", get_settings())
    assert (
        await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {ghost}"})
    ).status_code == 401
