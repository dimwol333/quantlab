"""ICT price-action concepts as precise, causal (no look-ahead) definitions.

Every structure records the bar index at which it becomes *known* (``formed``)
and, where relevant, the bar at which it is *invalidated*. A consumer at bar
``t`` may only use structures with ``formed <= t`` and must treat a structure
as still valid only while ``invalidated is None or invalidated > t``.

Definitions (see ASSUMPTIONS.md A-138):

* FVG: three candles k-2, k-1, k. Bullish if high[k-2] < low[k]; the gap
  (high[k-2], low[k]) is support. Bearish if low[k-2] > high[k]. Known at the
  close of k. Gaps smaller than ``min_size_atr`` x ATR are ignored.
* Inverse FVG (IFVG): an FVG that a candle *body closes through* (close below a
  bullish gap's bottom / above a bearish gap's top) flips polarity at that bar.
* Swing high/low: bar j whose high is the highest of j-n..j+n (first of ties),
  known at bar j+n.
* Break of structure (BOS): a close above the most recent unbroken confirmed
  swing high (bullish) or below the most recent unbroken swing low (bearish).
* Order block: for a bullish BOS, the last down-close candle between the most
  recent confirmed swing low and the break; its high-low range is the zone,
  known at the break. Bearish mirrors it.
* Breaker block: an order block that a body closes through flips polarity.
* Equal highs/lows: two confirmed swing highs (lows) within ``tol_atr`` x ATR
  of each other, no more than ``lookback`` bars apart: a liquidity pool at the
  extreme of the two, known when the second swing is confirmed.
* CISD: bullish when a candle closes above the open of the first candle of the
  most recent run of consecutive down-close candles (the leg that delivered
  price lower); bearish mirrors it.
* SMT divergence: bullish at bar t when the primary market's low takes out its
  lowest low of the previous ``lookback`` bars but the companion's low does not;
  bearish mirrors it with highs.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from app.agents.technical.indicators import FloatArray
from app.core.enums import AssetClass, FxDailyAlignment, Timeframe
from app.core.market_calendar import bar_end_time, expected_bar_starts

BoolArray = NDArray[np.bool_]


@dataclass(frozen=True, slots=True)
class Zone:
    kind: str  # FVG | IFVG | OB | BREAKER
    direction: int  # +1 support (bullish), -1 resistance (bearish)
    bottom: float
    top: float
    formed: int
    invalidated: int | None = None

    def active(self, t: int) -> bool:
        return self.formed <= t and (self.invalidated is None or self.invalidated > t)

    def overlaps(self, low: float, high: float) -> bool:
        return low <= self.top and high >= self.bottom


def _first_after(mask: BoolArray, start: int) -> int | None:
    """First index >= start where mask is True."""
    if start >= len(mask):
        return None
    hits = np.flatnonzero(mask[start:])
    return int(start + hits[0]) if len(hits) else None


def _broken(z: Zone, close: FloatArray) -> int | None:
    """Bar at which a body closes through the far side of the zone."""
    mask = close < z.bottom if z.direction > 0 else close > z.top
    return _first_after(mask, z.formed + 1)


def _flip(zones: list[Zone], kind: str) -> list[Zone]:
    return [
        Zone(kind, -z.direction, z.bottom, z.top, z.invalidated)
        for z in zones
        if z.invalidated is not None
    ]


def fvgs(
    high: FloatArray, low: FloatArray, close: FloatArray, atr: FloatArray, min_size_atr: float
) -> list[Zone]:
    """Fair value gaps, each with the bar at which a body closed through it."""
    out: list[Zone] = []
    with np.errstate(invalid="ignore"):
        for k in range(2, len(close)):
            floor = min_size_atr * atr[k] if np.isfinite(atr[k]) else np.inf
            if high[k - 2] < low[k] and low[k] - high[k - 2] >= floor:
                z = Zone("FVG", 1, float(high[k - 2]), float(low[k]), k)
            elif low[k - 2] > high[k] and low[k - 2] - high[k] >= floor:
                z = Zone("FVG", -1, float(high[k]), float(low[k - 2]), k)
            else:
                continue
            out.append(replace(z, invalidated=_broken(z, close)))
    return out


def inverse_fvgs(gaps: list[Zone], close: FloatArray) -> list[Zone]:
    """IFVGs: broken FVGs with flipped polarity, themselves invalidated by the next break."""
    flipped = _flip(gaps, "IFVG")
    return [replace(z, invalidated=_broken(z, close)) for z in flipped]


def swing_points(
    high: FloatArray, low: FloatArray, n: int
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """(pivot index, known-at index) for swing highs and swing lows."""
    highs: list[tuple[int, int]] = []
    lows: list[tuple[int, int]] = []
    width = 2 * n + 1
    if len(high) >= width:
        hw = np.lib.stride_tricks.sliding_window_view(high, width)
        lw = np.lib.stride_tricks.sliding_window_view(low, width)
        highs = [(int(j) + n, int(j) + 2 * n) for j in np.flatnonzero(hw.argmax(axis=1) == n)]
        lows = [(int(j) + n, int(j) + 2 * n) for j in np.flatnonzero(lw.argmin(axis=1) == n)]
    return highs, lows


def order_blocks(
    open_: FloatArray, high: FloatArray, low: FloatArray, close: FloatArray, swing: int
) -> list[Zone]:
    """Order blocks formed at each break of structure, with their break (breaker) bar."""
    highs, lows = swing_points(high, low, swing)
    known_h = {k: j for j, k in highs}
    known_l = {k: j for j, k in lows}
    out: list[Zone] = []
    last_h = last_l = None  # (pivot index, level) of the latest unbroken swing
    last_low_pivot = last_high_pivot = None  # latest confirmed pivots (for the OB search)
    for t in range(len(close)):
        if t in known_h:
            j = known_h[t]
            last_h, last_high_pivot = (j, float(high[j])), j
        if t in known_l:
            j = known_l[t]
            last_l, last_low_pivot = (j, float(low[j])), j
        if last_h is not None and close[t] > last_h[1]:
            start = last_low_pivot if last_low_pivot is not None else last_h[0]
            downs = [i for i in range(start, t) if close[i] < open_[i]]
            if downs:
                i = downs[-1]
                z = Zone("OB", 1, float(low[i]), float(high[i]), t)
                out.append(replace(z, invalidated=_broken(z, close)))
            last_h = None
        if last_l is not None and close[t] < last_l[1]:
            start = last_high_pivot if last_high_pivot is not None else last_l[0]
            ups = [i for i in range(start, t) if close[i] > open_[i]]
            if ups:
                i = ups[-1]
                z = Zone("OB", -1, float(low[i]), float(high[i]), t)
                out.append(replace(z, invalidated=_broken(z, close)))
            last_l = None
    return out


def breaker_blocks(obs: list[Zone], close: FloatArray) -> list[Zone]:
    """Breakers: broken order blocks with flipped polarity."""
    return [replace(z, invalidated=_broken(z, close)) for z in _flip(obs, "BREAKER")]


@dataclass(frozen=True, slots=True)
class Pool:
    direction: int  # +1 equal highs (buyside liquidity above), -1 equal lows (sellside below)
    level: float
    formed: int


def equal_levels(
    high: FloatArray, low: FloatArray, atr: FloatArray, swing: int, tol_atr: float, lookback: int
) -> list[Pool]:
    highs, lows = swing_points(high, low, swing)
    out: list[Pool] = []
    for pivots, series, d in ((highs, high, 1), (lows, low, -1)):
        for a in range(len(pivots)):
            for b in range(a + 1, len(pivots)):
                (ja, _), (jb, kb) = pivots[a], pivots[b]
                if jb - ja > lookback:
                    break
                tol = tol_atr * atr[kb]
                if np.isfinite(tol) and abs(series[ja] - series[jb]) <= tol:
                    lvl = max(series[ja], series[jb]) if d > 0 else min(series[ja], series[jb])
                    out.append(Pool(d, float(lvl), kb))
    return out


def cisd(open_: FloatArray, close: FloatArray) -> tuple[BoolArray, BoolArray]:
    """Bars that make a bullish / bearish change in state of delivery."""
    n = len(close)
    bull, bear = np.zeros(n, dtype=np.bool_), np.zeros(n, dtype=np.bool_)
    down_open = up_open = np.nan  # open of the first candle of the latest down / up run
    for t in range(n):
        if close[t] > down_open:
            bull[t] = True
            down_open = np.nan
        if close[t] < up_open:
            bear[t] = True
            up_open = np.nan
        if close[t] < open_[t]:
            if t == 0 or not close[t - 1] < open_[t - 1]:
                down_open = float(open_[t])
        elif close[t] > open_[t] and (t == 0 or not close[t - 1] > open_[t - 1]):
            up_open = float(open_[t])
    return bull, bear


def smt(
    low: FloatArray,
    high: FloatArray,
    comp_low: FloatArray,
    comp_high: FloatArray,
    lookback: int,
) -> tuple[BoolArray, BoolArray]:
    """Bullish / bearish SMT divergence per bar (NaN companion values never confirm)."""
    prev_low = pd.Series(low).rolling(lookback, min_periods=lookback).min().shift(1).to_numpy()
    prev_high = pd.Series(high).rolling(lookback, min_periods=lookback).max().shift(1).to_numpy()
    c_low = pd.Series(comp_low).rolling(lookback, min_periods=lookback).min().shift(1).to_numpy()
    c_high = pd.Series(comp_high).rolling(lookback, min_periods=lookback).max().shift(1).to_numpy()
    with np.errstate(invalid="ignore"):
        bull = (low < prev_low) & (comp_low >= c_low)
        bear = (high > prev_high) & (comp_high <= c_high)
    return bull, bear


# ----------------------------------------------------------------- higher-timeframe view


@dataclass(frozen=True, slots=True)
class HigherTimeframe:
    """HTF candles built from LTF bars, and which of them each LTF bar may see.

    ``closed[i]``: index of the last HTF candle complete at the close of LTF bar i
    (-1 if none). ``current[i]``: the HTF candle LTF bar i belongs to.
    """

    ts: list[datetime]
    open: FloatArray
    high: FloatArray
    low: FloatArray
    close: FloatArray
    closed: NDArray[np.int64]
    current: NDArray[np.int64]


def higher_timeframe(
    ts: list[datetime],
    open_: FloatArray,
    high: FloatArray,
    low: FloatArray,
    close: FloatArray,
    ltf_step: timedelta,
    timeframe: Timeframe,
) -> HigherTimeframe:
    """Aggregate FX LTF bars into ``timeframe`` candles (New York 17:00 alignment)."""
    starts = expected_bar_starts(
        AssetClass.FX, timeframe, ts[0] - timedelta(days=4), ts[-1], FxDailyAlignment.NY17
    )
    ends = [bar_end_time(AssetClass.FX, timeframe, s, FxDailyAlignment.NY17) for s in starts]
    s_ns = pd.DatetimeIndex(starts).as_unit("ns").asi8
    e_ns = pd.DatetimeIndex(ends).as_unit("ns").asi8
    t_ns = pd.DatetimeIndex(ts).as_unit("ns").asi8
    bucket = np.searchsorted(s_ns, t_ns, side="right") - 1
    frame = pd.DataFrame({"b": bucket, "o": open_, "h": high, "l": low, "c": close})
    g = frame.groupby("b", sort=True)
    keys = g.size().index.to_numpy()
    htf_o = g["o"].first().to_numpy(np.float64)
    htf_h = g["h"].max().to_numpy(np.float64)
    htf_l = g["l"].min().to_numpy(np.float64)
    htf_c = g["c"].last().to_numpy(np.float64)
    position = {int(k): i for i, k in enumerate(keys)}
    current = np.array([position[int(b)] for b in bucket], dtype=np.int64)
    # an HTF candle is complete once an LTF bar ends at or after its end
    ltf_end = t_ns + pd.Timedelta(ltf_step).value
    htf_end = e_ns[keys]
    closed = np.searchsorted(htf_end, ltf_end, side="right") - 1
    return HigherTimeframe(
        [pd.Timestamp(s_ns[k], tz="UTC").to_pydatetime() for k in keys],
        htf_o,
        htf_h,
        htf_l,
        htf_c,
        closed.astype(np.int64),
        current,
    )
