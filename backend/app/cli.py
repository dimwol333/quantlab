"""Command line entry points.

python -m app.cli bootstrap                   # seed admin user + symbol universe
python -m app.cli ingest AAPL 1d [--start ISO] [--end ISO]
python -m app.cli ingest-all [1d] [--asset-class STOCK|FX]   # every universe symbol
python -m app.cli calendars
python -m app.cli gap-scan
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from app.core.config import get_settings, get_yaml_config
from app.core.db import make_engine, make_sessionmaker
from app.core.logging import configure_logging
from app.providers.http import HttpClient
from app.services import jobs as jobs_svc
from app.services.job_runner import JobContext, build_registry, execute_job
from app.services.symbols import sync_universe
from app.services.users import ensure_admin


async def bootstrap() -> dict[str, Any]:
    settings = get_settings()
    engine = make_engine(settings.database_url, pooled=False)
    try:
        async with make_sessionmaker(engine)() as session:
            user = await ensure_admin(session, settings)
            n = await sync_universe(session, get_yaml_config().universe.symbols)
            await session.commit()
            return {"admin": user.username, "symbols": n}
    finally:
        await engine.dispose()


async def run_inline(job_type: str, params: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    config = get_yaml_config()
    engine = make_engine(settings.database_url, pooled=False)
    sessionmaker = make_sessionmaker(engine)
    http = HttpClient(config.providers.http)
    try:
        async with sessionmaker() as session:
            job = await jobs_svc.create_job(session, job_type, params, created_by="cli")
            await session.commit()
        ctx = JobContext(sessionmaker, settings, config, build_registry(settings, config, http))
        done = await execute_job(ctx, job.id)
        return {
            "job_id": str(done.id),
            "status": done.status.value,
            "error": done.error,
            "result": done.result,
        }
    finally:
        await http.aclose()
        await engine.dispose()


async def ingest_all(
    timeframe: str, asset_class: str | None, start: str | None, end: str | None
) -> dict[str, Any]:
    """Sync the universe, then ingest every symbol in it (one at a time).

    A failing symbol (no provider key, unknown ticker, network error) is
    reported and skipped; the rest still run.
    """
    await bootstrap()
    tickers = [
        s.ticker
        for s in get_yaml_config().universe.symbols
        if asset_class is None or s.asset_class.value == asset_class
    ]
    succeeded: list[str] = []
    failed: dict[str, str] = {}
    for i, ticker in enumerate(tickers, 1):
        params = {"symbol": ticker, "timeframe": timeframe, "start": start, "end": end}
        out = await run_inline("ohlcv_ingest", params)
        ok = out["status"] == "SUCCEEDED"
        if ok:
            succeeded.append(ticker)
        else:
            failed[ticker] = str(out["error"])
        print(f"[{i}/{len(tickers)}] {ticker}: {out['status']}", file=sys.stderr, flush=True)
    return {"timeframe": timeframe, "succeeded": succeeded, "failed": failed}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("bootstrap")
    ing = sub.add_parser("ingest")
    ing.add_argument("symbol")
    ing.add_argument("timeframe", choices=["1h", "4h", "1d"])
    ing.add_argument("--start")
    ing.add_argument("--end")
    alling = sub.add_parser("ingest-all")
    alling.add_argument("timeframe", nargs="?", default="1d", choices=["1h", "4h", "1d"])
    alling.add_argument("--asset-class", choices=["STOCK", "FX"])
    alling.add_argument("--start")
    alling.add_argument("--end")
    sub.add_parser("calendars")
    sub.add_parser("gap-scan")
    args = parser.parse_args(argv)

    configure_logging(get_settings().log_level)
    if args.cmd == "bootstrap":
        out = asyncio.run(bootstrap())
    elif args.cmd == "ingest":
        params = {
            "symbol": args.symbol.upper(),
            "timeframe": args.timeframe,
            "start": args.start,
            "end": args.end,
        }
        out = asyncio.run(run_inline("ohlcv_ingest", params))
    elif args.cmd == "ingest-all":
        out = asyncio.run(ingest_all(args.timeframe, args.asset_class, args.start, args.end))
        print(json.dumps(out, indent=2))
        return 0 if not out["failed"] else 1
    elif args.cmd == "calendars":
        out = asyncio.run(run_inline("calendars_refresh", {}))
    else:
        out = asyncio.run(run_inline("gap_scan", {}))
    print(json.dumps(out, indent=2, default=str))
    return 0 if out.get("status", "SUCCEEDED") == "SUCCEEDED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
