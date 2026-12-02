"""FX OHLCV from OANDA v20 REST (market data only — no trading endpoints are used).

Mid prices (``price=M``). Volume is OANDA's tick volume. Candles are aligned
to 17:00 America/New_York (``dailyAlignment=17``), so 4h candles start at
17/21/01/05/09/13 New York time.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from app.agents.market_data.models import RawBar
from app.core.enums import AssetClass, FxDailyAlignment, Timeframe, VolumeType
from app.core.timeutil import isoformat_z
from app.providers.base import (
    OHLCVBatch,
    OHLCVProvider,
    ProviderRequestError,
    ProviderUnavailableError,
)
from app.providers.http import HttpStatusError
from app.providers.registry import register_provider

_BASE = {
    "practice": "https://api-fxpractice.oanda.com",
    "live": "https://api-fxtrade.oanda.com",
}
_GRANULARITY = {Timeframe.H1: "H1", Timeframe.H4: "H4", Timeframe.D1: "D"}
PAGE_SIZE = 5000


def parse_oanda_time(value: str) -> datetime:
    """Parse RFC3339 with nanoseconds, e.g. ``2024-01-02T22:00:00.000000000Z``."""
    head, _, frac = value.rstrip("Z").partition(".")
    micro = (frac + "000000")[:6] if frac else "000000"
    return datetime.fromisoformat(f"{head}.{micro}+00:00")


def parse_candles(payload: dict[str, Any]) -> list[RawBar]:
    bars: list[RawBar] = []
    for candle in payload.get("candles", []):
        mid = candle["mid"]
        bars.append(
            RawBar(
                ts=parse_oanda_time(candle["time"]),
                open=Decimal(mid["o"]),
                high=Decimal(mid["h"]),
                low=Decimal(mid["l"]),
                close=Decimal(mid["c"]),
                volume=int(candle["volume"]),
                complete=bool(candle["complete"]),
            )
        )
    return bars


@register_provider
class OandaFxProvider(OHLCVProvider):
    name = "oanda"
    required_secrets = ("oanda_api_token",)
    asset_classes = frozenset({AssetClass.FX})
    timeframes = frozenset({Timeframe.H1, Timeframe.H4, Timeframe.D1})
    volume_type = VolumeType.TICK
    fx_daily_alignment = FxDailyAlignment.NY17

    async def fetch_ohlcv(
        self,
        ticker: str,
        asset_class: AssetClass,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> OHLCVBatch:
        token = self._secret("oanda_api_token")
        url = f"{_BASE[self.settings.oanda_environment]}/v3/instruments/{ticker}/candles"
        headers = {"Authorization": f"Bearer {token}", "Accept-Datetime-Format": "RFC3339"}
        bars: list[RawBar] = []
        cursor = start
        while cursor <= end:
            params = {
                "price": "M",
                "granularity": _GRANULARITY[timeframe],
                "from": isoformat_z(cursor),
                "count": str(PAGE_SIZE),
                "alignmentTimezone": "America/New_York",
                "dailyAlignment": "17",
                "includeFirst": "true",
            }
            try:
                payload = await self.http.get_json(url, params=params, headers=headers)
            except HttpStatusError as exc:
                if exc.status_code in (401, 403):
                    raise ProviderUnavailableError(f"oanda: access denied ({exc})") from exc
                raise ProviderRequestError(f"oanda {ticker}: {exc}") from exc
            page = parse_candles(payload)
            bars.extend(b for b in page if b.ts <= end)
            if len(page) < PAGE_SIZE or page[-1].ts >= end:
                break
            cursor = page[-1].ts + timedelta(seconds=1)
        return OHLCVBatch(bars=bars)
