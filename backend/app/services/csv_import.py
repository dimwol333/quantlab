"""Import 1-minute FX/metals history from CSV files (HistData.com and MetaTrader exports).

Supported line formats (no header; detected from the first line):

* HistData "Generic ASCII": ``20240603 000000;1.084500;1.084600;1.084400;1.084550;0``
  (``YYYYMMDD HHMMSS;open;high;low;close;volume``)
* MetaTrader: ``2024.06.03,00:00,1.084500,1.084600,1.084400,1.084550,0``

HistData documents its clock as Eastern Standard Time without daylight saving
(UTC-5), but the files do move in summer: by one hour during US daylight saving
until 2018 and during European daylight saving from 2019 (A-145). That clock is the
default (``utc_offset_hours = None``). Other sources can pass their own fixed offset.

Minutes are aggregated into 1h, 4h and 1d bars on the same FX calendar the rest
of QuantLab uses (``expected_bar_starts`` with New York 17:00 alignment), so an
imported series lines up exactly with every other FX series. A bar is written
only if the files cover it from its start to its end (a bar the data joins
midway and the last, unfinished bar are dropped).
Minutes that fall outside the FX week (weekend quotes) are counted and ignored.
Imported bars carry ``source = "histdata"``; a series is never mixed with
another source unless ``replace`` deletes the existing bars first.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import AssetClass, FxDailyAlignment, Timeframe, VolumeType
from app.core.market_calendar import bar_end_time, expected_bar_starts
from app.models import OHLCV, Symbol

SOURCE = "histdata"
_PAIR = re.compile(r"(?:^|_)([A-Z]{6})(?:_|\.|$)")
_MT_LINE = re.compile(r"^\d{4}\.\d{2}\.\d{2},\d{2}:\d{2},")


class CsvImportError(ValueError):
    """The files cannot be imported as requested."""


@dataclass
class ImportReport:
    symbol: str
    minutes: int = 0
    first_minute: datetime | None = None
    last_minute: datetime | None = None
    files: list[str] = field(default_factory=list)
    bars: dict[str, int] = field(default_factory=dict)
    off_calendar_minutes: dict[str, int] = field(default_factory=dict)
    replaced: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "files": self.files,
            "minutes": self.minutes,
            "first_minute": self.first_minute.isoformat() if self.first_minute else None,
            "last_minute": self.last_minute.isoformat() if self.last_minute else None,
            "bars_written": self.bars,
            "off_calendar_minutes": self.off_calendar_minutes,
            "replaced_bars": self.replaced,
        }


# ----------------------------------------------------------------- files


def ticker_from_name(name: str) -> str | None:
    """``DAT_ASCII_XAUUSD_M1_2023.csv`` -> ``XAU_USD``."""
    m = _PAIR.search(Path(name).name.upper())
    return f"{m.group(1)[:3]}_{m.group(1)[3:]}" if m else None


def iter_csv_sources(paths: Iterable[Path]) -> Iterable[tuple[str, bytes]]:
    """(name, raw bytes) for every CSV in the given files, zips and directories."""
    for path in paths:
        if not path.exists():
            raise CsvImportError(f"{path}: no such file or directory")
        if path.is_dir():
            yield from iter_csv_sources(sorted(p for p in path.rglob("*") if p.is_file()))
        elif path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as zf:
                for member in sorted(zf.namelist()):
                    if member.lower().endswith(".csv"):
                        yield member, zf.read(member)
        elif path.suffix.lower() == ".csv" and path.is_file():
            yield path.name, path.read_bytes()


# ----------------------------------------------------------------- parsing


def histdata_to_utc(local: pd.Series) -> pd.DatetimeIndex:
    """HistData file times to UTC (see the module docstring for its clock)."""
    winter = pd.DatetimeIndex(local) + pd.Timedelta(hours=5)
    utc = winter.tz_localize("UTC")
    # both clocks change at the weekend, when the market is closed, so it does not
    # matter that the hour used for the lookup is itself up to an hour off
    us = (utc.tz_convert("America/New_York").tz_localize(None) - winter) == pd.Timedelta(hours=-4)
    eu = (utc.tz_convert("Europe/London").tz_localize(None) - winter) == pd.Timedelta(hours=1)
    summer = np.where(winter.year < 2019, us, eu)
    return utc - pd.to_timedelta(summer.astype(np.int64), unit="h")


def parse_minutes(raw: bytes, utc_offset_hours: float | None = None) -> pd.DataFrame:
    """Parse one file into a UTC-indexed frame of open/high/low/close (float)."""
    text = raw.decode("utf-8-sig", errors="replace")
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    if not first:
        return pd.DataFrame(columns=["open", "high", "low", "close"])
    cols = ["open", "high", "low", "close", "volume"]
    if ";" in first:
        df = pd.read_csv(io.StringIO(text), sep=";", header=None, names=["dt", *cols])
        local = pd.to_datetime(df["dt"].astype(str), format="%Y%m%d %H%M%S")
    elif _MT_LINE.match(first):
        df = pd.read_csv(io.StringIO(text), sep=",", header=None, names=["d", "t", *cols])
        local = pd.to_datetime(df["d"] + " " + df["t"], format="%Y.%m.%d %H:%M")
    else:
        raise CsvImportError(f"unrecognised line format: {first[:60]!r}")
    utc = (
        histdata_to_utc(local)
        if utc_offset_hours is None
        else pd.DatetimeIndex(local - pd.Timedelta(hours=utc_offset_hours)).tz_localize("UTC")
    )
    out = df[["open", "high", "low", "close"]].astype(np.float64)
    out.index = utc.rename("ts")
    bad = (out["high"] < out[["open", "close", "low"]].max(axis=1)) | (
        out["low"] > out[["open", "close", "high"]].min(axis=1)
    )
    return out[~bad & out.notna().all(axis=1)]


# ----------------------------------------------------------------- aggregation


def aggregate(minutes: pd.DataFrame, timeframe: Timeframe) -> tuple[pd.DataFrame, int]:
    """Aggregate UTC minutes into FX bars on QuantLab's calendar.

    Returns (bars indexed by bar open time, number of minutes outside any bar).
    """
    if minutes.empty:
        return minutes.copy(), 0
    minutes = minutes[~minutes.index.duplicated(keep="last")].sort_index()
    first = minutes.index[0].to_pydatetime()
    last = minutes.index[-1].to_pydatetime()
    starts = expected_bar_starts(
        AssetClass.FX, timeframe, first - timedelta(days=4), last, FxDailyAlignment.NY17
    )
    if not starts:
        return minutes.iloc[0:0], len(minutes)
    ends = [bar_end_time(AssetClass.FX, timeframe, s, FxDailyAlignment.NY17) for s in starts]
    # compare everything in nanoseconds (pandas may store other resolutions)
    start_ns = pd.DatetimeIndex(starts).as_unit("ns").asi8
    end_ns = pd.DatetimeIndex(ends).as_unit("ns").asi8
    ts_ns = pd.DatetimeIndex(minutes.index).as_unit("ns").asi8
    idx = np.searchsorted(start_ns, ts_ns, side="right") - 1
    inside = (idx >= 0) & (ts_ns < end_ns[np.clip(idx, 0, None)])
    off_calendar = int((~inside).sum())
    m = minutes[inside]
    bucket = idx[inside]
    grouped = m.groupby(bucket)
    bars = pd.DataFrame(
        {
            "open": grouped["open"].first(),
            "high": grouped["high"].max(),
            "low": grouped["low"].min(),
            "close": grouped["close"].last(),
        }
    )
    # keep only bars the data covers from start to end: drop a first bar the data
    # joins midway (its open would be wrong) and the unfinished last bar
    last_ns = int(ts_ns[-1]) + 60 * 10**9
    b = bars.index.to_numpy()
    complete = (end_ns[b] <= last_ns) & (start_ns[b] >= int(ts_ns[0]))
    bars = bars[complete]
    bars.index = pd.DatetimeIndex(
        [pd.Timestamp(start_ns[i], tz="UTC") for i in bars.index], name="ts"
    )
    return bars, off_calendar


# ----------------------------------------------------------------- storage


def _dec(x: float) -> Decimal:
    return Decimal(f"{x:.6f}")


def _stretches(ts: pd.DatetimeIndex) -> list[tuple[datetime, datetime]]:
    """First and last bar of every stretch without a gap of more than a week."""
    if ts.empty:
        return []
    cuts = np.flatnonzero(np.diff(ts.as_unit("ns").asi8) > pd.Timedelta(days=7).value)
    starts, ends = np.r_[0, cuts + 1], np.r_[cuts, len(ts) - 1]
    return [
        (ts[a].to_pydatetime(), ts[b].to_pydatetime()) for a, b in zip(starts, ends, strict=True)
    ]


async def store_bars(
    session: AsyncSession,
    symbol: Symbol,
    timeframe: Timeframe,
    bars: pd.DataFrame,
    *,
    replace: bool,
) -> tuple[int, int]:
    """Upsert bars; returns (written, replaced). Refuses to mix sources unless ``replace``."""
    other = await session.scalar(
        select(OHLCV.source)
        .where(
            OHLCV.symbol_id == symbol.id,
            OHLCV.timeframe == timeframe,
            OHLCV.source != SOURCE,
        )
        .limit(1)
    )
    replaced = 0
    if other is not None:
        if not replace:
            raise CsvImportError(
                f"{symbol.ticker} {timeframe}: existing bars come from {other!r}; "
                "use --replace to delete them and import instead (sources are never mixed)"
            )
        res = await session.execute(
            delete(OHLCV).where(OHLCV.symbol_id == symbol.id, OHLCV.timeframe == timeframe)
        )
        replaced = int(res.rowcount or 0)  # type: ignore[attr-defined]
    else:
        # an earlier import of these files may have left bars at times that have none
        # now (its clock was wrong in summer): clear each stretch the files cover
        for start, end in _stretches(pd.DatetimeIndex(bars.index)):
            await session.execute(
                delete(OHLCV).where(
                    OHLCV.symbol_id == symbol.id,
                    OHLCV.timeframe == timeframe,
                    OHLCV.ts >= start,
                    OHLCV.ts <= end,
                )
            )
    prices = bars[["open", "high", "low", "close"]].to_numpy(dtype=np.float64)
    rows = [
        {
            "symbol_id": symbol.id,
            "timeframe": timeframe,
            "ts": ts.to_pydatetime(),
            "open": _dec(float(o)),
            "high": _dec(float(h)),
            "low": _dec(float(lo)),
            "close": _dec(float(c)),
            "adj_open": None,
            "adj_high": None,
            "adj_low": None,
            "adj_close": None,
            "volume": None,
            "volume_type": VolumeType.TICK,
            "source": SOURCE,
        }
        for ts, (o, h, lo, c) in zip(bars.index, prices, strict=True)
    ]
    for i in range(0, len(rows), 2000):
        stmt = insert(OHLCV).values(rows[i : i + 2000])
        stmt = stmt.on_conflict_do_update(
            index_elements=["symbol_id", "timeframe", "ts"],
            set_={k: stmt.excluded[k] for k in ("open", "high", "low", "close", "source")},
        )
        await session.execute(stmt)
    return len(rows), replaced


async def import_paths(
    session: AsyncSession,
    paths: list[Path],
    *,
    timeframes: list[Timeframe],
    symbol: str | None = None,
    utc_offset_hours: float | None = None,
    replace: bool = False,
) -> list[ImportReport]:
    """Import every CSV under ``paths``. Files are grouped by symbol (from the file
    name unless ``symbol`` is given) and each symbol is aggregated in one pass, so
    bars spanning two files (e.g. a year boundary) are built correctly."""
    frames: dict[str, list[pd.DataFrame]] = {}
    names: dict[str, list[str]] = {}
    for name, raw in iter_csv_sources(paths):
        ticker = (symbol or ticker_from_name(name) or "").upper()
        if not ticker:
            raise CsvImportError(
                f"{name}: cannot tell the symbol from the file name; pass --symbol"
            )
        frames.setdefault(ticker, []).append(parse_minutes(raw, utc_offset_hours))
        names.setdefault(ticker, []).append(name)
    if not frames:
        raise CsvImportError("no CSV files found")
    reports: list[ImportReport] = []
    for ticker in sorted(frames):
        sym = await session.scalar(select(Symbol).where(Symbol.ticker == ticker))
        if sym is None:
            raise CsvImportError(f"{ticker} is not in the symbol universe (config/symbols.yaml)")
        if sym.asset_class is not AssetClass.FX:
            raise CsvImportError(f"{ticker}: only FX/metals symbols can be imported")
        minutes = pd.concat(frames[ticker]).sort_index()
        minutes = minutes[~minutes.index.duplicated(keep="last")]
        report = ImportReport(symbol=ticker, minutes=len(minutes), files=names[ticker])
        if len(minutes):
            report.first_minute = minutes.index[0].to_pydatetime()
            report.last_minute = minutes.index[-1].to_pydatetime()
        for tf in timeframes:
            bars, off = aggregate(minutes, tf)
            written, replaced = await store_bars(session, sym, tf, bars, replace=replace)
            report.bars[tf.value] = written
            report.off_calendar_minutes[tf.value] = off
            if replaced:
                report.replaced[tf.value] = replaced
        await session.commit()
        reports.append(report)
    return reports
