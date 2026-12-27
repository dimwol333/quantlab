from __future__ import annotations

import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from app.core.enums import Timeframe
from app.services.csv_import import (
    CsvImportError,
    aggregate,
    iter_csv_sources,
    parse_minutes,
    ticker_from_name,
)


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def histdata_lines(start_utc: datetime, n: int, price: float = 100.0) -> str:
    """Generic ASCII minutes on HistData's clock: price rises 0.01 per minute."""
    out = []
    summer = (  # A-145: US daylight saving to 2018, European from 2019
        start_utc.astimezone(ZoneInfo("America/New_York")).utcoffset() == timedelta(hours=-4)
        if start_utc.year < 2019
        else start_utc.astimezone(ZoneInfo("Europe/London")).utcoffset() == timedelta(hours=1)
    )
    for i in range(n):
        local = start_utc - timedelta(hours=4 if summer else 5) + timedelta(minutes=i)
        o = price + i * 0.01
        out.append(f"{local:%Y%m%d %H%M%S};{o:.6f};{o + 0.05:.6f};{o - 0.05:.6f};{o + 0.01:.6f};0")
    return "\n".join(out) + "\n"


def frame(start_utc: datetime, n: int) -> pd.DataFrame:
    return parse_minutes(histdata_lines(start_utc, n).encode())


def test_parse_histdata_and_metatrader_formats_to_utc() -> None:
    generic = parse_minutes(
        b"20240603 000000;1.1;1.2;1.0;1.15;0\n20240603 000100;1.15;1.2;1.1;1.12;0\n"
    )
    assert generic.index[0] == pd.Timestamp("2024-06-03 04:00", tz="UTC")  # summer: UTC-4
    assert generic.iloc[1].tolist() == [1.15, 1.2, 1.1, 1.12]
    mt = parse_minutes(b"2024.06.03,00:00,1.1,1.2,1.0,1.15,0\n")
    assert mt.index[0] == generic.index[0]
    utc0 = parse_minutes(b"20240603 000000;1.1;1.2;1.0;1.15;0\n", utc_offset_hours=0)
    assert utc0.index[0] == pd.Timestamp("2024-06-03 00:00", tz="UTC")
    # a bar whose high is below its close is dropped
    bad = parse_minutes(
        b"20240603 000000;1.1;1.12;1.0;1.15;0\n20240603 000100;1.1;1.2;1.0;1.15;0\n"
    )
    assert len(bad) == 1
    assert parse_minutes(b"\n\n").empty
    with pytest.raises(CsvImportError, match="unrecognised"):
        parse_minutes(b"Date,Open,High,Low,Close\n")


@pytest.mark.parametrize(
    ("line", "utc_time"),
    [
        # US jobs reports (08:30 New York) carry the stamp 08:30 all year, except in the
        # weeks from 2019 on when US clocks have changed and European ones have not
        ("20180105 083000", "2018-01-05 13:30"),
        ("20180706 083000", "2018-07-06 12:30"),
        ("20180316 083000", "2018-03-16 12:30"),  # US summer, European winter: 2018 rule
        ("20240105 083000", "2024-01-05 13:30"),
        ("20240705 083000", "2024-07-05 12:30"),
        ("20240315 073000", "2024-03-15 12:30"),  # same weeks from 2019: European rule
    ],
)
def test_histdata_summer_clock(line: str, utc_time: str) -> None:
    out = parse_minutes(f"{line};1.1;1.2;1.0;1.15;0\n".encode())
    assert out.index[0] == pd.Timestamp(utc_time, tz="UTC")


def test_ticker_from_file_name() -> None:
    assert ticker_from_name("DAT_ASCII_XAUUSD_M1_2023.csv") == "XAU_USD"
    assert ticker_from_name("HISTDATA_COM_MT_EURUSD_M1_2024.zip") == "EUR_USD"
    assert ticker_from_name("xauusd.csv") == "XAU_USD"
    assert ticker_from_name("notes.csv") is None


def test_hourly_bars_and_unfinished_last_bar() -> None:
    # Monday 2024-06-03 05:00 UTC, 150 minutes: hours 05 and 06 complete, 07 is unfinished
    bars, off = aggregate(frame(utc(2024, 6, 3, 5), 150), Timeframe.H1)
    assert off == 0
    assert list(bars.index) == [
        pd.Timestamp("2024-06-03 05:00", tz="UTC"),
        pd.Timestamp("2024-06-03 06:00", tz="UTC"),
    ]
    first = bars.iloc[0]
    assert first["open"] == pytest.approx(100.0)
    assert first["close"] == pytest.approx(100.0 + 59 * 0.01 + 0.01)
    assert first["high"] == pytest.approx(100.0 + 59 * 0.01 + 0.05)
    assert first["low"] == pytest.approx(100.0 - 0.05)


def test_minute_bars() -> None:
    bars, off = aggregate(frame(utc(2024, 6, 3, 5), 32), Timeframe.M15)
    assert off == 0
    assert list(bars.index) == [  # 05:30 is unfinished
        pd.Timestamp("2024-06-03 05:00", tz="UTC"),
        pd.Timestamp("2024-06-03 05:15", tz="UTC"),
    ]
    assert bars.iloc[1]["open"] == pytest.approx(100.0 + 15 * 0.01)
    five, _ = aggregate(frame(utc(2024, 6, 3, 5), 60), Timeframe.M5)
    assert len(five) == 12
    assert five.iloc[0]["close"] == pytest.approx(100.0 + 4 * 0.01 + 0.01)


def test_four_hour_bars_follow_new_york_17h_in_summer_and_winter() -> None:
    # June (EDT, UTC-4): 4h bars open at 21, 1, 5, 9, 13, 17 UTC. Data from 04:30:
    # the 01:00 bar is joined midway (dropped), 05:00 is complete, 09:00 unfinished.
    summer, _ = aggregate(frame(utc(2024, 6, 3, 4, 30), 6 * 60), Timeframe.H4)
    assert list(summer.index) == [pd.Timestamp("2024-06-03 05:00", tz="UTC")]
    assert summer.iloc[0]["open"] == pytest.approx(100.0 + 30 * 0.01)
    # January (EST, UTC-5): they open at 22, 2, 6, 10, 14, 18 UTC
    winter, _ = aggregate(frame(utc(2024, 1, 8, 5, 30), 7 * 60), Timeframe.H4)
    assert list(winter.index) == [pd.Timestamp("2024-01-08 06:00", tz="UTC")]


def test_daily_bar_runs_from_new_york_17h_and_weekend_minutes_are_ignored() -> None:
    # Sunday 17:00 New York (21:00 UTC, EDT) to Monday 17:00, plus one more minute
    week_open = utc(2024, 6, 2, 21)
    bars, off = aggregate(frame(week_open, 24 * 60 + 1), Timeframe.D1)
    assert list(bars.index) == [pd.Timestamp(week_open)]
    assert off == 0
    saturday = frame(utc(2024, 6, 1, 12), 10)
    bars2, off2 = aggregate(pd.concat([saturday, frame(utc(2024, 6, 3, 5), 61)]), Timeframe.H1)
    assert off2 == 10
    assert len(bars2) == 1
    empty, none_off = aggregate(frame(utc(2024, 6, 3, 5), 0), Timeframe.H1)
    assert empty.empty
    assert none_off == 0


def test_sources_from_files_zips_and_directories(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "DAT_ASCII_EURUSD_M1_2024.csv").write_text("x")
    (tmp_path / "a" / "status_report.txt").write_text("gaps")
    with zipfile.ZipFile(tmp_path / "DAT_ASCII_XAUUSD_M1_2023.zip", "w") as zf:
        zf.writestr("DAT_ASCII_XAUUSD_M1_2023.csv", "y")
        zf.writestr("DAT_ASCII_XAUUSD_M1_2023.txt", "report")
    names = sorted(n for n, _ in iter_csv_sources([tmp_path]))
    # status reports (.txt) are skipped, inside and outside zips
    assert names == ["DAT_ASCII_EURUSD_M1_2024.csv", "DAT_ASCII_XAUUSD_M1_2023.csv"]
    with pytest.raises(CsvImportError, match="no such file"):
        list(iter_csv_sources([tmp_path / "missing"]))
