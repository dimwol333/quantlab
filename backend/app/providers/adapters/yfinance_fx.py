"""FX daily OHLC from Yahoo Finance via ``yfinance`` (no key; development only).

The default FX source when OANDA is not configured (OANDA's REST API is only
offered on some account types and regions). Yahoo's FX daily bars are dated by
London calendar day; each bar is stamped 00:00 UTC of that date (``UTC00``
alignment, like Alpha Vantage). Weekend rows are dropped. Yahoo reports no FX
volume, so volume is NULL with volume_type TICK. Daily bars only: Yahoo's
intraday FX history is short and patchy.

Yahoo has no spot gold/silver series, so XAU_USD and XAG_USD use the front-month
COMEX futures (``GC=F``, ``SI=F``). Futures sit a little above spot (carry), so
levels differ slightly from a broker's spot quote; daily moves track closely.
"""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pandas as pd
import yfinance as yf

from app.agents.market_data.models import RawBar
from app.core.enums import AssetClass, FxDailyAlignment, Timeframe, VolumeType
from app.providers.base import OHLCVBatch, OHLCVProvider, ProviderRequestError
from app.providers.registry import register_provider

PRICE_Q = Decimal("0.000001")
METAL_FUTURES = {"XAU_USD": "GC=F", "XAG_USD": "SI=F"}


def yahoo_fx_ticker(ticker: str) -> str:
    """``EUR_USD`` -> ``EURUSD=X``; ``XAU_USD`` -> ``GC=F`` (see module docstring)."""
    if ticker in METAL_FUTURES:
        return METAL_FUTURES[ticker]
    base, quote = ticker.split("_")
    return f"{base}{quote}=X"


def build_fx_bars(frame: pd.DataFrame) -> tuple[list[RawBar], list[str]]:
    """Convert a yfinance daily FX frame into UTC00-stamped bars (pure; unit tested)."""
    warnings: list[str] = []
    bars: list[RawBar] = []
    index = pd.DatetimeIndex(frame.index)
    records: list[dict[str, Any]] = frame.to_dict("records")  # type: ignore[assignment]
    for stamp, row in zip(index, records, strict=True):
        day = stamp.date()
        if day.weekday() >= 5:
            continue
        values: list[Any] = [row.get(k) for k in ("Open", "High", "Low", "Close")]
        if any(v is None or math.isnan(float(v)) for v in values):
            warnings.append(f"bar {day} has missing prices; skipped")
            continue
        o, h, low, c = (Decimal(repr(float(v))).quantize(PRICE_Q) for v in values)
        bars.append(
            RawBar(
                ts=datetime.combine(day, time(0), tzinfo=UTC),
                open=o,
                high=h,
                low=low,
                close=c,
                volume=None,
            )
        )
    return bars, warnings


@register_provider
class YFinanceFxProvider(OHLCVProvider):
    name = "yfinance_fx"
    asset_classes = frozenset({AssetClass.FX})
    timeframes = frozenset({Timeframe.D1})
    volume_type = VolumeType.TICK
    fx_daily_alignment = FxDailyAlignment.UTC00

    def _history(self, ticker: str, start: datetime, end: datetime) -> Any:
        return yf.Ticker(ticker).history(
            start=start,
            end=end,
            interval="1d",
            auto_adjust=False,
            actions=False,
            raise_errors=True,
        )

    async def fetch_ohlcv(
        self,
        ticker: str,
        asset_class: AssetClass,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> OHLCVBatch:
        symbol = yahoo_fx_ticker(ticker)
        try:
            frame = await asyncio.to_thread(
                self._history, symbol, start - timedelta(days=1), end + timedelta(days=1)
            )
        except Exception as exc:  # yfinance raises many exception types
            raise ProviderRequestError(f"yfinance {symbol}: {exc}") from exc
        bars, warnings = build_fx_bars(frame)
        return OHLCVBatch(bars=[b for b in bars if start <= b.ts <= end], warnings=warnings)
