"""Technical indicators (NumPy). Outputs align with inputs; warm-up values are NaN.

Conventions follow TA-Lib, which the unit tests use as the reference:

* EMA is seeded with the SMA of its first ``n`` values, then
  ``alpha = 2 / (n + 1)``.
* RSI, ATR and ADX use Wilder smoothing (``alpha = 1 / n``) seeded with a
  simple average.
* The ATR true range is undefined on the first bar (no previous close).
* Bollinger Bands use the population standard deviation (``ddof = 0``).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]


def _nan(n: int) -> FloatArray:
    return np.full(n, np.nan, dtype=np.float64)


def _first_valid(x: FloatArray) -> int:
    idx = np.flatnonzero(~np.isnan(x))
    return int(idx[0]) if idx.size else len(x)


def sma(x: FloatArray, n: int) -> FloatArray:
    out = _nan(len(x))
    if len(x) < n:
        return out
    csum = np.cumsum(np.insert(x, 0, 0.0))
    out[n - 1 :] = (csum[n:] - csum[:-n]) / n
    return out


def ema(x: FloatArray, n: int) -> FloatArray:
    """EMA seeded with the SMA of the first ``n`` valid values (leading NaNs skipped)."""
    out = _nan(len(x))
    start = _first_valid(x)
    if len(x) - start < n:
        return out
    alpha = 2.0 / (n + 1.0)
    seed_idx = start + n - 1
    out[seed_idx] = float(np.mean(x[start : seed_idx + 1]))
    for i in range(seed_idx + 1, len(x)):
        out[i] = alpha * x[i] + (1.0 - alpha) * out[i - 1]
    return out


def _wilder(values: FloatArray, n: int, first: int) -> FloatArray:
    """Wilder average of ``values[first:]`` seeded with the mean of its first ``n``."""
    out = _nan(len(values))
    if len(values) - first < n:
        return out
    seed = first + n - 1
    out[seed] = float(np.mean(values[first : seed + 1]))
    for i in range(seed + 1, len(values)):
        out[i] = (out[i - 1] * (n - 1) + values[i]) / n
    return out


def rsi(close: FloatArray, n: int = 14) -> FloatArray:
    out = _nan(len(close))
    if len(close) <= n:
        return out
    delta = np.diff(close, prepend=np.nan)
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    avg_gain = _wilder(gain, n, 1)
    avg_loss = _wilder(loss, n, 1)
    valid = ~np.isnan(avg_gain)
    g, lo = avg_gain[valid], avg_loss[valid]
    total = g + lo
    with np.errstate(divide="ignore", invalid="ignore"):
        values = np.where(total > 0, 100.0 * g / total, 50.0)
    out[valid] = values
    return out


def true_range(high: FloatArray, low: FloatArray, close: FloatArray) -> FloatArray:
    tr = _nan(len(close))
    if len(close) < 2:
        return tr
    prev = close[:-1]
    tr[1:] = np.maximum.reduce(
        [high[1:] - low[1:], np.abs(high[1:] - prev), np.abs(low[1:] - prev)]
    )
    return tr


def atr(high: FloatArray, low: FloatArray, close: FloatArray, n: int = 14) -> FloatArray:
    return _wilder(true_range(high, low, close), n, 1)


@dataclass(frozen=True, slots=True)
class Bollinger:
    middle: FloatArray
    upper: FloatArray
    lower: FloatArray


def bollinger(close: FloatArray, n: int = 20, k: float = 2.0) -> Bollinger:
    mid = sma(close, n)
    std = _nan(len(close))
    if len(close) >= n:
        windows = np.lib.stride_tricks.sliding_window_view(close, n)
        std[n - 1 :] = windows.std(axis=1, ddof=0)
    return Bollinger(middle=mid, upper=mid + k * std, lower=mid - k * std)


@dataclass(frozen=True, slots=True)
class Macd:
    macd: FloatArray
    signal: FloatArray
    histogram: FloatArray


def macd(close: FloatArray, fast: int = 12, slow: int = 26, signal: int = 9) -> Macd:
    """MACD with TA-Lib alignment: both EMAs start on bar ``slow - 1``.

    The fast EMA is seeded with the mean of the ``fast`` closes ending on that bar.
    """
    slow_ema = ema(close, slow)
    fast_ema = _nan(len(close))
    offset = slow - fast
    if len(close) >= slow:
        fast_ema[offset:] = ema(close[offset:], fast)
    line = fast_ema - slow_ema
    sig = ema(line, signal)
    return Macd(macd=line, signal=sig, histogram=line - sig)


@dataclass(frozen=True, slots=True)
class Adx:
    adx: FloatArray
    plus_di: FloatArray
    minus_di: FloatArray


def _wilder_sum(values: FloatArray, n: int, first: int) -> FloatArray:
    """Wilder running sum, TA-Lib seeding.

    The sum of the first ``n - 1`` values seeds it, then
    ``S_t = S_{t-1} - S_{t-1} / n + v_t``. The first output is at ``first + n - 1``.
    """
    out = _nan(len(values))
    if len(values) - first < n:
        return out
    running = float(np.sum(values[first : first + n - 1]))
    for i in range(first + n - 1, len(values)):
        running = running - running / n + values[i]
        out[i] = running
    return out


def adx(high: FloatArray, low: FloatArray, close: FloatArray, n: int = 14) -> Adx:
    """Wilder's ADX. The first ADX is the mean of the first ``n`` DX values."""
    length = len(close)
    up = np.diff(high, prepend=np.nan)
    down = -np.diff(low, prepend=np.nan)
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    plus_dm[0] = minus_dm[0] = np.nan
    tr = true_range(high, low, close)
    s_tr = _wilder_sum(tr, n, 1)
    s_plus = _wilder_sum(plus_dm, n, 1)
    s_minus = _wilder_sum(minus_dm, n, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        plus_di = np.where(s_tr > 0, 100.0 * s_plus / s_tr, 0.0)
        minus_di = np.where(s_tr > 0, 100.0 * s_minus / s_tr, 0.0)
        di_sum = plus_di + minus_di
        dx = np.where(di_sum > 0, 100.0 * np.abs(plus_di - minus_di) / di_sum, 0.0)
    invalid = np.isnan(s_tr)
    plus_di[invalid] = minus_di[invalid] = dx[invalid] = np.nan
    adx_line = _wilder(dx, n, n) if length >= 2 * n else _nan(length)
    return Adx(adx=adx_line, plus_di=plus_di, minus_di=minus_di)


def vwap_session(
    high: FloatArray,
    low: FloatArray,
    close: FloatArray,
    volume: FloatArray,
    session_keys: list[object],
) -> FloatArray:
    """Session-anchored VWAP of the typical price, reset when the session key changes."""
    out = _nan(len(close))
    typical = (high + low + close) / 3.0
    pv_sum = vol_sum = 0.0
    previous: object = None
    for i, key in enumerate(session_keys):
        if key != previous:
            pv_sum = vol_sum = 0.0
            previous = key
        if np.isnan(volume[i]):
            continue
        pv_sum += typical[i] * volume[i]
        vol_sum += volume[i]
        out[i] = pv_sum / vol_sum if vol_sum > 0 else np.nan
    return out


def vwap_rolling(
    high: FloatArray, low: FloatArray, close: FloatArray, volume: FloatArray, n: int
) -> FloatArray:
    """Rolling ``n``-bar VWAP of the typical price (used for daily bars)."""
    typical = (high + low + close) / 3.0
    pv = sma(typical * volume, n)
    v = sma(volume, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(v > 0, pv / v, np.nan)


def percentile_rank(values: FloatArray, lookback: int) -> float:
    """Share of the last ``lookback`` valid values that are <= the latest value."""
    valid = values[~np.isnan(values)]
    if valid.size == 0:
        return float("nan")
    window = valid[-lookback:]
    return float(np.mean(window <= window[-1]))
