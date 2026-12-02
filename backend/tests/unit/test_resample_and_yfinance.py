from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pandas as pd
import pytest

from app.agents.market_data.models import RawBar
from app.agents.market_data.resample import stock_1h_to_4h
from app.core.config import get_settings, get_yaml_config
from app.core.enums import AssetClass, CorporateActionType, Timeframe
from app.providers.adapters.yfinance_stocks import YFinanceStocksProvider, build_stock_bars
from app.providers.base import ProviderRequestError
from app.providers.http import HttpClient
from tests.fakes import make_bars


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


# ----------------------------------------------------------------- resample


def test_1h_to_4h_regular_session() -> None:
    h1 = make_bars(
        AssetClass.STOCK, Timeframe.H1, utc(2024, 1, 3), utc(2024, 1, 3, 23), adjusted=True
    )
    h4 = stock_1h_to_4h(h1)
    assert [b.ts for b in h4] == [utc(2024, 1, 3, 14, 30), utc(2024, 1, 3, 18, 30)]
    first = h4[0]
    assert first.open == h1[0].open
    assert first.close == h1[3].close
    assert first.high == max(b.high for b in h1[:4])
    assert first.low == min(b.low for b in h1[:4])
    assert first.volume == sum(b.volume or 0 for b in h1[:4])
    assert first.adj_close == h1[3].adj_close
    assert h4[1].close == h1[6].close  # 18:30, 19:30, 20:30


def test_1h_to_4h_drops_incomplete_group_and_offsession() -> None:
    h1 = make_bars(AssetClass.STOCK, Timeframe.H1, utc(2024, 1, 3), utc(2024, 1, 3, 23))
    h1.pop(1)
    h1.append(
        RawBar(
            ts=utc(2024, 1, 6, 15),
            open=Decimal(1),
            high=Decimal(1),
            low=Decimal(1),
            close=Decimal(1),
        )
    )
    h4 = stock_1h_to_4h(h1)
    assert [b.ts for b in h4] == [utc(2024, 1, 3, 18, 30)]
    assert h4[0].adj_close is None


def test_1h_to_4h_volume_none_propagates() -> None:
    h1 = [
        b.model_copy(update={"volume": None})
        for b in make_bars(AssetClass.STOCK, Timeframe.H1, utc(2024, 11, 29), utc(2024, 11, 29, 23))
    ]
    h4 = stock_1h_to_4h(h1)
    assert len(h4) == 1
    assert h4[0].volume is None


# ----------------------------------------------------------------- yfinance math


def _frame(
    rows: list[tuple[str, float, float, float, float, float, float, float]], tz_time: str
) -> pd.DataFrame:
    idx = pd.DatetimeIndex(
        [pd.Timestamp(f"{d} {tz_time}", tz="America/New_York") for d, *_ in rows]
    )
    data = [r[1:] for r in rows]
    return pd.DataFrame(
        data,
        index=idx,
        columns=["Open", "High", "Low", "Close", "Volume", "Dividends", "Stock Splits"],
    )


DAILY = _frame(
    [
        ("2024-01-02", 100, 102, 99, 101, 1000, 0, 0),
        ("2024-01-03", 101, 103, 100, 102, 1000, 0, 0),
        ("2024-01-04", 51, 52, 50, 51, 2000, 0, 2.0),  # 2:1 split ex-date
        ("2024-01-05", 51, 52, 50, 51, 2000, 0.51, 0),  # dividend ex-date, prev close 51
        ("2024-01-08", 52, 53, 51, 52, 2000, 0, 0),
    ],
    "00:00",
)


def test_build_daily_raw_and_adjusted() -> None:
    bars, actions, warnings = build_stock_bars(DAILY, DAILY, Timeframe.D1)
    assert warnings == []
    assert next(b.ts for b in bars) == utc(2024, 1, 2, 14, 30)  # session open, UTC
    first, split_day, div_day, last = bars[0], bars[2], bars[3], bars[4]
    # raw: undo the later 2:1 split for bars before it
    assert first.close == Decimal("202.000000")
    assert first.volume == 500
    assert split_day.close == Decimal("51.000000")
    # adjusted: dividend factor 1 - 0.51/51 = 0.99 applied before Jan 5
    assert first.adj_close == Decimal("99.9900000000")
    assert split_day.adj_close == Decimal("50.4900000000")
    assert div_day.adj_close == Decimal("51.0000000000")
    assert last.adj_close == last.close
    kinds = [(a.action_type, a.value) for a in actions]
    assert kinds == [
        (CorporateActionType.SPLIT, Decimal("2.0")),
        (CorporateActionType.DIVIDEND, Decimal("0.51")),
    ]


def test_build_hourly_and_4h_from_intraday_frame() -> None:
    hours = ["09:30", "10:30", "11:30", "12:30", "13:30", "14:30", "15:30"]
    idx = pd.DatetimeIndex([pd.Timestamp(f"2024-01-03 {h}", tz="America/New_York") for h in hours])
    hourly = pd.DataFrame(
        [[100, 101, 99, 100.5, 10, 0, 0]] * len(hours),
        index=idx,
        columns=["Open", "High", "Low", "Close", "Volume", "Dividends", "Stock Splits"],
    )
    h1, _, _ = build_stock_bars(hourly, DAILY, Timeframe.H1)
    assert len(h1) == 7
    assert h1[0].ts == utc(2024, 1, 3, 14, 30)
    assert h1[0].close == Decimal("201.000000")  # split on Jan 4 is after this bar
    h4, _, _ = build_stock_bars(hourly, DAILY, Timeframe.H4)
    assert [b.ts for b in h4] == [utc(2024, 1, 3, 14, 30), utc(2024, 1, 3, 18, 30)]


def test_build_skips_nan_rows_and_nonsession_days_and_bad_dividends() -> None:
    daily = _frame(
        [
            ("2024-01-02", 100, 102, 99, 101, float("nan"), 5.0, 0),  # dividend w/o prior close
            ("2024-01-03", float("nan"), 103, 100, 102, 1000, 0, 0),
            ("2024-01-06", 100, 101, 99, 100, 1000, 0, 0),  # Saturday
        ],
        "00:00",
    )
    bars, _, warnings = build_stock_bars(daily, daily, Timeframe.D1)
    assert len(bars) == 1
    assert bars[0].volume is None
    assert any("dividend" in w for w in warnings)
    assert any("missing prices" in w for w in warnings)
    assert any("non-session" in w for w in warnings)


class _StubYF(YFinanceStocksProvider):
    def __init__(self, frames: dict[str, Any], fail: bool = False) -> None:
        super().__init__(
            get_settings(), get_yaml_config(), HttpClient(get_yaml_config().providers.http)
        )
        self.frames = frames
        self.fail = fail
        self.calls: list[str] = []

    def _history(self, ticker: str, interval: str, start: datetime, end: datetime) -> Any:
        self.calls.append(interval)
        if self.fail:
            raise RuntimeError("No data found, symbol may be delisted")
        return self.frames[interval]


async def test_yfinance_fetch_daily_filters_window() -> None:
    prov = _StubYF({"1d": DAILY})
    batch = await prov.fetch_ohlcv(
        "ACME", AssetClass.STOCK, Timeframe.D1, utc(2024, 1, 3), utc(2024, 1, 5, 23)
    )
    assert [b.ts.day for b in batch.bars] == [3, 4, 5]
    assert prov.calls == ["1d"]
    assert len(batch.corporate_actions) == 2


async def test_yfinance_fetch_intraday_clamps_start() -> None:
    hourly = DAILY.iloc[0:0]
    prov = _StubYF({"1d": DAILY, "1h": hourly})
    old = datetime.now(UTC) - timedelta(days=2000)
    batch = await prov.fetch_ohlcv("ACME", AssetClass.STOCK, Timeframe.H1, old, datetime.now(UTC))
    assert prov.calls == ["1d", "1h"]
    assert any("clamped" in w for w in batch.warnings)


async def test_yfinance_errors_become_provider_errors() -> None:
    prov = _StubYF({}, fail=True)
    with pytest.raises(ProviderRequestError, match="delisted"):
        await prov.fetch_ohlcv(
            "ACME", AssetClass.STOCK, Timeframe.D1, utc(2024, 1, 1), utc(2024, 1, 5)
        )


def test_yfinance_history_passes_expected_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class _Ticker:
        def __init__(self, ticker: str) -> None:
            captured["ticker"] = ticker

        def history(self, **kw: Any) -> str:
            captured.update(kw)
            return "frame"

    monkeypatch.setattr("app.providers.adapters.yfinance_stocks.yf.Ticker", _Ticker)
    prov = YFinanceStocksProvider(
        get_settings(), get_yaml_config(), HttpClient(get_yaml_config().providers.http)
    )
    assert prov._history("AAPL", "1h", utc(2024, 1, 1), utc(2024, 1, 2)) == "frame"
    assert captured["ticker"] == "AAPL"
    assert captured["auto_adjust"] is False
    assert captured["actions"] is True
    assert captured["interval"] == "1h"
