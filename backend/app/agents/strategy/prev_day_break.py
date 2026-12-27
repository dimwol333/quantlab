"""Previous-day high/low break and retest on 30-minute candles (A-146).

The levels are the high and low of the previous trading day (17:00 New York to
17:00). Once two 30-minute candles in a row close above yesterday's high, wait for
price to come back to it and buy; below yesterday's low, wait for the pullback and
sell. Only the first retest after the first such break of the day counts, one per side.

* ``entry = "touch"``: enter as soon as a bar trades back to the level;
* ``entry = "close"``: also wait for the retesting 30-minute candle to close beyond
  the level again.
* ``stop``: "mid" = the middle of yesterday's range, "range25" = a quarter of that
  range from the level, "atr2" = 2 ATRs from the entry (30-minute candles),
  "candles" = ``atr_buffer`` ATRs beyond the breakout candles.

The target is 2 x the risk (1:2), measured from the actual entry price. Only the stop
or the target ends a trade. 30-minute candles are built from 5m or 15m
bars; on slower bars there are no signals. The engine enters at the open of the bar
after the signal, so a "touch" entry fills close to the level, not exactly on it.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, ClassVar, Literal

import numpy as np
from pydantic import Field

from app.agents.strategy import ict
from app.agents.strategy.strategies import (
    STRATEGIES,
    PriceData,
    Signals,
    Strategy,
    StrategyParams,
    _empty,
)
from app.agents.technical import indicators as ind
from app.core.enums import Timeframe

CANDLE = 1800  # seconds
MAX_DAY_GAP = timedelta(days=4)  # yesterday may be Friday (or before a holiday), not last month


class PrevDayBreakParams(StrategyParams):
    entry: Literal["touch", "close"] = "touch"
    stop: Literal["mid", "range25", "atr2", "candles"] = "mid"
    reward_r: float = Field(default=2.0, gt=0, description="target = reward_r x the risk")
    window: int = Field(
        default=48, ge=1, description="30m candles in which the retest may come (1 = the next)"
    )
    atr_buffer: float = Field(default=0.25, ge=0, description='for stop = "candles"')


class PrevDayBreak(Strategy):
    name = "prev_day_break_retest"
    version = "1.1.0"
    description = (
        "Two 30m candles in a row close beyond yesterday's high (low): buy (sell) when price "
        "comes back to that level; target 1:2 from the entry; only stop or target exits. "
        "Needs 5m or 15m bars."
    )
    Params = PrevDayBreakParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "entry": ["touch", "close"],
        "stop": ["mid", "atr2", "candles"],
        "reward_r": [2.0],
    }
    structural_params: ClassVar[frozenset[str]] = frozenset({"reward_r", "window"})
    reverse_on_opposite: ClassVar[bool] = False

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, PrevDayBreakParams)
        n = len(data)
        entry, exit_long, exit_short = _empty(n)
        stop, target = np.full(n, np.nan), np.full(n, np.nan)
        out = Signals(entry, exit_long, exit_short, stop, target)
        if n < 3:
            return out
        secs = np.array([t.timestamp() for t in data.ts])
        values, counts = np.unique(np.diff(secs), return_counts=True)
        step = float(values[counts.argmax()])
        if step > CANDLE / 2:
            return out

        d1 = ict.higher_timeframe(
            data.ts,
            data.open,
            data.high,
            data.low,
            data.close,
            timedelta(seconds=step),
            Timeframe.D1,
        )
        half = (secs // CANDLE).astype(np.int64)
        first = np.r_[0, np.flatnonzero(np.diff(half)) + 1]
        candle = np.cumsum(np.r_[0, np.diff(half) != 0])
        c_high = np.maximum.reduceat(data.high, first)
        c_low = np.minimum.reduceat(data.low, first)
        c_close = data.close[np.r_[first[1:], n] - 1]
        atr = ind.atr(c_high, c_low, c_close, params.atr_period)
        ends_candle = secs + step >= (half + 1) * CANDLE  # known at this bar's close

        for d in (1, -1) if params.allow_short else (1,):
            day = -1
            level = mid = quarter = np.nan
            run, armed, used, touched = 0, -1, False, False
            for i in range(n):
                k = int(d1.current[i])
                if k != day:
                    day, run, armed, used, touched = k, 0, -1, False, False
                    # the first daily candle may be cut short by the start of the data
                    ok = k >= 2 and d1.ts[k] - d1.ts[k - 1] <= MAX_DAY_GAP
                    hi, lo = (d1.high[k - 1], d1.low[k - 1]) if ok else (np.nan, np.nan)
                    level, mid, quarter = (hi if d > 0 else lo), (hi + lo) / 2, (hi - lo) / 4
                if used or np.isnan(level):
                    continue
                c = int(candle[i])
                if armed >= 0:
                    if c - armed > params.window:
                        used = True
                        continue
                    touched |= bool(data.low[i] <= level if d > 0 else data.high[i] >= level)
                    if not touched or (params.entry == "close" and not ends_candle[i]):
                        continue
                    used = True
                    price = float(data.close[i])
                    if params.entry == "close" and (price - level) * d <= 0:
                        continue  # closed back through the level: the retest failed
                    # the ATR of completed candles only
                    a = float(atr[c if ends_candle[i] else c - 1])
                    if params.stop == "mid":
                        at = mid
                    elif params.stop == "range25":
                        at = level - d * quarter
                    elif params.stop == "atr2":
                        at = price - d * 2 * a
                    else:
                        seen = data.low if d > 0 else data.high
                        to = i + 1 if params.entry == "close" else first[armed + 1]
                        part = seen[first[armed - 1] : to]
                        at = float(part.min() if d > 0 else part.max()) - d * params.atr_buffer * a
                    risk = (price - at) * d
                    if np.isfinite(risk) and risk > 0.25 * a:
                        entry[i], stop[i], target[i] = d, risk, params.reward_r * risk
                elif ends_candle[i]:
                    run = run + 1 if (data.close[i] - level) * d > 0 else 0
                    if run == 2:
                        armed = c
        return out


STRATEGIES[PrevDayBreak.name] = PrevDayBreak
