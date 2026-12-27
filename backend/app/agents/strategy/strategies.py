"""Strategy interface and the reference strategies.

``generate_signals(data, params)`` returns, per bar (all decided on that bar's
close):

* ``entry``: +1 to go long, -1 to go short, 0 nothing
* ``exit_long`` / ``exit_short``: close an open position of that direction
* ``stop_distance``: protective stop distance in price units for an entry on
  that bar
* ``target_distance`` (optional): take-profit distance in price units for an
  entry on that bar; NaN or absent means no fixed target

Signals only use data up to and including the bar they are on. The engine
fills them at the next bar's open.
"""

from __future__ import annotations

import hashlib
import inspect
import itertools
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, ClassVar

import numpy as np
import pandas as pd
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agents.strategy import ict
from app.agents.technical import indicators as ind
from app.agents.technical.indicators import FloatArray
from app.core.enums import Timeframe
from app.core.timeutil import NEW_YORK


@dataclass(frozen=True, slots=True)
class CompanionData:
    """A correlated market on the same timestamps (NaN where it has no bar), for SMT."""

    high: FloatArray
    low: FloatArray
    close: FloatArray

    @classmethod
    def from_lists(
        cls, high: list[float | None], low: list[float | None], close: list[float | None]
    ) -> CompanionData:
        def arr(x: list[float | None]) -> FloatArray:
            return np.array([np.nan if v is None else v for v in x], dtype=np.float64)

        return cls(arr(high), arr(low), arr(close))


@dataclass(frozen=True, slots=True)
class PriceData:
    ts: list[datetime]
    open: FloatArray
    high: FloatArray
    low: FloatArray
    close: FloatArray
    companion: CompanionData | None = None

    @classmethod
    def of(
        cls,
        ts: list[datetime],
        open_: Any,
        high: Any,
        low: Any,
        close: Any,
        companion: CompanionData | None = None,
    ) -> PriceData:
        """Build from any sequences (converted to float arrays)."""
        return cls(
            ts,
            np.asarray(open_, dtype=np.float64),
            np.asarray(high, dtype=np.float64),
            np.asarray(low, dtype=np.float64),
            np.asarray(close, dtype=np.float64),
            companion,
        )

    def __len__(self) -> int:
        return len(self.ts)


@dataclass(frozen=True, slots=True)
class Signals:
    entry: NDArray[np.int8]
    exit_long: NDArray[np.bool_]
    exit_short: NDArray[np.bool_]
    stop_distance: FloatArray
    target_distance: FloatArray | None = None


class StrategyParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    atr_period: int = Field(default=14, ge=2)
    atr_mult: float = Field(default=2.0, gt=0)
    allow_short: bool = True


class Strategy(ABC):
    #: True if the strategy reads a companion market (SMT); the backtester loads it.
    needs_companion: ClassVar[bool] = False
    #: Parameters that define *what* is traded (e.g. session hours), not tuning knobs:
    #: the sensitivity check does not shift them (a shifted hour is another strategy).
    structural_params: ClassVar[frozenset[str]] = frozenset()
    #: False for pure bracket strategies: an opposite signal does not close a position.
    reverse_on_opposite: ClassVar[bool] = True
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


# ----------------------------------------------------------------- liquidity sweeps


@dataclass(frozen=True, slots=True)
class LiquidityLevels:
    """External liquidity per bar, known at that bar's open (built from earlier bars only).

    ``buyside`` / ``sellside``: the level above / below price where stops rest.
    ``*_intact``: no earlier close beyond the level since it formed, so the
    liquidity is still resting there. ``valid``: the range is wide enough to trade.
    """

    buyside: FloatArray
    sellside: FloatArray
    buyside_intact: NDArray[np.bool_]
    sellside_intact: NDArray[np.bool_]
    valid: NDArray[np.bool_]
    atr: FloatArray


class SweepParamsBase(StrategyParams):
    atr_buffer: float = Field(default=0.25, ge=0, description="stop beyond the sweep wick, in ATRs")
    target_frac: float = Field(
        default=1.0,
        gt=0,
        le=1,
        description="1 = opposite external liquidity, 0.5 = range midpoint (equilibrium)",
    )
    min_rr: float = Field(default=1.5, ge=0, description="skip sweeps whose target/stop is lower")
    trend_days: int = Field(
        default=0,
        ge=0,
        description="0 = off; else only trend-aligned sweeps: long when the previous trading "
        "day closed above its EMA(trend_days) of daily closes, short when below",
    )


def daily_trend(data: PriceData, days: int) -> NDArray[np.int8]:
    """Higher-timeframe trend per bar: +1 up, -1 down, 0 unknown.

    Trading days end at 17:00 New York (the FX day). For a bar on day k the trend
    is the sign of (close - EMA(days) of daily closes) on day k-1, the last day
    completed before the bar, so no bar sees its own day.
    """
    n = len(data)
    out = np.zeros(n, dtype=np.int8)
    if days <= 0 or n == 0:
        return out
    keys = [(t.astimezone(NEW_YORK) + timedelta(hours=7)).date() for t in data.ts]
    day_index = np.zeros(n, dtype=np.int64)
    closes: list[float] = []
    for i in range(n):
        if i == 0 or keys[i] != keys[i - 1]:
            closes.append(float(data.close[i]))
        else:
            closes[-1] = float(data.close[i])
        day_index[i] = len(closes) - 1
    daily = np.array(closes, dtype=np.float64)
    ema = ind.ema(daily, days)
    with np.errstate(invalid="ignore"):
        sign = np.where(np.isnan(ema), 0, np.sign(daily - ema)).astype(np.int8)
    prev = day_index - 1
    has_prev = prev >= 0
    out[has_prev] = sign[prev[has_prev]]
    return out


class LiquiditySweepParams(SweepParamsBase):
    swing: int = Field(default=3, ge=1, description="bars on each side that confirm a swing point")
    range_period: int = Field(default=60, ge=5, description="bars that define the trading range")
    min_range_atr: float = Field(default=3.0, ge=0, description="minimum range height in ATRs")


class SessionSweepParams(SweepParamsBase):
    min_range_atr: float = Field(default=0.5, ge=0, description="minimum session range in ATRs")


class SweepStrategy(Strategy):
    """Shared sweep logic; subclasses define where the external liquidity sits.

    A sweep is a bar that trades beyond an intact external level and closes back
    inside it: a run on the stops resting there that failed. Trade the reversal:
    entry at the next open, stop beyond the sweep wick plus a small ATR buffer,
    take-profit at the liquidity on the other side of the range.
    """

    @abstractmethod
    def liquidity(self, data: PriceData, params: StrategyParams) -> LiquidityLevels:
        """External liquidity levels for every bar."""

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, SweepParamsBase)
        lv = self.liquidity(data, params)
        h, low, c = data.high, data.low, data.close
        with np.errstate(invalid="ignore"):
            short = lv.valid & lv.buyside_intact & (h > lv.buyside) & (c < lv.buyside)
            long_ = lv.valid & lv.sellside_intact & (low < lv.sellside) & (c > lv.sellside)
        both = short & long_
        short, long_ = short & ~both, long_ & ~both
        height = lv.buyside - lv.sellside
        buffer = params.atr_buffer * lv.atr
        stop = np.full(len(data), np.nan)
        target = np.full(len(data), np.nan)
        stop[short] = (h - c + buffer)[short]
        stop[long_] = (c - low + buffer)[long_]
        keep = 1.0 - params.target_frac
        target[short] = (c - (lv.sellside + keep * height))[short]
        target[long_] = ((lv.buyside - keep * height) - c)[long_]
        with np.errstate(invalid="ignore"):
            ok = (target > 0) & (stop > 0) & (target >= params.min_rr * stop)
        if params.trend_days > 0:
            trend = daily_trend(data, params.trend_days)
            ok_long, ok_short = ok & (trend > 0), ok & (trend < 0)
        else:
            ok_long = ok_short = ok
        entry, exit_long, exit_short = _empty(len(data))
        entry[long_ & ok_long] = 1
        if params.allow_short:
            entry[short & ok_short] = -1
        # A sweep against an open position is the market taking the other side's liquidity.
        exit_long[short] = True
        exit_short[long_] = True
        return Signals(entry, exit_long, exit_short, stop, target)


def _confirmed_pivots(
    high: FloatArray, low: FloatArray, swing: int
) -> tuple[FloatArray, FloatArray]:
    """Swing highs/lows placed on the bar that confirms them (``swing`` bars after the pivot)."""
    n = len(high)
    ph, pl = np.full(n, np.nan), np.full(n, np.nan)
    width = 2 * swing + 1
    if n >= width:
        hw = np.lib.stride_tricks.sliding_window_view(high, width)
        lw = np.lib.stride_tricks.sliding_window_view(low, width)
        top = np.flatnonzero(hw.argmax(axis=1) == swing)
        bottom = np.flatnonzero(lw.argmin(axis=1) == swing)
        ph[top + 2 * swing] = high[top + swing]
        pl[bottom + 2 * swing] = low[bottom + swing]
    return ph, pl


def _prior(x: FloatArray, n: int, how: str) -> FloatArray:
    """Rolling max/min over the ``n`` bars before each bar (NaNs ignored)."""
    roll = pd.Series(x).rolling(n, min_periods=1)
    out = (roll.max() if how == "max" else roll.min()).shift(1)
    return out.to_numpy(dtype=np.float64)


class LiquiditySweep(SweepStrategy):
    name = "liquidity_sweep"
    version = "1.0.0"
    description = (
        "Trading range = highest confirmed swing high and lowest confirmed swing low of the "
        "last N bars (external liquidity). Fade a sweep: a wick beyond an intact range "
        "boundary that closes back inside. Stop beyond the wick; target the opposite "
        "boundary (or the midpoint)."
    )
    Params = LiquiditySweepParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "range_period": [40, 80],
        "swing": [2, 3],
        "target_frac": [0.5, 1.0],
    }

    def liquidity(self, data: PriceData, params: StrategyParams) -> LiquidityLevels:
        assert isinstance(params, LiquiditySweepParams)
        ph, pl = _confirmed_pivots(data.high, data.low, params.swing)
        buyside = _prior(ph, params.range_period, "max")
        sellside = _prior(pl, params.range_period, "min")
        max_close = _prior(data.close, params.range_period, "max")
        min_close = _prior(data.close, params.range_period, "min")
        atr = ind.atr(data.high, data.low, data.close, params.atr_period)
        with np.errstate(invalid="ignore"):
            valid = (buyside - sellside) >= params.min_range_atr * atr
            return LiquidityLevels(
                buyside, sellside, max_close <= buyside, min_close >= sellside, valid, atr
            )


class SessionSweep(SweepStrategy):
    name = "session_sweep"
    version = "1.0.0"
    description = (
        "External liquidity = the previous New York trading day's high and low. Fade a "
        "sweep of either that closes back inside; stop beyond the wick; target the other "
        "side of the previous day's range (or its midpoint). Meant for 1h/4h bars."
    )
    Params = SessionSweepParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "atr_buffer": [0.1, 0.25],
        "target_frac": [0.5, 1.0],
    }

    def liquidity(self, data: PriceData, params: StrategyParams) -> LiquidityLevels:
        assert isinstance(params, SessionSweepParams)
        n = len(data)
        days = [t.astimezone(NEW_YORK).date() for t in data.ts]
        buyside, sellside = np.full(n, np.nan), np.full(n, np.nan)
        b_ok, s_ok = np.zeros(n, dtype=np.bool_), np.zeros(n, dtype=np.bool_)
        prev_hi = prev_lo = math.nan
        day_hi = day_lo = math.nan
        max_c = min_c = math.nan  # closes so far today, before the current bar
        for i in range(n):
            if i == 0 or days[i] != days[i - 1]:
                prev_hi, prev_lo = day_hi, day_lo
                day_hi, day_lo = data.high[i], data.low[i]
                max_c = min_c = math.nan
            else:
                day_hi, day_lo = max(day_hi, data.high[i]), min(day_lo, data.low[i])
            buyside[i], sellside[i] = prev_hi, prev_lo
            b_ok[i] = not (max_c > prev_hi)  # NaN comparisons are False -> intact
            s_ok[i] = not (min_c < prev_lo)
            c = float(data.close[i])
            max_c = c if math.isnan(max_c) else max(max_c, c)
            min_c = c if math.isnan(min_c) else min(min_c, c)
        atr = ind.atr(data.high, data.low, data.close, params.atr_period)
        with np.errstate(invalid="ignore"):
            valid = (buyside - sellside) >= params.min_range_atr * atr
        return LiquidityLevels(buyside, sellside, b_ok, s_ok, valid, atr)


def _in_hours(hour: int, start: int, end: int) -> bool:
    """``start <= hour < end`` on a 24h clock, wrapping past midnight when start > end."""
    return start <= hour < end if start < end else (hour >= start or hour < end)


class SessionRangeParams(SweepParamsBase):
    range_start: int = Field(ge=0, le=23, description="session range start, New York hour")
    range_end: int = Field(ge=0, le=23, description="session range end (exclusive), NY hour")
    trade_start: int = Field(ge=0, le=23, description="sweeps traded from this NY hour")
    trade_end: int = Field(ge=0, le=23, description="... until this NY hour (exclusive)")
    min_range_atr: float = Field(default=1.0, ge=0, description="minimum range height in ATRs")

    @model_validator(mode="after")
    def _distinct(self) -> SessionRangeParams:
        if self.range_start == self.range_end or self.trade_start == self.trade_end:
            raise ValueError("a session window needs different start and end hours")
        return self


class AsiaSweepParams(SessionRangeParams):
    range_start: int = Field(default=19, ge=0, le=23)
    range_end: int = Field(default=2, ge=0, le=23)
    trade_start: int = Field(default=2, ge=0, le=23)
    trade_end: int = Field(default=11, ge=0, le=23)


class LondonSweepParams(SessionRangeParams):
    range_start: int = Field(default=2, ge=0, le=23)
    range_end: int = Field(default=7, ge=0, le=23)
    trade_start: int = Field(default=7, ge=0, le=23)
    trade_end: int = Field(default=11, ge=0, le=23)


class SessionRangeSweep(SweepStrategy):
    """External liquidity = the high/low of one trading session (e.g. Asia).

    Each day the range is built from the bars that open inside the session window
    (New York time, so daylight saving is handled). Once it is complete, sweeps of
    its high or low are traded only inside the trade window that follows (e.g.
    London and the New York morning). Intended for 1h bars.
    """

    structural_params: ClassVar[frozenset[str]] = frozenset(
        {"range_start", "range_end", "trade_start", "trade_end"}
    )

    def liquidity(self, data: PriceData, params: StrategyParams) -> LiquidityLevels:
        assert isinstance(params, SessionRangeParams)
        n = len(data)
        buyside, sellside = np.full(n, np.nan), np.full(n, np.nan)
        b_ok, s_ok = np.zeros(n, dtype=np.bool_), np.zeros(n, dtype=np.bool_)
        hi = lo = math.nan  # range being built
        rng_hi = rng_lo = math.nan  # last completed range
        done_at: datetime | None = None
        max_c = min_c = math.nan  # closes since the range completed, before this bar
        building = False
        for i in range(n):
            ny = data.ts[i].astimezone(NEW_YORK)
            in_range = _in_hours(ny.hour, params.range_start, params.range_end)
            if in_range:
                if not building:
                    hi, lo, building = data.high[i], data.low[i], True
                else:
                    hi, lo = max(hi, data.high[i]), min(lo, data.low[i])
                continue
            if building:  # the session just ended: its range is now known
                rng_hi, rng_lo, done_at, building = hi, lo, data.ts[i], False
                max_c = min_c = math.nan
            fresh = done_at is not None and data.ts[i] - done_at < timedelta(hours=20)
            if fresh and _in_hours(ny.hour, params.trade_start, params.trade_end):
                buyside[i], sellside[i] = rng_hi, rng_lo
                b_ok[i] = not (max_c > rng_hi)
                s_ok[i] = not (min_c < rng_lo)
            c = float(data.close[i])
            max_c = c if math.isnan(max_c) else max(max_c, c)
            min_c = c if math.isnan(min_c) else min(min_c, c)
        atr = ind.atr(data.high, data.low, data.close, params.atr_period)
        with np.errstate(invalid="ignore"):
            valid = (buyside - sellside) >= params.min_range_atr * atr
        return LiquidityLevels(buyside, sellside, b_ok, s_ok, valid, atr)


class AsiaSweep(SessionRangeSweep):
    name = "asia_sweep"
    version = "1.0.0"
    description = (
        "Asia range (19:00-02:00 New York) as external liquidity. During London and the New "
        "York morning (02:00-11:00), fade a sweep of the Asia high or low that closes back "
        "inside; stop beyond the wick; target the other side of the Asia range (or its "
        "midpoint). Use 1h bars."
    )
    Params = AsiaSweepParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "atr_buffer": [0.1, 0.25],
        "target_frac": [0.5, 1.0],
    }


class LondonSweep(SessionRangeSweep):
    name = "london_sweep"
    version = "1.0.0"
    description = (
        "London range (02:00-07:00 New York) as external liquidity. Around the New York open "
        "(07:00-11:00), fade a sweep of the London high or low that closes back inside; stop "
        "beyond the wick; target the other side of the London range (or its midpoint). Use "
        "1h bars."
    )
    Params = LondonSweepParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "atr_buffer": [0.1, 0.25],
        "target_frac": [0.5, 1.0],
    }


# ----------------------------------------------------------------- trend-aligned sweeps
# The video's exception: sweeps aligned with the higher-timeframe trend. Same rules and
# the same optimisation grid as the plain versions, with a fixed 50-day trend filter,
# so the two can be compared fairly.

TREND_DAYS = 50


def _trend_field() -> Any:
    return Field(default=TREND_DAYS, ge=1, description="trend filter: EMA of daily closes")


class AsiaSweepTrendParams(AsiaSweepParams):
    trend_days: int = _trend_field()


class LondonSweepTrendParams(LondonSweepParams):
    trend_days: int = _trend_field()


class SessionSweepTrendParams(SessionSweepParams):
    trend_days: int = _trend_field()


class LiquiditySweepTrendParams(LiquiditySweepParams):
    trend_days: int = _trend_field()


_TREND_NOTE = " Only trend-aligned sweeps: long in a 50-day uptrend, short in a downtrend."


class AsiaSweepTrend(AsiaSweep):
    name = "asia_sweep_trend"
    version = "1.0.0"
    description = AsiaSweep.description + _TREND_NOTE
    Params = AsiaSweepTrendParams


class LondonSweepTrend(LondonSweep):
    name = "london_sweep_trend"
    version = "1.0.0"
    description = LondonSweep.description + _TREND_NOTE
    Params = LondonSweepTrendParams


class SessionSweepTrend(SessionSweep):
    name = "session_sweep_trend"
    version = "1.0.0"
    description = SessionSweep.description + _TREND_NOTE
    Params = SessionSweepTrendParams


class LiquiditySweepTrend(LiquiditySweep):
    name = "liquidity_sweep_trend"
    version = "1.0.0"
    description = LiquiditySweep.description + _TREND_NOTE
    Params = LiquiditySweepTrendParams


# ----------------------------------------------------------------- one candle (4h)


def _is_hourly(ts: list[datetime]) -> bool:
    if len(ts) < 2:
        return False
    steps = [b - a for a, b in itertools.pairwise(ts)]
    return sum(s == timedelta(hours=1) for s in steps) * 2 >= len(steps)


class OneCandleParams(StrategyParams):
    candle_hour: int = Field(
        default=9, ge=8, le=19, description="New York start hour of the 4h candle traded"
    )
    min_manip_atr: float = Field(
        default=0.25, ge=0, description="manipulation leg beyond the open, in 1h ATRs"
    )
    target_mult: float = Field(
        default=2.0, gt=0, description="target = open + target_mult x manipulation leg"
    )
    atr_buffer: float = Field(default=0.1, ge=0, description="stop beyond the manipulation extreme")
    min_rr: float = Field(default=1.0, ge=0, description="skip entries whose target/stop is lower")


class OneCandle(Strategy):
    """The "one candle" 4h distribution model, traded on 1h bars.

    For the 4h candle opening at ``candle_hour`` New York time (default 9:00):

    * bias (Type 1, bodies not wicks): the previous 4h candle closes beyond the
      body of the one before it: above it = bullish, below = bearish, inside = no trade
    * manipulation: the candle first trades against the bias beyond its open by at
      least ``min_manip_atr`` hourly ATRs (open-to-low for a bullish candle)
    * entry: the first 1h close back across the open (the manipulation failed),
      filled at the next 1h open, while at least one hour of the candle remains
    * stop beyond the manipulation extreme (+ ATR buffer); target the open plus
      ``target_mult`` x the manipulation leg; anything still open is closed at the
      end of the 4h candle (time exit)

    Only runs on 1h bars; on other timeframes it produces no signals.
    """

    structural_params: ClassVar[frozenset[str]] = frozenset({"candle_hour"})
    name = "one_candle_4h"
    version = "1.0.0"
    description = (
        "One-candle model on the 9:00 New York 4h candle: bias from the 05:00 candle closing "
        "beyond the 01:00 candle's body; after a manipulation leg against the bias, enter on "
        "the first 1h close back across the candle's open; stop beyond the manipulation "
        "extreme, target 1x/2x the leg from the open, exit at the candle's close. 1h bars only."
    )
    Params = OneCandleParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "min_manip_atr": [0.25, 0.5],
        "target_mult": [1.0, 2.0],
    }

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, OneCandleParams)
        n = len(data)
        entry, exit_long, exit_short = _empty(n)
        stop, target = np.full(n, np.nan), np.full(n, np.nan)
        if not _is_hourly(data.ts):
            return Signals(entry, exit_long, exit_short, stop, target)
        atr = ind.atr(data.high, data.low, data.close, params.atr_period)
        ny = [t.astimezone(NEW_YORK) for t in data.ts]
        h0 = params.candle_hour
        i = 0
        while i < n:
            j = i
            while j < n and ny[j].date() == ny[i].date():
                j += 1
            by_hour = {ny[k].hour: k for k in range(i, j)}
            i = j
            prev2 = [by_hour.get(h) for h in range(h0 - 8, h0 - 4)]
            prev1 = [by_hour.get(h) for h in range(h0 - 4, h0)]
            bars = [k for k in (by_hour.get(h) for h in range(h0, h0 + 4)) if k is not None]
            if not bars or bars[0] != by_hour.get(h0):
                continue
            end = bars[-1]
            if ny[end].hour == h0 + 3 or end + 1 < n:  # the candle is over: time exit
                exit_long[end] = exit_short[end] = True
            first, last, close_prev = prev2[0], prev2[-1], prev1[-1]
            if first is None or last is None or close_prev is None:
                continue
            body_hi = max(data.open[first], data.close[last])
            body_lo = min(data.open[first], data.close[last])
            c_prev = data.close[close_prev]
            bias = 1 if c_prev > body_hi else -1 if c_prev < body_lo else 0
            if bias == 0 or (bias < 0 and not params.allow_short):
                continue
            c_open = float(data.open[bars[0]])
            extreme = c_open
            for k in bars[:-1]:  # leave at least one hour for the distribution
                if bias > 0:
                    extreme = min(extreme, float(data.low[k]))
                    leg = c_open - extreme
                    crossed = data.close[k] > c_open
                else:
                    extreme = max(extreme, float(data.high[k]))
                    leg = extreme - c_open
                    crossed = data.close[k] < c_open
                if not crossed:
                    continue
                if leg > 0 and leg >= params.min_manip_atr * atr[k]:
                    c = float(data.close[k])
                    stop_d = abs(c - extreme) + params.atr_buffer * float(atr[k])
                    target_d = (c_open + bias * params.target_mult * leg - c) * bias
                    if stop_d > 0 and target_d > 0 and target_d >= params.min_rr * stop_d:
                        entry[k], stop[k], target[k] = bias, stop_d, target_d
                break  # one decision per candle: the first close back across the open
        return Signals(entry, exit_long, exit_short, stop, target)


STRATEGIES: dict[str, type[Strategy]] = {
    s.name: s
    for s in (
        MaCrossoverAtr,
        RsiMeanReversion,
        DonchianBreakout,
        TrendPullback,
        MacdTrend,
        BollingerReversion,
        LiquiditySweep,
        SessionSweep,
        AsiaSweep,
        LondonSweep,
        AsiaSweepTrend,
        LondonSweepTrend,
        SessionSweepTrend,
        LiquiditySweepTrend,
        OneCandle,
    )
}


# ----------------------------------------------------------------- 4h candle range


class CandleRangeParams(StrategyParams):
    atr_buffer: float = Field(
        default=0.1, ge=0, description="stop beyond the sweep wick, in 4h ATRs"
    )
    reward_r: float = Field(default=2.0, gt=0, description="target = reward_r x the risk")


class CandleRangeSweep(Strategy):
    """4h candle range sweep with a fixed-R bracket (A-142).

    Candle 1 sets the range. Candle 2 sweeps one side (wick beyond candle 1's low
    or high) and closes back inside candle 1's range; sweeping both sides is no
    setup. Enter at candle 3's open against the sweep (low swept: long), stop
    ``atr_buffer`` 4h ATRs beyond candle 2's wick, target ``reward_r`` x the risk.
    Only the stop or the target ends a trade. 4h candles are built from the bars
    given (4h itself, or 1h/15m/5m, which settle stop/target hits in the right order).
    """

    name = "candle_range_4h"
    version = "1.0.0"
    description = (
        "4h candle range sweep: the 2nd 4h candle wicks beyond the 1st candle's low (high) "
        "and closes back inside its range; buy (sell) the 3rd candle's open; stop just "
        "beyond the 2nd candle's wick; target 2R; only stop or target exits."
    )
    Params = CandleRangeParams
    grid: ClassVar[dict[str, list[Any]]] = {"atr_buffer": [0.1]}
    structural_params: ClassVar[frozenset[str]] = frozenset({"reward_r"})
    reverse_on_opposite: ClassVar[bool] = False

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, CandleRangeParams)
        n = len(data)
        entry, exit_long, exit_short = _empty(n)
        stop, target = np.full(n, np.nan), np.full(n, np.nan)
        if n < 3:
            return Signals(entry, exit_long, exit_short, stop, target)
        secs = np.diff(np.array([t.timestamp() for t in data.ts]))
        values, counts = np.unique(secs, return_counts=True)
        step = timedelta(seconds=float(values[counts.argmax()]))
        if step > timedelta(hours=4):
            return Signals(entry, exit_long, exit_short, stop, target)
        h4 = ict.higher_timeframe(
            data.ts, data.open, data.high, data.low, data.close, step, Timeframe.H4
        )
        atr4 = ind.atr(h4.high, h4.low, h4.close, params.atr_period)
        m = len(h4.ts)
        # the LTF bar at whose close each 4h candle is complete
        done_at = np.searchsorted(h4.closed, np.arange(m + 1), side="left")
        for k in range(1, m):
            i = int(done_at[k])
            if i >= n or done_at[k + 1] == i or h4.current[i] != k:
                continue  # not complete yet, or a data gap merged candles
            lo_a, hi_a = h4.low[k - 1], h4.high[k - 1]
            lo_b, hi_b, c_b = h4.low[k], h4.high[k], h4.close[k]
            swept_low, swept_high = lo_b < lo_a, hi_b > hi_a
            if swept_low == swept_high or not lo_a < c_b < hi_a:
                continue
            d = 1 if swept_low else -1
            if (d < 0 and not params.allow_short) or not np.isfinite(atr4[k]):
                continue
            stop_d = (c_b - lo_b if d > 0 else hi_b - c_b) + params.atr_buffer * atr4[k]
            if stop_d > 0:
                entry[i], stop[i], target[i] = d, stop_d, params.reward_r * stop_d
        return Signals(entry, exit_long, exit_short, stop, target)


STRATEGIES[CandleRangeSweep.name] = CandleRangeSweep

# Strategies defined in other modules register themselves on import (they build on the
# base classes above); importing them here keeps every strategy in one registry.
from app.agents.strategy import one_candle_ict, prev_day_break  # noqa: E402, F401


def get_strategy(name: str) -> Strategy:
    if name not in STRATEGIES:
        raise KeyError(f"unknown strategy {name!r}; available: {sorted(STRATEGIES)}")
    return STRATEGIES[name]()
