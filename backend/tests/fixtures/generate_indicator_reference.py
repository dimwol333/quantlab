"""Generate ``indicator_reference.json`` with TA-Lib.

TA-Lib is NOT a project dependency. It is used once, offline, to produce
independent reference values that the indicator unit tests compare against.

    python3.12 -m venv /tmp/talib && /tmp/talib/bin/pip install TA-Lib numpy
    /tmp/talib/bin/python tests/fixtures/generate_indicator_reference.py

Generated with TA-Lib 0.8.3 (Python wrapper), numpy 2.5.5.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import talib

N = 500
rng = np.random.default_rng(20240101)
steps = rng.normal(0, 1.0, N)
close = 100 + np.cumsum(steps)
open_ = np.concatenate([[close[0] - 0.3], close[:-1] + rng.normal(0, 0.2, N - 1)])
spread = np.abs(rng.normal(0, 0.8, N)) + 0.05
high = np.maximum(open_, close) + spread
low = np.minimum(open_, close) - np.abs(rng.normal(0, 0.8, N)) - 0.05
volume = rng.integers(1_000, 10_000, N).astype(float)


# Round inputs first so the stored inputs reproduce the stored outputs exactly.
open_, high, low, close, volume = (np.round(a, 10) for a in (open_, high, low, close, volume))


def clean(arr: np.ndarray) -> list[float | None]:
    return [None if math.isnan(v) else round(float(v), 10) for v in arr]


macd, macd_signal, macd_hist = talib.MACD(close, 12, 26, 9)
upper, middle, lower = talib.BBANDS(close, 20, 2.0, 2.0, 0)
out = {
    "source": f"TA-Lib {talib.__version__}",
    "input": {
        "open": clean(open_),
        "high": clean(high),
        "low": clean(low),
        "close": clean(close),
        "volume": clean(volume),
    },
    "sma_20": clean(talib.SMA(close, 20)),
    "ema_20": clean(talib.EMA(close, 20)),
    "rsi_14": clean(talib.RSI(close, 14)),
    "atr_14": clean(talib.ATR(high, low, close, 14)),
    "adx_14": clean(talib.ADX(high, low, close, 14)),
    "plus_di_14": clean(talib.PLUS_DI(high, low, close, 14)),
    "minus_di_14": clean(talib.MINUS_DI(high, low, close, 14)),
    "bb_upper": clean(upper),
    "bb_middle": clean(middle),
    "bb_lower": clean(lower),
    "macd": clean(macd),
    "macd_signal": clean(macd_signal),
    "macd_hist": clean(macd_hist),
}
Path(__file__).with_name("indicator_reference.json").write_text(json.dumps(out))
print("wrote", len(out) - 2, "series of", N)
