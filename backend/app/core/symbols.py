"""Symbol conventions: stocks as tickers (AAPL), FX as BASE_QUOTE (EUR_USD)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.enums import AssetClass

_FX_RE = re.compile(r"^[A-Z]{3}_[A-Z]{3}$")
_STOCK_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


@dataclass(frozen=True, slots=True)
class ParsedSymbol:
    ticker: str
    asset_class: AssetClass
    base_currency: str | None
    quote_currency: str | None


def parse_symbol(ticker: str, asset_class: AssetClass) -> ParsedSymbol:
    """Validate ``ticker`` against the naming convention of ``asset_class``."""
    if asset_class is AssetClass.FX:
        if not _FX_RE.match(ticker):
            raise ValueError(f"FX symbol must look like EUR_USD, got {ticker!r}")
        base, quote = ticker.split("_")
        if base == quote:
            raise ValueError(f"FX base and quote must differ: {ticker!r}")
        return ParsedSymbol(ticker, asset_class, base, quote)
    if not _STOCK_RE.match(ticker):
        raise ValueError(f"stock symbol must be an upper-case ticker, got {ticker!r}")
    return ParsedSymbol(ticker, asset_class, None, None)


def price_decimals(asset_class: AssetClass, ticker: str, last_price: float) -> int:
    """Display/rounding precision for price levels: JPY pairs 3, other FX 5, stocks 2 (4 < $1)."""
    if asset_class is AssetClass.FX:
        return 3 if ticker.endswith("_JPY") else 5
    return 2 if last_price >= 1 else 4
