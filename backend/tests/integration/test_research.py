"""Risk (Agent 7) and backtests (Agent 5): services, jobs, API."""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import UniverseEntry, YamlConfig, get_settings, get_yaml_config
from app.core.enums import AssetClass, Direction, JobStatus, Timeframe
from app.core.market_calendar import expected_bar_starts
from app.models import (
    OHLCV,
    Backtest,
    BacktestMetric,
    EquityCurvePoint,
    RiskSnapshot,
    Symbol,
    TradeLog,
)
from app.providers.registry import ProviderRegistry
from app.services import job_runner
from app.services import jobs as jobs_svc
from app.services.backtests import BacktestDataError, BacktestService
from app.services.job_runner import JobContext, execute_job
from app.services.risk import PortfolioNotFoundError, RiskDataError, RiskService
from app.services.symbols import sync_universe
from tests.conftest import RecordingDispatcher
from tests.fakes import fake_config

AS_OF = datetime(2024, 6, 1, tzinfo=UTC)
START = datetime(2021, 6, 1, tzinfo=UTC)
D = Decimal
GRID = {"fast": [5, 10], "slow": [20, 30], "atr_mult": [3.0]}


async def seed(session: AsyncSession) -> None:
    await sync_universe(
        session,
        [
            UniverseEntry(
                ticker="ACME", asset_class=AssetClass.STOCK, currency="USD", sector="Tech"
            ),
            UniverseEntry(
                ticker="BETA", asset_class=AssetClass.STOCK, currency="USD", sector="Tech"
            ),
            UniverseEntry(ticker="EUR_USD", asset_class=AssetClass.FX),
            UniverseEntry(ticker="USD_JPY", asset_class=AssetClass.FX),
            UniverseEntry(ticker="EUR_JPY", asset_class=AssetClass.FX),
            UniverseEntry(ticker="GBP_CHF", asset_class=AssetClass.FX),
        ],
    )
    await session.commit()
    ids = {s.ticker: s for s in await session.scalars(select(Symbol))}

    def rows(
        ticker: str, base: float, amp: float, src: str, phase: float = 0.0
    ) -> list[dict[str, object]]:
        sym = ids[ticker]
        out = []
        for i, ts in enumerate(expected_bar_starts(sym.asset_class, Timeframe.D1, START, AS_OF)):
            c = base + amp * math.sin(2 * math.pi * i / 40 + phase) + 0.001 * base * ((i * 7) % 5)
            o = base + amp * math.sin(2 * math.pi * (i - 1) / 40 + phase)
            out.append(
                {
                    "symbol_id": sym.id,
                    "timeframe": Timeframe.D1,
                    "ts": ts,
                    "open": D(f"{o:.5f}"),
                    "high": D(f"{max(o, c) + amp * 0.02:.5f}"),
                    "low": D(f"{min(o, c) - amp * 0.02:.5f}"),
                    "close": D(f"{c:.5f}"),
                    "adj_open": None,
                    "adj_high": None,
                    "adj_low": None,
                    "adj_close": None,
                    "volume": 1000,
                    "volume_type": "REAL" if sym.asset_class is AssetClass.STOCK else "TICK",
                    "source": src,
                }
            )
        return out

    for args in (
        ("ACME", 100.0, 10.0, "fake_stock"),
        ("BETA", 50.0, 5.0, "fake_stock"),
        ("EUR_USD", 1.08, 0.03, "fake_fx"),
        ("USD_JPY", 150.0, 4.0, "fake_fx", 1.0),
        ("EUR_JPY", 162.0, 4.0, "fake_fx", 2.0),
        ("GBP_CHF", 1.12, 0.02, "fake_fx"),
    ):
        batch = rows(*args)  # type: ignore[arg-type]
        for i in range(0, len(batch), 500):
            await session.execute(OHLCV.__table__.insert(), batch[i : i + 500])
    await session.commit()


# ----------------------------------------------------------------- risk


async def test_risk_portfolio_and_assessments(
    session: AsyncSession, test_config: YamlConfig
) -> None:
    await seed(session)
    svc = RiskService(session, test_config)
    pf = await svc.create_portfolio("research", "usd", D(100_000))
    assert pf.account_currency == "USD"
    assert pf.peak_equity == D(100_000)
    pos = await svc.add_position(
        pf.id, "BETA", Direction.LONG, 500, D("50"), D("45"), AS_OF - timedelta(days=5)
    )

    run, out = await svc.assess(
        ticker="ACME", direction=Direction.LONG, as_of=AS_OF, portfolio_id=pf.id
    )
    assert out.stop_method == "atr"
    assert out.units > 0
    assert out.entry_price > 0
    assert run.agent_name == "risk"
    assert run.input_payload["daily_closes_sha256"]
    corr = next(c for c in out.limit_checks if c.name == "correlated_risk")
    assert "BETA" in corr.detail  # same-phase sine series are highly correlated
    row = await session.scalar(select(RiskSnapshot))
    assert row is not None
    assert row.portfolio_id == pf.id
    assert row.approved == out.approved
    assert len(await svc.snapshots(pf.id, 10, 0)) == 1

    _, fx = await svc.assess(
        ticker="EUR_JPY",
        direction=Direction.SHORT,
        as_of=AS_OF,
        portfolio_id=None,
        equity=D(50_000),
        account_currency="USD",
        stop_price=None,
    )
    assert fx.lots is not None
    assert fx.pip_value_per_lot is not None
    assert fx.units % 1000 == 0
    _, explicit = await svc.assess(
        ticker="EUR_USD",
        direction=Direction.LONG,
        as_of=AS_OF,
        portfolio_id=None,
        equity=D(50_000),
        account_currency="USD",
        entry_price=D("1.10"),
        stop_price=D("1.09"),
        structure_target=D("1.13"),
    )
    assert explicit.units == 50_000
    assert explicit.risk_reward_ratio == pytest.approx(3.0)

    closed = await svc.close_position(pos.id, D("52"), AS_OF)
    assert closed.realized_pnl == D("1000.00")
    assert not closed.is_open
    refreshed = await svc.get_portfolio(pf.id)
    assert refreshed.equity == D("101000.00")
    assert refreshed.peak_equity == D("101000.00")

    with pytest.raises(PortfolioNotFoundError):
        await svc.get_portfolio(999)
    with pytest.raises(PortfolioNotFoundError):
        await svc.close_position(pos.id, D("1"), AS_OF)
    with pytest.raises(ValueError, match="equity and account_currency"):
        await svc.assess(ticker="ACME", direction=Direction.LONG, as_of=AS_OF, portfolio_id=None)
    with pytest.raises(RiskDataError, match="pass entry_price"):
        await svc.assess(
            ticker="ACME",
            direction=Direction.LONG,
            as_of=START - timedelta(days=10),
            portfolio_id=None,
            equity=D(1000),
            account_currency="USD",
        )
    with pytest.raises(RiskDataError, match="ATR"):
        await svc.assess(
            ticker="ACME",
            direction=Direction.LONG,
            as_of=START + timedelta(days=5),
            portfolio_id=None,
            equity=D(1000),
            account_currency="USD",
        )
    with pytest.raises(ValueError, match="rate path"):
        await svc.assess(
            ticker="GBP_CHF",
            direction=Direction.LONG,
            as_of=AS_OF,
            portfolio_id=None,
            equity=D(1000),
            account_currency="USD",
        )
    chf = await svc.add_position(pf.id, "GBP_CHF", Direction.LONG, 1000, D("1.1"), D("1.0"), AS_OF)
    with pytest.raises(RiskDataError):
        await svc.close_position(chf.id, D("1.2"), AS_OF)


# ----------------------------------------------------------------- backtests


async def test_backtest_service_persists_everything(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed(session)
    svc = BacktestService(session, registry, test_config)
    bt, res = await svc.run(
        strategy="ma_crossover_atr", ticker="ACME", timeframe=Timeframe.D1, as_of=AS_OF, grid=GRID
    )
    out = res.output
    assert bt.status == out.status
    assert bt.params == out.best_params
    assert bt.git_commit
    assert bt.data_start == out.data_start
    assert bt.holdout_start > bt.data_start
    assert await session.scalar(select(func.count()).select_from(BacktestMetric)) == 33
    assert await session.scalar(select(func.count()).select_from(TradeLog)) == len(res.trades)
    assert await session.scalar(select(func.count()).select_from(EquityCurvePoint)) == len(
        res.equity_curve
    )
    trades, total = await svc.trades(bt.id, 5, 0)
    assert total == len(res.trades)
    assert trades[0].seq == 0
    curve, n = await svc.equity(bt.id, 3, 0)
    assert n == len(res.equity_curve)
    assert curve[0].equity == D("100000")
    listed, cnt = await svc.list_backtests(
        ticker="acme",
        strategy="ma_crossover_atr",
        status=out.status,
        timeframe=Timeframe.D1,
        limit=10,
        offset=0,
    )
    assert cnt == 1
    assert listed[0][1] == "ACME"
    assert listed[0][2] == "ma_crossover_atr"
    assert (await svc.get(bt.id)) is not None
    assert (await svc.get(uuid.uuid4())) is None
    # same code -> same strategy version row
    v1 = await svc.strategy_version("ma_crossover_atr")
    assert v1.id == bt.strategy_version_id


async def test_backtest_currency_conversion(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed(session)
    svc = BacktestService(session, registry, test_config)
    _, jpy = await svc.run(
        strategy="ma_crossover_atr",
        ticker="USD_JPY",
        timeframe=Timeframe.D1,
        as_of=AS_OF,
        grid=GRID,
    )
    _, cross = await svc.run(
        strategy="ma_crossover_atr",
        ticker="EUR_JPY",
        timeframe=Timeframe.D1,
        as_of=AS_OF,
        grid=GRID,
    )
    assert jpy.trades
    assert cross.trades
    assert all(abs(t.net_pnl) < 100_000 for t in cross.trades)  # converted to USD, not JPY
    with pytest.raises(BacktestDataError, match="conversion"):
        await svc.run(
            strategy="ma_crossover_atr",
            ticker="GBP_CHF",
            timeframe=Timeframe.D1,
            as_of=AS_OF,
            grid=GRID,
        )
    with pytest.raises(BacktestDataError, match="no completed bars"):
        await svc.run(
            strategy="ma_crossover_atr", ticker="ACME", timeframe=Timeframe.H1, as_of=AS_OF
        )


async def test_long_equity_curves_are_stored_thinned(
    session: AsyncSession,
    registry: ProviderRegistry,
    test_config: YamlConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed(session)
    monkeypatch.setattr("app.services.backtests.MAX_STORED_EQUITY_POINTS", 100)
    bt, res = await BacktestService(session, registry, test_config).run(
        strategy="ma_crossover_atr", ticker="ACME", timeframe=Timeframe.D1, as_of=AS_OF, grid=GRID
    )
    stored = list(
        await session.scalars(
            select(EquityCurvePoint)
            .where(EquityCurvePoint.backtest_id == bt.id)
            .order_by(EquityCurvePoint.ts)
        )
    )
    full = res.equity_curve
    assert len(full) > 100
    assert 50 < len(stored) <= 102  # about the cap, never far above it
    assert stored[0].ts == full[0][0]
    assert stored[-1].ts == full[-1][0]
    deepest = max(full, key=lambda p: p[2])
    assert any(p.ts == deepest[0] for p in stored)


async def test_backtest_runs_on_4h_bars(
    session: AsyncSession, registry: ProviderRegistry, test_config: YamlConfig
) -> None:
    await seed(session)
    acme = await session.scalar(select(Symbol).where(Symbol.ticker == "ACME"))
    assert acme is not None
    starts = expected_bar_starts(AssetClass.STOCK, Timeframe.H4, AS_OF - timedelta(days=900), AS_OF)
    rows = []
    for i, ts in enumerate(starts):
        c = 100 + 8 * math.sin(2 * math.pi * i / 60) + 0.1 * ((i * 7) % 5)
        o = 100 + 8 * math.sin(2 * math.pi * (i - 1) / 60)
        rows.append(
            {
                "symbol_id": acme.id,
                "timeframe": Timeframe.H4,
                "ts": ts,
                "open": D(f"{o:.4f}"),
                "high": D(f"{max(o, c) + 0.2:.4f}"),
                "low": D(f"{min(o, c) - 0.2:.4f}"),
                "close": D(f"{c:.4f}"),
                "adj_open": None,
                "adj_high": None,
                "adj_low": None,
                "adj_close": None,
                "volume": 1000,
                "volume_type": "REAL",
                "source": "fake_stock",
            }
        )
    for i in range(0, len(rows), 500):
        await session.execute(OHLCV.__table__.insert(), rows[i : i + 500])
    await session.commit()

    svc = BacktestService(session, registry, test_config)
    bt, res = await svc.run(
        strategy="macd_trend",
        ticker="ACME",
        timeframe=Timeframe.H4,
        as_of=AS_OF,
        grid={"fast": [8], "slow": [21], "trend_filter": [False], "atr_mult": [2.0]},
    )
    assert bt.timeframe is Timeframe.H4
    assert res.output.metrics_full.trade_count > 0
    # ~2 bars per NYSE session -> roughly 500 bars a year
    assert 400 < res.output.metrics_full.periods_per_year < 600


async def test_backtest_job(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
) -> None:
    async with sessionmaker() as s:
        await seed(s)
        job = await jobs_svc.create_job(
            s,
            "backtest",
            {"strategy": "donchian_breakout", "symbol": "ACME", "timeframe": "1d", "grid": None},
            created_by="t",
        )
        await s.commit()
    ctx = JobContext(sessionmaker, get_settings(), test_config, registry, clock=lambda: AS_OF)
    done = await execute_job(ctx, job.id)
    assert done.status is JobStatus.SUCCEEDED
    assert done.result is not None
    assert done.result["status"] in ("VALIDATED", "REJECTED")
    assert done.result["backtest_id"]


async def test_scan_job_backtests_each_pair_and_reports_progress(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ProviderRegistry,
    test_config: YamlConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with sessionmaker() as s:
        await seed(s)
        job = await jobs_svc.create_job(
            s,
            "scan",
            {
                "timeframe": "1d",
                "strategies": ["bollinger_reversion", "macd_trend"],
                # GBP_CHF has no CHF->USD conversion path in the seed: a data error
                "symbols": ["ACME", "GBP_CHF"],
            },
            created_by="t",
        )
        await s.commit()
    ctx = JobContext(sessionmaker, get_settings(), test_config, registry, clock=lambda: AS_OF)
    progress: list[dict[str, Any]] = []
    real = job_runner._set_progress

    async def spy(c: JobContext, job_id: uuid.UUID, p: dict[str, Any]) -> None:
        progress.append(p)
        await real(c, job_id, p)

    monkeypatch.setattr(job_runner, "_set_progress", spy)
    done = await execute_job(ctx, job.id)
    assert done.status is JobStatus.SUCCEEDED
    r = done.result
    assert r is not None
    assert (r["done"], r["total"]) == (4, 4)
    assert r["ERROR"] == 2
    assert r["VALIDATED"] + r["REJECTED"] == 2
    acme = [row for row in r["rows"] if row["symbol"] == "ACME"]
    assert {row["strategy"] for row in acme} == {"bollinger_reversion", "macd_trend"}
    assert all(row["backtest_id"] for row in acme)
    gbp = [row for row in r["rows"] if row["symbol"] == "GBP_CHF"]
    assert len(gbp) == 1
    assert gbp[0]["strategy"] == "*"
    assert "conversion" in gbp[0]["error"]
    assert [p["done"] for p in progress] == [1, 2, 4]
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count()).select_from(Backtest)) == 2

    # every unit failing -> the job fails
    async def boom(self: BacktestService, **kw: Any) -> None:
        raise RuntimeError("engine exploded")

    monkeypatch.setattr(BacktestService, "run", boom)
    async with sessionmaker() as s:
        job2 = await jobs_svc.create_job(
            s,
            "scan",
            {"timeframe": "1d", "symbols": ["ACME"], "asset_class": "STOCK"},
            created_by="t",
        )
        await s.commit()
    failed = await execute_job(ctx, job2.id)
    assert failed.status is JobStatus.FAILED
    assert failed.result is not None
    assert failed.result["ERROR"] == failed.result["total"] == 19
    assert "engine exploded" in failed.result["rows"][0]["error"]


# ----------------------------------------------------------------- API


async def test_research_api(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    session: AsyncSession,
    dispatcher: RecordingDispatcher,
) -> None:
    await seed(session)
    h = auth_headers
    strategies = (await client.get("/api/v1/strategies", headers=h)).json()
    assert {s["name"] for s in strategies} == {
        "ma_crossover_atr",
        "rsi_mean_reversion",
        "donchian_breakout",
        "trend_pullback",
        "macd_trend",
        "bollinger_reversion",
        "liquidity_sweep",
        "session_sweep",
        "asia_sweep",
        "london_sweep",
        "asia_sweep_trend",
        "london_sweep_trend",
        "session_sweep_trend",
        "liquidity_sweep_trend",
        "one_candle_4h",
        "one_candle_ict",
        "one_candle_ict_smt",
        "candle_range_4h",
        "prev_day_break_retest",
    }
    one = await client.get("/api/v1/strategies/donchian_breakout", headers=h)
    assert one.json()["grid_combinations"] == 12
    assert (await client.get("/api/v1/strategies/nope", headers=h)).status_code == 404

    ok = await client.post(
        "/api/v1/backtests",
        headers=h,
        json={
            "strategy": "ma_crossover_atr",
            "symbol": "acme",
            "timeframe": "1d",
            "grid": GRID,
            "start": "2021-06-01T00:00:00Z",
        },
    )
    assert ok.status_code == 202
    assert len(dispatcher.dispatched) == 1
    for bad in (
        {"strategy": "nope", "symbol": "ACME", "timeframe": "1d"},
        {"strategy": "ma_crossover_atr", "symbol": "ACME", "timeframe": "1d", "grid": {"zzz": [1]}},
        {
            "strategy": "ma_crossover_atr",
            "symbol": "ACME",
            "timeframe": "1d",
            "grid": {"fast": [50], "slow": [20]},
        },
        {
            "strategy": "ma_crossover_atr",
            "symbol": "ACME",
            "timeframe": "1d",
            "start": "2021-06-01T00:00:00",
        },
    ):
        assert (await client.post("/api/v1/backtests", headers=h, json=bad)).status_code == 422

    cfg = fake_config(get_yaml_config())
    reg = ProviderRegistry(get_settings(), cfg, client.app.state.registry.http)  # type: ignore[attr-defined]
    bt, res = await BacktestService(session, reg, cfg).run(
        strategy="ma_crossover_atr", ticker="ACME", timeframe=Timeframe.D1, as_of=AS_OF, grid=GRID
    )
    listed = (
        await client.get(
            "/api/v1/backtests", headers=h, params={"symbol": "ACME", "status": bt.status}
        )
    ).json()
    assert listed["total"] == 1
    assert listed["items"][0]["strategy"] == "ma_crossover_atr"
    detail = (await client.get(f"/api/v1/backtests/{bt.id}", headers=h)).json()
    assert detail["result"]["status"] == bt.status
    assert len(detail["result"]["checks"]) == 8

    # leaderboard: latest backtest per (symbol, strategy), best first
    rerun, _ = await BacktestService(session, reg, cfg).run(
        strategy="ma_crossover_atr", ticker="ACME", timeframe=Timeframe.D1, as_of=AS_OF, grid=GRID
    )
    other, _ = await BacktestService(session, reg, cfg).run(
        strategy="bollinger_reversion", ticker="EUR_USD", timeframe=Timeframe.D1, as_of=AS_OF
    )
    board = (await client.get("/api/v1/backtests/leaderboard", headers=h)).json()
    assert {(e["symbol"], e["strategy"]) for e in board} == {
        ("ACME", "ma_crossover_atr"),
        ("EUR_USD", "bollinger_reversion"),
    }
    acme = next(e for e in board if e["symbol"] == "ACME")
    assert acme["backtest_id"] == str(rerun.id)
    assert acme["checks_total"] == 8
    assert acme["checks_passed"] + len(acme["failed_checks"]) == 8
    ranks = [(e["status"] != "VALIDATED", -e["checks_passed"]) for e in board]
    assert ranks == sorted(ranks)
    # the same strategy with news entries skipped is ranked next to the plain one
    assert not any(e["avoid_news"] for e in board)
    quiet, quiet_res = await BacktestService(session, reg, cfg).run(
        strategy="bollinger_reversion",
        ticker="EUR_USD",
        timeframe=Timeframe.D1,
        as_of=AS_OF,
        avoid_news=True,
    )
    assert "NEAR_NEWS" not in {r.regime for r in quiet_res.output.regimes["news"]}
    board = (await client.get("/api/v1/backtests/leaderboard", headers=h)).json()
    eur = {e["avoid_news"]: e["backtest_id"] for e in board if e["symbol"] == "EUR_USD"}
    assert eur == {False: str(other.id), True: str(quiet.id)}
    detail = (await client.get(f"/api/v1/backtests/{quiet.id}", headers=h)).json()
    assert detail["avoid_news"] is True
    assert detail["result"]["warnings"] == quiet_res.output.warnings
    # symbols dropped from the universe are not ranked
    acme_sym = await session.scalar(select(Symbol).where(Symbol.ticker == "ACME"))
    assert acme_sym is not None
    acme_sym.is_active = False
    await session.commit()
    active_only = (await client.get("/api/v1/backtests/leaderboard", headers=h)).json()
    assert {e["symbol"] for e in active_only} == {"EUR_USD"}
    acme_sym.is_active = True
    await session.commit()
    fx_only = (
        await client.get("/api/v1/backtests/leaderboard", headers=h, params={"asset_class": "FX"})
    ).json()
    assert {e["backtest_id"] for e in fx_only} == {str(other.id), str(quiet.id)}
    none = await client.get("/api/v1/backtests/leaderboard", headers=h, params={"timeframe": "4h"})
    assert none.json() == []
    status_filtered = (
        await client.get("/api/v1/backtests/leaderboard", headers=h, params={"status": "validated"})
    ).json()
    assert all(e["status"] == "VALIDATED" for e in status_filtered)

    scan = await client.post(
        "/api/v1/backtests/scan",
        headers=h,
        json={"timeframe": "1d", "asset_class": "FX", "symbols": ["eur_usd"]},
    )
    assert scan.status_code == 202
    bad_scan = await client.post("/api/v1/backtests/scan", headers=h, json={"strategies": ["nope"]})
    assert bad_scan.status_code == 422
    tr = (
        await client.get(f"/api/v1/backtests/{bt.id}/trades", headers=h, params={"limit": 2})
    ).json()
    assert tr["total"] == len(res.trades)
    assert isinstance(tr["items"][0]["net_pnl"], str)
    eq = (
        await client.get(f"/api/v1/backtests/{bt.id}/equity", headers=h, params={"limit": 2})
    ).json()
    assert eq["total"] == len(res.equity_curve)
    # whole-curve overview: evenly thinned, keeps first, last and deepest drawdown
    n = len(res.equity_curve)
    ov = (
        await client.get(f"/api/v1/backtests/{bt.id}/equity", headers=h, params={"max_points": 50})
    ).json()
    assert ov["total"] == n
    assert 50 <= len(ov["items"]) <= 52
    full = (
        await client.get(f"/api/v1/backtests/{bt.id}/equity", headers=h, params={"limit": n})
    ).json()["items"]
    assert ov["items"][0] == full[0]
    assert ov["items"][-1] == full[-1]
    deepest = max(full, key=lambda e: e["drawdown"])
    assert deepest in ov["items"]
    stamps = [e["ts"] for e in ov["items"]]
    assert stamps == sorted(stamps)
    small = (
        await client.get(
            f"/api/v1/backtests/{bt.id}/equity", headers=h, params={"max_points": 20000}
        )
    ).json()
    assert len(small["items"]) == n
    missing = uuid.uuid4()
    for path in (
        f"/api/v1/backtests/{missing}",
        f"/api/v1/backtests/{missing}/trades",
        f"/api/v1/backtests/{missing}/equity",
    ):
        assert (await client.get(path, headers=h)).status_code == 404

    pf = await client.post(
        "/api/v1/risk/portfolios",
        headers=h,
        json={"name": "p1", "account_currency": "USD", "equity": "100000"},
    )
    assert pf.status_code == 201
    pid = pf.json()["id"]
    assert (
        await client.post(
            "/api/v1/risk/portfolios",
            headers=h,
            json={"name": "p1", "account_currency": "USD", "equity": "1"},
        )
    ).status_code == 409
    pos = await client.post(
        f"/api/v1/risk/portfolios/{pid}/positions",
        headers=h,
        json={
            "symbol": "BETA",
            "direction": "LONG",
            "units": 100,
            "entry_price": "50",
            "stop_price": "45",
            "opened_at": "2024-05-01T00:00:00Z",
        },
    )
    assert pos.status_code == 201
    assert (
        await client.post(
            "/api/v1/risk/portfolios/999/positions",
            headers=h,
            json={
                "symbol": "BETA",
                "direction": "LONG",
                "units": 1,
                "entry_price": "50",
                "stop_price": "45",
                "opened_at": "2024-05-01T00:00:00Z",
            },
        )
    ).status_code == 404
    got = (await client.get(f"/api/v1/risk/portfolios/{pid}", headers=h)).json()
    assert got["open_positions"][0]["symbol"] == "BETA"
    assert len((await client.get("/api/v1/risk/portfolios", headers=h)).json()) == 1
    assert (await client.get("/api/v1/risk/portfolios/999", headers=h)).status_code == 404

    a = await client.post(
        "/api/v1/risk/assess",
        headers=h,
        json={
            "symbol": "ACME",
            "direction": "LONG",
            "portfolio_id": pid,
            "as_of": AS_OF.isoformat(),
        },
    )
    assert a.status_code == 200, a.text
    assert a.json()["output"]["limit_checks"]
    adhoc = await client.post(
        "/api/v1/risk/assess",
        headers=h,
        json={
            "symbol": "EUR_USD",
            "direction": "SHORT",
            "equity": "10000",
            "account_currency": "USD",
            "entry_price": "1.10",
            "stop_price": "1.11",
            "as_of": AS_OF.isoformat(),
        },
    )
    assert adhoc.json()["output"]["units"] == 10_000
    for bad_req, code in (
        ({"symbol": "ACME", "direction": "LONG"}, 422),
        ({"symbol": "ACME", "direction": "LONG", "portfolio_id": 999}, 404),
        (
            {
                "symbol": "GBP_CHF",
                "direction": "LONG",
                "equity": "1000",
                "account_currency": "USD",
                "as_of": AS_OF.isoformat(),
            },
            422,
        ),
        (
            {
                "symbol": "ACME",
                "direction": "LONG",
                "equity": "1000",
                "account_currency": "USD",
                "as_of": "2999-01-01T00:00:00Z",
            },
            422,
        ),
    ):
        assert (
            await client.post("/api/v1/risk/assess", headers=h, json=bad_req)
        ).status_code == code
    snaps = (
        await client.get("/api/v1/risk/snapshots", headers=h, params={"portfolio_id": pid})
    ).json()
    assert len(snaps) == 1
    assert snaps[0]["output"]["symbol"] == "ACME"
    closed = await client.post(
        f"/api/v1/risk/positions/{pos.json()['id']}/close",
        headers=h,
        json={"exit_price": "55", "closed_at": AS_OF.isoformat()},
    )
    assert closed.json()["realized_pnl"] == "500.00"
    assert (
        await client.post(
            "/api/v1/risk/positions/999/close",
            headers=h,
            json={"exit_price": "55", "closed_at": AS_OF.isoformat()},
        )
    ).status_code == 404
    chf = await client.post(
        f"/api/v1/risk/portfolios/{pid}/positions",
        headers=h,
        json={
            "symbol": "GBP_CHF",
            "direction": "LONG",
            "units": 1000,
            "entry_price": "1.1",
            "stop_price": "1.0",
            "opened_at": "2024-05-01T00:00:00Z",
        },
    )
    assert (
        await client.post(
            f"/api/v1/risk/positions/{chf.json()['id']}/close",
            headers=h,
            json={"exit_price": "1.2", "closed_at": AS_OF.isoformat()},
        )
    ).status_code == 422
