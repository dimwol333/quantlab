"""Shared enumerations. Stored in the database as VARCHAR + CHECK constraint."""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum


class AssetClass(StrEnum):
    STOCK = "STOCK"
    FX = "FX"


class Timeframe(StrEnum):
    M5 = "5m"
    M15 = "15m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"

    @property
    def intraday_fixed(self) -> bool:
        """Fixed-length bars on the clock (5m, 15m, 1h); 4h/1d follow session alignment."""
        return self in (Timeframe.M5, Timeframe.M15, Timeframe.H1)

    @property
    def duration(self) -> timedelta:
        """Nominal bar length. Session-bound bars (stocks) can be shorter."""
        return _TF_DURATION[self]


_TF_DURATION: dict[Timeframe, timedelta] = {
    Timeframe.M5: timedelta(minutes=5),
    Timeframe.M15: timedelta(minutes=15),
    Timeframe.H1: timedelta(hours=1),
    Timeframe.H4: timedelta(hours=4),
    Timeframe.D1: timedelta(days=1),
}


class VolumeType(StrEnum):
    REAL = "REAL"
    TICK = "TICK"


class ImpactLevel(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class CorporateActionType(StrEnum):
    SPLIT = "SPLIT"
    DIVIDEND = "DIVIDEND"


class EarningsHour(StrEnum):
    BMO = "BMO"  # before market open
    AMC = "AMC"  # after market close
    DMH = "DMH"  # during market hours
    UNKNOWN = "UNKNOWN"


class JobStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class AgentRunStatus(StrEnum):
    SUCCESS = "SUCCESS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"


class FxDailyAlignment(StrEnum):
    """Where an FX daily bar starts. Depends on the data source."""

    NY17 = "NY17"  # 17:00 America/New_York (OANDA dailyAlignment=17)
    UTC00 = "UTC00"  # 00:00 UTC (Alpha Vantage FX_DAILY dates)


class Bias(StrEnum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    NEUTRAL = "NEUTRAL"


class Direction(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"

    @property
    def sign(self) -> int:
        return 1 if self is Direction.LONG else -1
