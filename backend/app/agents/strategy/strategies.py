"""Strategy interface and the reference strategies.

``generate_signals(data, params)`` returns, per bar (all decided on that bar's
close):

* ``entry``: +1 to go long, -1 to go short, 0 nothing
* ``exit_long`` / ``exit_short``: close an open position of that direction
* ``stop_distance``: protective stop distance in price units for an entry on
  that bar

Signals only use data up to and including the bar they are on. The engine
fills them at the next bar's open.
"""

from __future__ import annotations

import hashlib
import inspect
import itertools
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agents.technical import indicators as ind
from app.agents.technical.indicators import FloatArray


@dataclass(frozen=True, slots=True)
class PriceData:
    ts: list[datetime]
    open: FloatArray
    high: FloatArray
    low: FloatArray
    close: FloatArray

    def __len__(self) -> int:
        return len(self.ts)


@dataclass(frozen=True, slots=True)
class Signals:
    entry: NDArray[np.int8]
    exit_long: NDArray[np.bool_]
    exit_short: NDArray[np.bool_]
    stop_distance: FloatArray


class StrategyParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    atr_period: int = Field(default=14, ge=2)
    atr_mult: float = Field(default=2.0, gt=0)
    allow_short: bool = True


class Strategy(ABC):
    name: ClassVar[str]
    version: ClassVar[str]
    description: ClassVar[str]
    Params: ClassVar[type[StrategyParams]]
    grid: ClassVar[dict[str, list[Any]]]

    @abstractmethod
    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        """Per-bar signals decided on the bar's close."""

    @classmethod
    def code_hash(cls) -> str:
        return hashlib.sha256(inspect.getsource(cls).encode()).hexdigest()[:16]

    @classmethod
    def combinations(cls, grid: dict[str, list[Any]] | None = None) -> list[StrategyParams]:
        """Valid parameter sets of the grid (invalid combos, e.g. fast >= slow, skipped)."""
        g = grid or cls.grid
        keys = sorted(g)
        out: list[StrategyParams] = []
        for values in itertools.product(*(g[k] for k in keys)):
            try:
                out.append(cls.Params(**dict(zip(keys, values, strict=True))))
            except ValueError:
                continue
        return out

    def _stops(self, data: PriceData, p: StrategyParams) -> FloatArray:
        return ind.atr(data.high, data.low, data.close, p.atr_period) * p.atr_mult


def _empty(n: int) -> tuple[NDArray[np.int8], NDArray[np.bool_], NDArray[np.bool_]]:
    return np.zeros(n, dtype=np.int8), np.zeros(n, dtype=np.bool_), np.zeros(n, dtype=np.bool_)


class MaCrossParams(StrategyParams):
    fast: int = Field(default=20, ge=2)
    slow: int = Field(default=50, ge=3)

    @model_validator(mode="after")
    def _order(self) -> MaCrossParams:
        if self.fast >= self.slow:
            raise ValueError("fast must be < slow")
        return self


class MaCrossoverAtr(Strategy):
    name = "ma_crossover_atr"
    version = "1.0.0"
    description = "SMA(fast) crosses SMA(slow): long on up-cross, short on down-cross; ATR stop."
    Params = MaCrossParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "fast": [10, 20, 30],
        "slow": [50, 100, 150],
        "atr_mult": [2.0, 3.0],
    }

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, MaCrossParams)
        fast, slow = ind.sma(data.close, params.fast), ind.sma(data.close, params.slow)
        above = fast > slow
        prev = np.roll(above, 1)
        valid = ~np.isnan(fast) & ~np.isnan(np.roll(slow, 1)) & ~np.isnan(slow)
        valid[0] = False
        up, down = valid & above & ~prev, valid & ~above & prev
        entry, exit_long, exit_short = _empty(len(data))
        entry[up] = 1
        if params.allow_short:
            entry[down] = -1
        exit_long[down] = True
        exit_short[up] = True
        return Signals(entry, exit_long, exit_short, self._stops(data, params))


class RsiParams(StrategyParams):
    period: int = Field(default=14, ge=2)
    band: float = Field(
        default=30.0, gt=0, lt=50, description="oversold = band, overbought = 100 - band"
    )
    exit_level: float = Field(default=50.0, gt=0, lt=100)
    atr_mult: float = Field(default=2.5, gt=0)


class RsiMeanReversion(Strategy):
    name = "rsi_mean_reversion"
    version = "1.0.0"
    description = (
        "RSI falls below the band: long until RSI > exit level; rises above "
        "100 - band: short until RSI < exit level; ATR stop."
    )
    Params = RsiParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "period": [7, 14, 21],
        "band": [20.0, 25.0, 30.0],
        "atr_mult": [2.0, 3.0],
    }

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, RsiParams)
        r = ind.rsi(data.close, params.period)
        prev = np.roll(r, 1)
        prev[0] = np.nan
        ok = ~np.isnan(r) & ~np.isnan(prev)
        low, high = params.band, 100.0 - params.band
        entry, exit_long, exit_short = _empty(len(data))
        entry[ok & (r < low) & (prev >= low)] = 1
        if params.allow_short:
            entry[ok & (r > high) & (prev <= high)] = -1
        exit_long[ok & (r > params.exit_level)] = True
        exit_short[ok & (r < params.exit_level)] = True
        return Signals(entry, exit_long, exit_short, self._stops(data, params))


class DonchianParams(StrategyParams):
    entry_period: int = Field(default=20, ge=2)
    exit_period: int = Field(default=10, ge=2)

    @model_validator(mode="after")
    def _order(self) -> DonchianParams:
        if self.exit_period > self.entry_period:
            raise ValueError("exit_period must be <= entry_period")
        return self


def _rolling(x: FloatArray, n: int, fn: str) -> FloatArray:
    """max/min over the ``n`` bars BEFORE each bar (excludes the current bar)."""
    out = np.full(len(x), np.nan)
    if len(x) > n:
        win = np.lib.stride_tricks.sliding_window_view(x, n)
        vals = win.max(axis=1) if fn == "max" else win.min(axis=1)
        out[n:] = vals[:-1]
    return out


class DonchianBreakout(Strategy):
    name = "donchian_breakout"
    version = "1.0.0"
    description = (
        "Close above the prior N-bar high: long; below the prior N-bar low: short; "
        "exit on the opposite M-bar channel; ATR stop."
    )
    Params = DonchianParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "entry_period": [20, 40, 55],
        "exit_period": [10, 20],
        "atr_mult": [2.0, 3.0],
    }

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, DonchianParams)
        c = data.close
        hi_in, lo_in = (
            _rolling(data.high, params.entry_period, "max"),
            _rolling(data.low, params.entry_period, "min"),
        )
        hi_out, lo_out = (
            _rolling(data.high, params.exit_period, "max"),
            _rolling(data.low, params.exit_period, "min"),
        )
        entry, exit_long, exit_short = _empty(len(data))
        entry[~np.isnan(hi_in) & (c > hi_in)] = 1
        if params.allow_short:
            entry[~np.isnan(lo_in) & (c < lo_in)] = -1
        exit_long[~np.isnan(lo_out) & (c < lo_out)] = True
        exit_short[~np.isnan(hi_out) & (c > hi_out)] = True
        return Signals(entry, exit_long, exit_short, self._stops(data, params))


def _prev(x: FloatArray) -> FloatArray:
    out = np.roll(x, 1).astype(np.float64)
    out[0] = np.nan
    return out


def _cross(a: FloatArray, b: FloatArray) -> tuple[NDArray[np.bool_], NDArray[np.bool_]]:
    """(a crosses above b, a crosses below b) on each bar, NaN-safe."""
    pa, pb = _prev(a), _prev(b)
    ok = ~np.isnan(a) & ~np.isnan(b) & ~np.isnan(pa) & ~np.isnan(pb)
    return ok & (a > b) & (pa <= pb), ok & (a < b) & (pa >= pb)


class PullbackParams(StrategyParams):
    trend_period: int = Field(default=200, ge=2)
    rsi_period: int = Field(default=3, ge=2)
    pullback: float = Field(default=20.0, gt=0, lt=50, description="short-RSI dip level")
    exit_level: float = Field(default=70.0, gt=50, lt=100)


class TrendPullback(Strategy):
    name = "trend_pullback"
    version = "1.0.0"
    description = (
        "Trade dips within the trend: above EMA(trend) buy when a short RSI drops below the "
        "pullback level; below it, short when the RSI rises above 100 - pullback. Exit when "
        "the RSI recovers past the exit level or price crosses the trend EMA; ATR stop."
    )
    Params = PullbackParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "trend_period": [100, 200],
        "rsi_period": [2, 3],
        "pullback": [10.0, 20.0],
        "atr_mult": [2.0, 3.0],
    }

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, PullbackParams)
        c = data.close
        trend = ind.ema(c, params.trend_period)
        r = ind.rsi(c, params.rsi_period)
        low = np.full(len(c), params.pullback)
        high = np.full(len(c), 100.0 - params.pullback)
        _, dips = _cross(r, low)
        spikes, _ = _cross(r, high)
        up = ~np.isnan(trend) & (c > trend)
        down = ~np.isnan(trend) & (c < trend)
        entry, exit_long, exit_short = _empty(len(data))
        entry[dips & up] = 1
        if params.allow_short:
            entry[spikes & down] = -1
        ok = ~np.isnan(r)
        exit_long[(ok & (r > params.exit_level)) | down] = True
        exit_short[(ok & (r < 100.0 - params.exit_level)) | up] = True
        return Signals(entry, exit_long, exit_short, self._stops(data, params))


class MacdParams(StrategyParams):
    fast: int = Field(default=12, ge=2)
    slow: int = Field(default=26, ge=3)
    signal: int = Field(default=9, ge=2)
    trend_filter: bool = Field(default=True, description="only trade with the EMA(200) trend")

    @model_validator(mode="after")
    def _order(self) -> MacdParams:
        if self.fast >= self.slow:
            raise ValueError("fast must be < slow")
        return self


class MacdTrend(Strategy):
    name = "macd_trend"
    version = "1.0.0"
    description = (
        "MACD crosses its signal line: long on an up-cross, short on a down-cross, "
        "optionally only in the direction of EMA(200); exit on the opposite cross; ATR stop."
    )
    Params = MacdParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "fast": [8, 12],
        "slow": [21, 26],
        "trend_filter": [True, False],
        "atr_mult": [2.0, 3.0],
    }

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, MacdParams)
        c = data.close
        m = ind.macd(c, params.fast, params.slow, params.signal)
        up, down = _cross(m.macd, m.signal)
        entry, exit_long, exit_short = _empty(len(data))
        if params.trend_filter:
            trend = ind.ema(c, 200)
            with_up = ~np.isnan(trend) & (c > trend)
            with_down = ~np.isnan(trend) & (c < trend)
        else:
            with_up = with_down = np.ones(len(c), dtype=np.bool_)
        entry[up & with_up] = 1
        if params.allow_short:
            entry[down & with_down] = -1
        exit_long[down] = True
        exit_short[up] = True
        return Signals(entry, exit_long, exit_short, self._stops(data, params))


class BollingerParams(StrategyParams):
    period: int = Field(default=20, ge=2)
    k: float = Field(default=2.0, gt=0, description="band width in standard deviations")


class BollingerReversion(Strategy):
    name = "bollinger_reversion"
    version = "1.0.0"
    description = (
        "Close falls below the lower Bollinger band: long until it is back at the middle "
        "band; rises above the upper band: short until the middle band; ATR stop."
    )
    Params = BollingerParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "period": [20, 30],
        "k": [2.0, 2.5],
        "atr_mult": [2.0, 3.0],
    }

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, BollingerParams)
        c = data.close
        b = ind.bollinger(c, params.period, params.k)
        _, below = _cross(c, b.lower)
        above, _ = _cross(c, b.upper)
        entry, exit_long, exit_short = _empty(len(data))
        entry[below] = 1
        if params.allow_short:
            entry[above] = -1
        mid_ok = ~np.isnan(b.middle)
        exit_long[mid_ok & (c >= b.middle)] = True
        exit_short[mid_ok & (c <= b.middle)] = True
        return Signals(entry, exit_long, exit_short, self._stops(data, params))


STRATEGIES: dict[str, type[Strategy]] = {
    s.name: s
    for s in (
        MaCrossoverAtr,
        RsiMeanReversion,
        DonchianBreakout,
        TrendPullback,
        MacdTrend,
        BollingerReversion,
    )
}


def get_strategy(name: str) -> Strategy:
    if name not in STRATEGIES:
        raise KeyError(f"unknown strategy {name!r}; available: {sorted(STRATEGIES)}")
    return STRATEGIES[name]()
