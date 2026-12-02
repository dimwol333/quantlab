"""Provider registry: maps config names to adapter classes and builds instances."""

from __future__ import annotations

import logging
from typing import TypeVar

from app.core.config import Settings, YamlConfig
from app.core.enums import AssetClass, Timeframe
from app.providers.base import (
    DataProvider,
    EarningsCalendarProvider,
    EconomicCalendarProvider,
    FundamentalsProvider,
    MacroProvider,
    NewsProvider,
    OHLCVProvider,
    ProviderStatus,
)
from app.providers.http import HttpClient

logger = logging.getLogger(__name__)

_REGISTRY: dict[str, type[DataProvider]] = {}
_WARNED: set[str] = set()

P = TypeVar("P", bound=type[DataProvider])


def register_provider[P: type[DataProvider]](cls: P) -> P:
    if cls.name in _REGISTRY and _REGISTRY[cls.name] is not cls:
        raise ValueError(f"duplicate provider name {cls.name!r}")
    _REGISTRY[cls.name] = cls
    return cls


def registered_names() -> list[str]:
    return sorted(_REGISTRY)


class ProviderRegistry:
    def __init__(self, settings: Settings, config: YamlConfig, http: HttpClient) -> None:
        # Import adapters so their @register_provider decorators run.
        from app.providers import adapters  # noqa: F401

        self.settings = settings
        self.config = config
        self.http = http
        self._instances: dict[str, DataProvider] = {}

    def get(self, name: str) -> DataProvider:
        if name not in _REGISTRY:
            raise KeyError(f"unknown provider {name!r}; registered: {registered_names()}")
        if name not in self._instances:
            self._instances[name] = _REGISTRY[name](self.settings, self.config, self.http)
        return self._instances[name]

    def configured_names(self) -> list[str]:
        p = self.config.providers
        names: list[str] = []
        for lst in [
            *p.ohlcv.values(),
            p.economic_calendar,
            p.earnings_calendar,
            p.fundamentals,
            p.macro,
            p.news,
        ]:
            names.extend(n for n in lst if n not in names)
        return names

    def statuses(self) -> list[ProviderStatus]:
        return [self.get(n).status() for n in self.configured_names()]

    def _enabled(self, names: list[str], capability: str) -> list[DataProvider]:
        out: list[DataProvider] = []
        for name in names:
            provider = self.get(name)
            if provider.capability != capability:
                raise TypeError(f"provider {name!r} does not provide {capability}")
            status = provider.status()
            if status.enabled:
                out.append(provider)
            elif name not in _WARNED:
                _WARNED.add(name)
                logger.warning("data provider %s disabled: %s", name, status.reason)
        return out

    def ohlcv_providers(self, asset_class: AssetClass, timeframe: Timeframe) -> list[OHLCVProvider]:
        names = self.config.providers.ohlcv.get(asset_class, [])
        return [
            p
            for p in self._enabled(names, "ohlcv")
            if isinstance(p, OHLCVProvider) and p.supports(asset_class, timeframe)
        ]

    def economic_calendar_providers(self) -> list[EconomicCalendarProvider]:
        names = self.config.providers.economic_calendar
        return [
            p
            for p in self._enabled(names, "economic_calendar")
            if isinstance(p, EconomicCalendarProvider)
        ]

    def earnings_calendar_providers(self) -> list[EarningsCalendarProvider]:
        names = self.config.providers.earnings_calendar
        return [
            p
            for p in self._enabled(names, "earnings_calendar")
            if isinstance(p, EarningsCalendarProvider)
        ]

    def fundamentals_providers(self) -> list[FundamentalsProvider]:
        names = self.config.providers.fundamentals
        return [
            p for p in self._enabled(names, "fundamentals") if isinstance(p, FundamentalsProvider)
        ]

    def macro_providers(self) -> list[MacroProvider]:
        names = self.config.providers.macro
        return [p for p in self._enabled(names, "macro") if isinstance(p, MacroProvider)]

    def news_providers(self) -> list[NewsProvider]:
        names = self.config.providers.news
        return [p for p in self._enabled(names, "news") if isinstance(p, NewsProvider)]
