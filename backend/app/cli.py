"""Command line entry points.

python -m app.cli bootstrap                   # seed admin user + symbol universe
python -m app.cli ingest XAU_USD 1d [--start ISO] [--end ISO]
python -m app.cli ingest-all [1d] [--asset-class STOCK|FX]   # every universe symbol
python -m app.cli import-csv /data/histdata [--timeframes 1h,4h] [--replace]  # 1-minute CSVs
python -m app.cli calendars
python -m app.cli gap-scan
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from app.core.config import get_settings, get_yaml_config
from app.core.db import make_engine, make_sessionmaker
from app.core.enums import Timeframe
from app.core.logging import configure_logging
from app.providers.http import HttpClient
from app.services import jobs as jobs_svc
from app.services.csv_import import CsvImportError, import_paths
from app.services.job_runner import JobContext, build_registry, execute_job
from app.services.symbols import sync_universe
from app.services.users import ensure_admin


async def bootstrap() -> dict[str, Any]:
    settings = get_settings()
    engine = make_engine(settings.database_url, pooled=False)
    try:
        async with make_sessionmaker(engine)() as session:
            user = await ensure_admin(session, settings)
            n = await sync_universe(
                session, get_yaml_config().universe.symbols, deactivate_missing=True
            )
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


async def import_csv(
    paths: list[str],
    timeframes: list[Timeframe],
    symbol: str | None,
    utc_offset: float | None,
    replace: bool,
) -> dict[str, Any]:
    settings = get_settings()
    engine = make_engine(settings.database_url, pooled=False)
    try:
        async with make_sessionmaker(engine)() as session:
            reports = await import_paths(
                session,
                [Path(p) for p in paths],
                timeframes=timeframes,
                symbol=symbol,
                utc_offset_hours=utc_offset,
                replace=replace,
            )
    finally:
        await engine.dispose()
    return {"imported": [r.as_dict() for r in reports]}


def _timeframes(value: str) -> list[Timeframe]:
    try:
        return [Timeframe(v.strip()) for v in value.split(",") if v.strip()]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"timeframes must be from 5m,15m,1h,4h,1d: {value!r}"
        ) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("bootstrap")
    ing = sub.add_parser("ingest")
    ing.add_argument("symbol")
    ing.add_argument("timeframe", choices=["5m", "15m", "1h", "4h", "1d"])
    ing.add_argument("--start")
    ing.add_argument("--end")
    alling = sub.add_parser("ingest-all")
    alling.add_argument(
        "timeframe", nargs="?", default="1d", choices=["5m", "15m", "1h", "4h", "1d"]
    )
    alling.add_argument("--asset-class", choices=["STOCK", "FX"])
    alling.add_argument("--start")
    alling.add_argument("--end")
    imp = sub.add_parser("import-csv", help="import 1-minute FX CSVs (HistData, MetaTrader)")
    imp.add_argument("paths", nargs="+", help="files, .zip archives or directories")
    imp.add_argument("--timeframes", type=_timeframes, default=[Timeframe.H1, Timeframe.H4])
    imp.add_argument("--symbol", help="override the symbol read from the file names")
    imp.add_argument(
        "--utc-offset", type=float, default=None, help="fixed file time zone (default: HistData)"
    )
    imp.add_argument("--replace", action="store_true", help="delete bars from another source first")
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
    elif args.cmd == "import-csv":
        try:
            out = asyncio.run(
                import_csv(args.paths, args.timeframes, args.symbol, args.utc_offset, args.replace)
            )
        except CsvImportError as exc:
            print(json.dumps({"error": str(exc)}, indent=2))
            return 1
        print(json.dumps(out, indent=2))
        return 0
    elif args.cmd == "calendars":
        out = asyncio.run(run_inline("calendars_refresh", {}))
    else:
        out = asyncio.run(run_inline("gap_scan", {}))
    print(json.dumps(out, indent=2, default=str))
    return 0 if out.get("status", "SUCCEEDED") == "SUCCEEDED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
