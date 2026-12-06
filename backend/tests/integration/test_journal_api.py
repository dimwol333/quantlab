from __future__ import annotations

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import UniverseEntry
from app.core.enums import AssetClass
from app.services.symbols import sync_universe

TRADE = {
    "symbol": "xau_usd",
    "account": "DEMO",
    "direction": "LONG",
    "setup": "candle_range_4h",
    "entry_time": "2024-06-04T13:00:00Z",
    "entry_price": "2350.00",
    "stop_price": "2340.00",
    "target_price": "2370.00",
    "risk_amount": "10",
    "account_balance": "1000",
}


async def test_journal_flow(
    client: httpx.AsyncClient, auth_headers: dict[str, str], session: AsyncSession
) -> None:
    await sync_universe(session, [UniverseEntry(ticker="XAU_USD", asset_class=AssetClass.FX)])
    await session.commit()
    h = auth_headers
    r = await client.post("/api/v1/journal/trades", headers=h, json=TRADE)
    assert r.status_code == 201, r.text
    t = r.json()
    assert (t["symbol"], t["status"], t["session"]) == ("XAU_USD", "OPEN", "New York")
    assert t["r_multiple"] is None
    assert t["planned_r"] == 2.0
    assert t["risk_pct"] == 1.0

    closed = await client.patch(
        f"/api/v1/journal/trades/{t['id']}",
        headers=h,
        json={"exit_time": "2024-06-04T16:00:00Z", "exit_price": "2370.00", "pnl": "19.50"},
    )
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == "CLOSED"
    assert closed.json()["r_multiple"] == 2.0

    loser = {
        **TRADE,
        "direction": "SHORT",
        "stop_price": "2360.00",
        "target_price": None,
        "exit_time": "2024-06-05T09:00:00Z",
        "exit_price": "2360.00",
        "setup": "asia",
    }
    assert (await client.post("/api/v1/journal/trades", headers=h, json=loser)).status_code == 201

    page = (await client.get("/api/v1/journal/trades", headers=h)).json()
    assert page["total"] == 2
    assert page["items"][0]["setup"] == "asia"  # newest first
    only_open = (
        await client.get("/api/v1/journal/trades", headers=h, params={"status": "open"})
    ).json()
    assert only_open["total"] == 0

    stats = (await client.get("/api/v1/journal/stats", headers=h)).json()
    assert stats["trades"] == 2
    assert stats["win_rate"] == 0.5
    assert stats["total_r"] == 1.0
    assert stats["total_pnl"] == 19.5
    assert "Too few" in stats["verdict"]
    assert {r["key"] for r in stats["by_setup"]} == {"candle_range_4h", "asia"}
    by_setup = (
        await client.get("/api/v1/journal/stats", headers=h, params={"setup": "asia"})
    ).json()
    assert by_setup["trades"] == 1
    assert (await client.get("/api/v1/journal/setups", headers=h)).json() == [
        "asia",
        "candle_range_4h",
    ]

    csv_text = (await client.get("/api/v1/journal/export.csv", headers=h)).text
    lines = csv_text.strip().splitlines()
    assert lines[0].startswith("id,symbol,account,direction")
    assert len(lines) == 3
    assert "2.0000" in lines[1]

    # validation
    bad_stop = {**TRADE, "stop_price": "2360.00"}
    assert (
        await client.post("/api/v1/journal/trades", headers=h, json=bad_stop)
    ).status_code == 422
    half_close = {**TRADE, "exit_price": "2355"}
    assert (
        await client.post("/api/v1/journal/trades", headers=h, json=half_close)
    ).status_code == 422
    early_exit = {**TRADE, "exit_time": "2024-06-01T00:00:00Z", "exit_price": "2355"}
    assert (
        await client.post("/api/v1/journal/trades", headers=h, json=early_exit)
    ).status_code == 422
    bad_target = {**TRADE, "target_price": "2300"}
    assert (
        await client.post("/api/v1/journal/trades", headers=h, json=bad_target)
    ).status_code == 422
    unknown = {**TRADE, "symbol": "ZZZ_YYY"}
    assert (await client.post("/api/v1/journal/trades", headers=h, json=unknown)).status_code == 404
    assert (
        await client.patch("/api/v1/journal/trades/999", headers=h, json={"notes": "x"})
    ).status_code == 404
    bad_patch = await client.patch(
        f"/api/v1/journal/trades/{t['id']}", headers=h, json={"stop_price": "2400"}
    )
    assert bad_patch.status_code == 422
    assert (await client.get(f"/api/v1/journal/trades/{t['id']}", headers=h)).json()[
        "stop_price"
    ] == "2340.0000000000"
    assert (await client.get("/api/v1/journal/trades/999", headers=h)).status_code == 404

    assert (await client.delete(f"/api/v1/journal/trades/{t['id']}", headers=h)).status_code == 204
    assert (await client.delete(f"/api/v1/journal/trades/{t['id']}", headers=h)).status_code == 404
    assert (await client.get("/api/v1/journal/stats")).status_code == 401
