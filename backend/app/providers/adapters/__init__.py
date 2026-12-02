"""Importing this package registers every adapter with the provider registry."""

from app.providers.adapters import (
    alphavantage_fx,
    finnhub_calendars,
    fred_macro,
    fred_release_calendar,
    news_feeds,
    oanda_fx,
    sec_edgar,
    yfinance_fx,
    yfinance_stocks,
)

__all__ = [
    "alphavantage_fx",
    "finnhub_calendars",
    "fred_macro",
    "fred_release_calendar",
    "news_feeds",
    "oanda_fx",
    "sec_edgar",
    "yfinance_fx",
    "yfinance_stocks",
]
