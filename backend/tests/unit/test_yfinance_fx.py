from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pandas as pd
import pytest

from app.core.config import get_settings, get_yaml_config
from app.core.enums import AssetClass, FxDailyAlignment, Timeframe
from app.providers.adapters.yfinance_fx import YFinanceFxProvider, build_fx_bars, yahoo_fx_ticker
from app.providers.base import ProviderRequestError
from app.providers.http import HttpClient


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


# Yahoo dates FX daily bars at London midnight; 2024-06-01/02 are a weekend.
FRAME = pd.DataFrame(
    {
        "Open": [1.08, 1.085, 1.084, 1.086, float("nan")],
        "High": [1.09, 1.087, 1.09, 1.088, 1.09],
        "Low": [1.07, 1.083, 1.08, 1.082, 1.08],
        "Close": [1.085, 1.084, 1.0855555555, 1.087, 1.085],
        "Volume": [0, 0, 0, 0, 0],
    },
    index=pd.DatetimeIndex(
        ["2024-05-31", "2024-06-01", "2024-06-03", "2024-06-04", "2024-06-05"]
    ).tz_localize("Europe/London"),
)


class _Stub(YFinanceFxProvider):
    def __init__(self, fail: bool = False) -> None:
        super().__init__(
            get_settings(), get_yaml_config(), HttpClient(get_yaml_config().providers.http)
        )
        self.fail = fail
        self.symbols: list[str] = []

    def _history(self, ticker: str, start: datetime, end: datetime) -> Any:
        self.symbols.append(ticker)
        if self.fail:
            raise RuntimeError("No data found, symbol may be delisted")
        return FRAME


def test_ticker_mapping() -> None:
    assert yahoo_fx_ticker("EUR_USD") == "EURUSD=X"
    assert yahoo_fx_ticker("USD_JPY") == "USDJPY=X"
    assert yahoo_fx_ticker("XAU_USD") == "GC=F"
    assert yahoo_fx_ticker("XAG_USD") == "SI=F"


def test_build_stamps_utc_midnight_and_drops_weekends_and_nans() -> None:
    bars, warnings = build_fx_bars(FRAME)
    assert [b.ts for b in bars] == [utc(2024, 5, 31), utc(2024, 6, 3), utc(2024, 6, 4)]
    assert bars[1].close == Decimal("1.085556")
    assert all(b.volume is None for b in bars)
    assert warnings == ["bar 2024-06-05 has missing prices; skipped"]


async def test_fetch_filters_window_and_maps_symbol() -> None:
    prov = _Stub()
    batch = await prov.fetch_ohlcv(
        "EUR_USD", AssetClass.FX, Timeframe.D1, utc(2024, 6, 3), utc(2024, 6, 4)
    )
    assert [b.ts.day for b in batch.bars] == [3, 4]
    assert prov.symbols == ["EURUSD=X"]
    assert prov.fx_daily_alignment is FxDailyAlignment.UTC00
    assert prov.supports(AssetClass.FX, Timeframe.D1)
    assert not prov.supports(AssetClass.FX, Timeframe.H1)


async def test_errors_become_provider_errors() -> None:
    with pytest.raises(ProviderRequestError, match="EURUSD=X"):
        await _Stub(fail=True).fetch_ohlcv(
            "EUR_USD", AssetClass.FX, Timeframe.D1, utc(2024, 6, 3), utc(2024, 6, 4)
        )


def test_history_passes_expected_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class _Ticker:
        def __init__(self, ticker: str) -> None:
            captured["ticker"] = ticker

        def history(self, **kw: Any) -> str:
            captured.update(kw)
            return "frame"

    monkeypatch.setattr("app.providers.adapters.yfinance_fx.yf.Ticker", _Ticker)
    prov = YFinanceFxProvider(
        get_settings(), get_yaml_config(), HttpClient(get_yaml_config().providers.http)
    )
    assert prov._history("EURUSD=X", utc(2024, 1, 1), utc(2024, 1, 2)) == "frame"
    assert captured["ticker"] == "EURUSD=X"
    assert captured["interval"] == "1d"
