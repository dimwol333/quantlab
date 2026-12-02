"""Stocks OHLCV from Yahoo Finance via ``yfinance`` (unofficial; development only).

Yahoo's OHLC (``auto_adjust=False``) are split-adjusted but not
dividend-adjusted. This adapter rebuilds both series we store:

* raw = split-adjusted price x product of split ratios with ex-date after the bar
* adjusted = split-adjusted price x product over later dividends of
  (1 - dividend / previous close) — the standard CRSP/Yahoo method.

Splits and dividends are returned as corporate actions. 4h bars are built from
1h bars by session (yfinance has no 4h interval).
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pandas as pd
import yfinance as yf

from app.agents.market_data.models import RawBar
from app.agents.market_data.resample import stock_1h_to_4h
from app.core.enums import AssetClass, CorporateActionType, Timeframe, VolumeType
from app.core.market_calendar import nyse_session
from app.core.timeutil import NEW_YORK, utcnow
from app.providers.base import (
    CorporateActionRecord,
    OHLCVBatch,
    OHLCVProvider,
    ProviderRequestError,
)
from app.providers.registry import register_provider

RAW_Q = Decimal("0.000001")
ADJ_Q = Decimal("0.0000000001")
INTRADAY_MAX_DAYS = 729


def _dec(value: float, q: Decimal) -> Decimal:
    return Decimal(repr(float(value))).quantize(q)


@dataclass(frozen=True, slots=True)
class _Action:
    day: date
    kind: CorporateActionType
    value: float


def _rows(frame: pd.DataFrame) -> list[tuple[pd.Timestamp, dict[str, Any]]]:
    index = pd.DatetimeIndex(frame.index)
    records: list[dict[str, Any]] = frame.to_dict("records")  # type: ignore[assignment]
    return list(zip(index, records, strict=True))


def _actions(daily: pd.DataFrame) -> list[_Action]:
    out: list[_Action] = []
    for idx, row in _rows(daily):
        day = idx.tz_convert(NEW_YORK).date()
        split = float(row.get("Stock Splits", 0.0) or 0.0)
        div = float(row.get("Dividends", 0.0) or 0.0)
        if split and split != 1.0:
            out.append(_Action(day, CorporateActionType.SPLIT, split))
        if div > 0:
            out.append(_Action(day, CorporateActionType.DIVIDEND, div))
    return out


def _daily_closes(daily: pd.DataFrame) -> list[tuple[date, float]]:
    closes = [(idx.tz_convert(NEW_YORK).date(), float(row["Close"])) for idx, row in _rows(daily)]
    return sorted(c for c in closes if not math.isnan(c[1]))


def _prev_close(closes: list[tuple[date, float]], day: date) -> float | None:
    prior = [c for d, c in closes if d < day]
    return prior[-1] if prior else None


def build_stock_bars(
    prices: pd.DataFrame, daily: pd.DataFrame, timeframe: Timeframe
) -> tuple[list[RawBar], list[CorporateActionRecord], list[str]]:
    """Convert yfinance frames into raw+adjusted bars (pure; unit tested).

    ``prices``: the requested interval (1h or 1d), split-adjusted OHLCV.
    ``daily``: daily frame with Dividends/Stock Splits columns, covering from the
    first requested bar up to today (later actions change earlier adjustments).
    """
    warnings: list[str] = []
    actions = _actions(daily)
    closes = _daily_closes(daily)
    div_factors: list[tuple[date, float]] = []
    for a in actions:
        if a.kind is CorporateActionType.DIVIDEND:
            prev = _prev_close(closes, a.day)
            if prev is None or prev <= a.value:
                warnings.append(f"dividend on {a.day} skipped: no usable previous close")
                continue
            div_factors.append((a.day, 1.0 - a.value / prev))
    splits = [(a.day, a.value) for a in actions if a.kind is CorporateActionType.SPLIT]

    bars: list[RawBar] = []
    for stamp, row in _rows(prices):
        local = stamp.tz_convert(NEW_YORK)
        bar_day = local.date()
        if timeframe is Timeframe.D1:
            session = nyse_session(bar_day)
            if session is None:
                warnings.append(f"daily bar on non-session day {bar_day} ignored")
                continue
            ts = session[0]
        else:
            ts = stamp.tz_convert("UTC").to_pydatetime()
        values = [row["Open"], row["High"], row["Low"], row["Close"]]
        if any(v is None or (isinstance(v, float) and math.isnan(v)) for v in values):
            warnings.append(f"bar {ts.isoformat()} has missing prices; skipped")
            continue
        split_mult = math.prod(r for d, r in splits if d > bar_day)
        div_mult = math.prod(f for d, f in div_factors if d > bar_day)
        o, h, low, c = (float(v) for v in values)
        vol_raw = row.get("Volume")
        volume = None
        if vol_raw is not None and not (isinstance(vol_raw, float) and math.isnan(vol_raw)):
            volume = round(float(vol_raw) / split_mult)
        bars.append(
            RawBar(
                ts=ts,
                open=_dec(o * split_mult, RAW_Q),
                high=_dec(h * split_mult, RAW_Q),
                low=_dec(low * split_mult, RAW_Q),
                close=_dec(c * split_mult, RAW_Q),
                volume=volume,
                adj_open=_dec(o * div_mult, ADJ_Q),
                adj_high=_dec(h * div_mult, ADJ_Q),
                adj_low=_dec(low * div_mult, ADJ_Q),
                adj_close=_dec(c * div_mult, ADJ_Q),
            )
        )
    records = [
        CorporateActionRecord(
            ex_date=datetime.combine(a.day, time(0), tzinfo=NEW_YORK),
            action_type=a.kind,
            value=Decimal(repr(a.value)),
        )
        for a in actions
    ]
    if timeframe is Timeframe.H4:
        bars = stock_1h_to_4h(bars)
    return bars, records, warnings


@register_provider
class YFinanceStocksProvider(OHLCVProvider):
    name = "yfinance"
    asset_classes = frozenset({AssetClass.STOCK})
    timeframes = frozenset({Timeframe.H1, Timeframe.H4, Timeframe.D1})
    volume_type = VolumeType.REAL

    def _history(self, ticker: str, interval: str, start: datetime, end: datetime) -> Any:
        return yf.Ticker(ticker).history(
            start=start,
            end=end,
            interval=interval,
            auto_adjust=False,
            actions=True,
            prepost=False,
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
        warnings: list[str] = []
        now = utcnow()
        if timeframe is not Timeframe.D1 and start < now - timedelta(days=INTRADAY_MAX_DAYS):
            start = now - timedelta(days=INTRADAY_MAX_DAYS)
            warnings.append(f"yfinance intraday limited to {INTRADAY_MAX_DAYS} days; start clamped")
        try:
            daily = await asyncio.to_thread(
                self._history, ticker, "1d", start - timedelta(days=10), now + timedelta(days=1)
            )
            if timeframe is Timeframe.D1:
                prices = daily
            else:
                prices = await asyncio.to_thread(
                    self._history, ticker, "1h", start, end + timedelta(hours=1)
                )
        except Exception as exc:  # yfinance raises many exception types
            raise ProviderRequestError(f"yfinance {ticker}: {exc}") from exc
        bars, actions, build_warnings = build_stock_bars(prices, daily, timeframe)
        bars = [b for b in bars if start <= b.ts <= end]
        return OHLCVBatch(bars=bars, corporate_actions=actions, warnings=warnings + build_warnings)
