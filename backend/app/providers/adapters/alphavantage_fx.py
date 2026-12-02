"""FX daily OHLC from Alpha Vantage (fallback when OANDA is not configured).

Only daily bars (``FX_DAILY``); intraday FX is not on the free tier. Bars are
stamped 00:00 UTC of the reported date (``UTC00`` alignment). No volume is
provided, so volume is NULL with volume_type TICK.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any

from app.agents.market_data.models import RawBar
from app.core.enums import AssetClass, FxDailyAlignment, Timeframe, VolumeType
from app.providers.base import (
    OHLCVBatch,
    OHLCVProvider,
    ProviderRequestError,
    ProviderUnavailableError,
)
from app.providers.http import HttpStatusError
from app.providers.registry import register_provider

URL = "https://www.alphavantage.co/query"
SERIES_KEY = "Time Series FX (Daily)"


def parse_fx_daily(payload: dict[str, Any]) -> list[RawBar]:
    if "Error Message" in payload:
        raise ProviderRequestError(f"alphavantage: {payload['Error Message']}")
    for key in ("Note", "Information"):
        if key in payload:
            raise ProviderUnavailableError(f"alphavantage: {payload[key]}")
    series = payload.get(SERIES_KEY)
    if not isinstance(series, dict):
        raise ProviderRequestError("alphavantage: unexpected response shape")
    bars = [
        RawBar(
            ts=datetime.combine(date.fromisoformat(day), time(0), tzinfo=UTC),
            open=Decimal(v["1. open"]),
            high=Decimal(v["2. high"]),
            low=Decimal(v["3. low"]),
            close=Decimal(v["4. close"]),
            volume=None,
        )
        for day, v in series.items()
    ]
    return sorted(bars, key=lambda b: b.ts)


@register_provider
class AlphaVantageFxProvider(OHLCVProvider):
    name = "alphavantage_fx"
    required_secrets = ("alphavantage_api_key",)
    asset_classes = frozenset({AssetClass.FX})
    timeframes = frozenset({Timeframe.D1})
    volume_type = VolumeType.TICK
    fx_daily_alignment = FxDailyAlignment.UTC00

    async def fetch_ohlcv(
        self,
        ticker: str,
        asset_class: AssetClass,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> OHLCVBatch:
        base, quote = ticker.split("_")
        params = {
            "function": "FX_DAILY",
            "from_symbol": base,
            "to_symbol": quote,
            "outputsize": self.config.providers.alphavantage_fx_outputsize,
            "apikey": self._secret("alphavantage_api_key"),
        }
        try:
            payload = await self.http.get_json(URL, params=params)
        except HttpStatusError as exc:
            raise ProviderRequestError(f"alphavantage {ticker}: HTTP {exc.status_code}") from exc
        bars = [b for b in parse_fx_daily(payload) if start <= b.ts <= end]
        warnings = []
        if self.config.providers.alphavantage_fx_outputsize == "compact":
            warnings.append("alphavantage compact output: only the latest ~100 daily bars")
        return OHLCVBatch(bars=bars, warnings=warnings)
