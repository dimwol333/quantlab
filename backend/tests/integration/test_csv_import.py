"""HistData import into the database (service and CLI)."""

from __future__ import annotations

import asyncio
import json
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import cli
from app.core.config import UniverseEntry
from app.core.enums import AssetClass, Timeframe, VolumeType
from app.models import OHLCV, Symbol
from app.services.csv_import import CsvImportError, import_paths
from app.services.symbols import sync_universe
from tests.conftest import truncate_all
from tests.unit.test_csv_import import histdata_lines

MONDAY = datetime(2024, 6, 3, 5, tzinfo=UTC)
WEEK_OPEN = datetime(2024, 6, 2, 21, tzinfo=UTC)  # Sunday 17:00 New York


def write_zip(folder: Path, pair: str, minutes: int, start: datetime = MONDAY) -> Path:
    path = folder / f"DAT_ASCII_{pair}_M1_2024.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"DAT_ASCII_{pair}_M1_2024.csv", histdata_lines(start, minutes, 2400.0))
        zf.writestr(f"DAT_ASCII_{pair}_M1_2024.txt", "status report")
    return path


async def seed(session: AsyncSession) -> Symbol:
    await sync_universe(
        session,
        [
            UniverseEntry(ticker="XAU_USD", asset_class=AssetClass.FX),
            UniverseEntry(ticker="AAPL", asset_class=AssetClass.STOCK),
        ],
    )
    await session.commit()
    sym = await session.scalar(select(Symbol).where(Symbol.ticker == "XAU_USD"))
    assert sym is not None
    return sym


async def count(session: AsyncSession, sym: Symbol, tf: Timeframe) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(OHLCV)
            .where(OHLCV.symbol_id == sym.id, OHLCV.timeframe == tf)
        )
        or 0
    )


async def test_import_builds_bars_and_never_mixes_sources(
    session: AsyncSession, tmp_path: Path
) -> None:
    sym = await seed(session)
    write_zip(tmp_path, "XAUUSD", 5 * 60)  # 05:00-10:00 UTC Monday
    reports = await import_paths(session, [tmp_path], timeframes=[Timeframe.H1, Timeframe.H4])
    (rep,) = reports
    assert rep.symbol == "XAU_USD"
    assert rep.minutes == 300
    assert rep.bars == {"1h": 5, "4h": 1}  # 4h: 05:00-09:00 UTC (New York 01:00-05:00)
    first = await session.scalar(
        select(OHLCV)
        .where(OHLCV.symbol_id == sym.id, OHLCV.timeframe == Timeframe.H1)
        .order_by(OHLCV.ts)
        .limit(1)
    )
    assert first is not None
    assert first.ts == MONDAY
    assert first.source == "histdata"
    assert first.open == Decimal("2400.000000")
    assert first.volume is None

    # re-importing the same file is idempotent
    await import_paths(session, [tmp_path], timeframes=[Timeframe.H1])
    assert await count(session, sym, Timeframe.H1) == 5

    # a series built from another source is not mixed unless replace is asked for
    session.add(
        OHLCV(
            symbol_id=sym.id,
            timeframe=Timeframe.D1,
            ts=datetime(2024, 5, 31, tzinfo=UTC),
            open=Decimal(1),
            high=Decimal(1),
            low=Decimal(1),
            close=Decimal(1),
            volume=None,
            volume_type="TICK",
            source="yfinance_fx",
        )
    )
    await session.commit()
    write_zip(tmp_path, "XAUUSD", 24 * 60, WEEK_OPEN)
    with pytest.raises(CsvImportError, match="yfinance_fx"):
        await import_paths(session, [tmp_path], timeframes=[Timeframe.D1])
    (rep2,) = await import_paths(session, [tmp_path], timeframes=[Timeframe.D1], replace=True)
    assert rep2.replaced == {"1d": 1}
    assert rep2.bars["1d"] == 1
    sources = set(
        await session.scalars(
            select(OHLCV.source).where(OHLCV.symbol_id == sym.id, OHLCV.timeframe == Timeframe.D1)
        )
    )
    assert sources == {"histdata"}


async def test_import_rejects_unknown_and_stock_symbols(
    session: AsyncSession, tmp_path: Path
) -> None:
    await seed(session)
    write_zip(tmp_path, "ZARJPY", 60)
    with pytest.raises(CsvImportError, match="not in the symbol universe"):
        await import_paths(session, [tmp_path], timeframes=[Timeframe.H1])
    with pytest.raises(CsvImportError, match="only FX"):
        await import_paths(session, [tmp_path], timeframes=[Timeframe.H1], symbol="AAPL")
    (tmp_path / "notes.csv").write_text("20240603 000000;1;1;1;1;0\n")
    with pytest.raises(CsvImportError, match="pass --symbol"):
        await import_paths(session, [tmp_path / "notes.csv"], timeframes=[Timeframe.H1])
    (tmp_path / "empty").mkdir()
    with pytest.raises(CsvImportError, match="no CSV files"):
        await import_paths(session, [tmp_path / "empty"], timeframes=[Timeframe.H1])


def test_import_csv_cli(
    migrated_db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    asyncio.run(truncate_all(migrated_db))
    assert cli.main(["bootstrap"]) == 0
    capsys.readouterr()
    write_zip(tmp_path, "XAUUSD", 3 * 60)
    assert cli.main(["import-csv", str(tmp_path), "--timeframes", "1h"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["imported"][0]["symbol"] == "XAU_USD"
    assert out["imported"][0]["bars_written"] == {"1h": 3}
    assert cli.main(["import-csv", str(tmp_path / "missing.zip")]) == 1
    assert "no such file" in json.loads(capsys.readouterr().out)["error"]
    with pytest.raises(SystemExit):
        cli.main(["import-csv", str(tmp_path), "--timeframes", "2h"])


async def test_reimport_clears_bars_left_at_wrong_times(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Bars from an import with the wrong clock must not survive a corrected one (A-145)."""
    sym = await seed(session)
    gap = MONDAY.replace(hour=7)  # no minutes in the files between 07:00 and 08:00
    lines = histdata_lines(MONDAY, 120) + histdata_lines(MONDAY.replace(hour=8), 60)
    (tmp_path / "DAT_ASCII_XAUUSD_M1_2024.csv").write_text(lines)

    def stale(ts: datetime) -> OHLCV:
        one = Decimal(1)
        return OHLCV(
            symbol_id=sym.id,
            timeframe=Timeframe.H1,
            ts=ts,
            open=one,
            high=one,
            low=one,
            close=one,
            volume_type=VolumeType.TICK,
            source="histdata",
        )

    earlier = MONDAY.replace(month=5, day=6)  # outside the files: kept
    session.add_all([stale(gap), stale(earlier)])
    await session.commit()
    await import_paths(session, [tmp_path], timeframes=[Timeframe.H1])
    ts = list(await session.scalars(select(OHLCV.ts).order_by(OHLCV.ts)))
    assert ts == [earlier, MONDAY, MONDAY.replace(hour=6), MONDAY.replace(hour=8)]
