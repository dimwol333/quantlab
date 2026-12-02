"""Price-action analysis: swings, market structure, support/resistance, regimes.

All functions are pure and use only bars up to the last index (no lookahead):
a swing at bar ``i`` is confirmed only when ``k`` bars after it exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import numpy as np

from app.agents.technical.indicators import FloatArray


class SwingKind(StrEnum):
    HIGH = "HIGH"
    LOW = "LOW"


@dataclass(frozen=True, slots=True)
class Swing:
    index: int
    price: float
    kind: SwingKind


def find_swings(high: FloatArray, low: FloatArray, k: int) -> list[Swing]:
    """Fractal swings: strictly above the ``k`` bars before, >= the ``k`` bars after."""
    swings: list[Swing] = []
    for i in range(k, len(high) - k):
        if high[i] > np.max(high[i - k : i]) and high[i] >= np.max(high[i + 1 : i + k + 1]):
            swings.append(Swing(i, float(high[i]), SwingKind.HIGH))
        if low[i] < np.min(low[i - k : i]) and low[i] <= np.min(low[i + 1 : i + k + 1]):
            swings.append(Swing(i, float(low[i]), SwingKind.LOW))
    return swings


class StructureLabel(StrEnum):
    BULLISH = "BULLISH"  # higher high + higher low
    BEARISH = "BEARISH"  # lower high + lower low
    MIXED = "MIXED"
    INSUFFICIENT = "INSUFFICIENT"


@dataclass(frozen=True, slots=True)
class Structure:
    label: StructureLabel
    high_pattern: str | None  # "HH" | "LH" | "EH"
    low_pattern: str | None  # "HL" | "LL" | "EL"
    last_high: Swing | None
    prev_high: Swing | None
    last_low: Swing | None
    prev_low: Swing | None


def market_structure(swings: list[Swing]) -> Structure:
    highs = [s for s in swings if s.kind is SwingKind.HIGH]
    lows = [s for s in swings if s.kind is SwingKind.LOW]
    last_h = highs[-1] if highs else None
    prev_h = highs[-2] if len(highs) > 1 else None
    last_l = lows[-1] if lows else None
    prev_l = lows[-2] if len(lows) > 1 else None
    if last_h is None or prev_h is None or last_l is None or prev_l is None:
        return Structure(StructureLabel.INSUFFICIENT, None, None, last_h, prev_h, last_l, prev_l)

    def cmp(a: float, b: float, up: str, down: str, eq: str) -> str:
        return up if a > b else down if a < b else eq

    hp = cmp(last_h.price, prev_h.price, "HH", "LH", "EH")
    lp = cmp(last_l.price, prev_l.price, "HL", "LL", "EL")
    if hp == "HH" and lp == "HL":
        label = StructureLabel.BULLISH
    elif hp == "LH" and lp == "LL":
        label = StructureLabel.BEARISH
    else:
        label = StructureLabel.MIXED
    return Structure(label, hp, lp, last_h, prev_h, last_l, prev_l)


@dataclass(frozen=True, slots=True)
class Level:
    price: float
    touches: int
    last_index: int
    strength: float  # 0..1, relative to the strongest level found


def support_resistance(
    swings: list[Swing],
    last_index: int,
    tolerance: float,
    half_life_bars: float,
) -> list[Level]:
    """Cluster swing prices that lie within ``tolerance`` of the cluster's first price.

    Score = touches x 0.5 ** (age / half_life), where age = bars since the last touch.
    Strength = score / max score. Returned sorted by strength (desc), then price.
    """
    if not swings or tolerance <= 0:
        return []
    points = sorted(swings, key=lambda s: (s.price, s.index))
    clusters: list[list[Swing]] = [[points[0]]]
    for sw in points[1:]:
        if sw.price - clusters[-1][0].price <= tolerance:
            clusters[-1].append(sw)
        else:
            clusters.append([sw])
    raw: list[tuple[float, int, int, float]] = []
    for cl in clusters:
        last = max(s.index for s in cl)
        score = len(cl) * 0.5 ** ((last_index - last) / half_life_bars)
        raw.append((float(np.mean([s.price for s in cl])), len(cl), last, score))
    top = max(r[3] for r in raw)
    levels = [Level(p, t, i, sc / top) for p, t, i, sc in raw]
    return sorted(levels, key=lambda lv: (-lv.strength, lv.price))


class VolatilityRegime(StrEnum):
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"


def volatility_regime(percentile: float, low: float, high: float) -> VolatilityRegime:
    if percentile < low:
        return VolatilityRegime.LOW
    if percentile > high:
        return VolatilityRegime.HIGH
    return VolatilityRegime.NORMAL


class Trend(StrEnum):
    UPTREND = "UPTREND"
    DOWNTREND = "DOWNTREND"
    RANGE = "RANGE"  # ADX below the trend threshold
    MIXED = "MIXED"  # trending ADX but moving averages not aligned


@dataclass(frozen=True, slots=True)
class TrendResult:
    trend: Trend
    bull_alignment: int  # 0..3: close>fast, fast>mid, mid>slow
    bear_alignment: int


def classify_trend(
    close: float, fast: float, mid: float, slow: float, adx_value: float, adx_threshold: float
) -> TrendResult:
    bull = int(close > fast) + int(fast > mid) + int(mid > slow)
    bear = int(close < fast) + int(fast < mid) + int(mid < slow)
    if adx_value < adx_threshold:
        trend = Trend.RANGE
    elif bull == 3:
        trend = Trend.UPTREND
    elif bear == 3:
        trend = Trend.DOWNTREND
    else:
        trend = Trend.MIXED
    return TrendResult(trend, bull, bear)


def trend_regime_series(adx_line: FloatArray, threshold: float) -> list[str | None]:
    """Per-bar TREND/RANGE regime (used by Agent 5 regime splits)."""
    return [None if np.isnan(v) else ("TREND" if v >= threshold else "RANGE") for v in adx_line]


def volatility_regime_series(
    atr_pct: FloatArray, lookback: int, low: float, high: float
) -> list[str | None]:
    """Per-bar volatility regime using only data up to each bar (expanding, capped window)."""
    out: list[str | None] = []
    history: list[float] = []
    for v in atr_pct:
        if np.isnan(v):
            out.append(None)
            continue
        history.append(float(v))
        window = history[-lookback:]
        pct = sum(1 for w in window if w <= v) / len(window)
        out.append(volatility_regime(pct, low, high).value)
    return out
