"""The full "one candle" model on 5m/15m bars, with ICT context (A-139).

For each New York day, the 4h candle opening at ``candle_hour`` (default 09:00):

1. Context: higher-timeframe key levels from 4h and daily candles built from the
   LTF bars: FVGs, inverse FVGs, order blocks and breakers (``ict``), each usable
   only once the candle that forms it has closed, until it is broken.
2. Bias, decided at the open of the 09:00 candle from closed candles only:
   * Type 1: the 01:00 or 05:00 4h candle traded into a key level of the bias's
     polarity (support for bullish), and the 05:00 candle's close is beyond the
     01:00 candle's body (above for bullish).
   * Type 2: between 01:00 and 09:00 a confirmed 1h swing low formed inside a
     bullish key level, or a 1h candle swept equal lows (low below the pool,
     close back above); bearish mirrors it.
   * ``bias_mode``: "type1", "type2" or "either" (they must not disagree).
3. Manipulation: the candle trades against the bias beyond its open by at least
   ``min_manip_atr`` x the 1h ATR.
4. Trigger on the LTF bars (first one only): "cisd" (a change in state of
   delivery in the bias direction after the manipulation extreme) or "ifvg" (an
   LTF FVG against the bias, formed in the candle, closed through).
   With ``use_smt`` the manipulation must also show SMT divergence against the
   companion market (e.g. silver for gold) on some bar since the candle opened.
5. Entry at the next LTF open while at least an hour of the candle remains;
   stop beyond the manipulation extreme + ``atr_buffer`` x 1h ATR; target the
   open +/- ``target_mult`` x the manipulation leg; time exit at the candle close.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, ClassVar, Literal

import numpy as np
from numpy.typing import NDArray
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
from app.agents.technical.indicators import FloatArray
from app.core.enums import Timeframe
from app.core.timeutil import NEW_YORK


class OneCandleIctParams(StrategyParams):
    candle_hour: int = Field(default=9, ge=8, le=19, description="NY start hour of the 4h candle")
    bias_mode: Literal["type1", "type2", "either"] = "either"
    trigger: Literal["cisd", "ifvg"] = "cisd"
    min_manip_atr: float = Field(default=0.25, ge=0, description="manipulation leg, 1h ATRs")
    target_mult: float = Field(default=2.0, gt=0, description="target = open +/- mult x leg")
    atr_buffer: float = Field(default=0.1, ge=0)
    min_rr: float = Field(default=1.0, ge=0)
    htf_fvg_min_atr: float = Field(default=0.1, ge=0, description="min HTF FVG size, its ATRs")
    swing: int = Field(default=2, ge=1, description="swing confirmation bars (1h, 4h, 1d)")
    eq_tol_atr: float = Field(default=0.1, ge=0, description="equal highs/lows tolerance")
    use_smt: bool = False
    smt_minutes: int = Field(default=60, ge=5, description="SMT lookback in minutes")


@dataclass(frozen=True, slots=True)
class _Levels:
    """Key levels as arrays: usable from LTF bar ``avail`` until bar ``expiry`` (broken)."""

    direction: NDArray[np.int64]
    bottom: FloatArray
    top: FloatArray
    avail: NDArray[np.int64]
    expiry: NDArray[np.int64]

    @classmethod
    def build(cls, parts: list[tuple[ict.HigherTimeframe, list[ict.Zone]]], n: int) -> _Levels:
        rows: list[tuple[int, float, float, int, int]] = []
        for htf, zones in parts:
            for z in zones:
                avail = int(np.searchsorted(htf.closed, z.formed, side="left"))
                expiry = (
                    n
                    if z.invalidated is None
                    else int(np.searchsorted(htf.closed, z.invalidated, side="left"))
                )
                if avail < expiry:
                    rows.append((z.direction, z.bottom, z.top, avail, expiry))
        a = np.array(rows, dtype=np.float64).reshape(-1, 5)
        return cls(
            a[:, 0].astype(np.int64),
            a[:, 1],
            a[:, 2],
            a[:, 3].astype(np.int64),
            a[:, 4].astype(np.int64),
        )

    def touched(
        self, direction: int, known_by: int, valid_at: int, low: float, high: float
    ) -> bool:
        """A level of this polarity, known by bar ``known_by`` and unbroken at ``valid_at``,
        overlaps [low, high]."""
        mask = (
            (self.direction == direction)
            & (self.avail <= known_by)
            & (self.expiry > valid_at)
            & (self.bottom <= high)
            & (self.top >= low)
        )
        return bool(mask.any())


def _ltf_step(data: PriceData) -> timedelta | None:
    """The most common bar spacing, if it is 15 minutes or less."""
    if len(data) < 3:
        return None
    secs = np.diff(np.array([t.timestamp() for t in data.ts]))
    values, counts = np.unique(secs, return_counts=True)
    step = timedelta(seconds=float(values[counts.argmax()]))
    return step if step <= timedelta(minutes=15) else None


def _zones(htf: ict.HigherTimeframe, atr: FloatArray, p: OneCandleIctParams) -> list[ict.Zone]:
    gaps = ict.fvgs(htf.high, htf.low, htf.close, atr, p.htf_fvg_min_atr)
    obs = ict.order_blocks(htf.open, htf.high, htf.low, htf.close, p.swing)
    return gaps + ict.inverse_fvgs(gaps, htf.close) + obs + ict.breaker_blocks(obs, htf.close)


class OneCandleIct(Strategy):
    structural_params: ClassVar[frozenset[str]] = frozenset({"candle_hour", "smt_minutes"})
    name = "one_candle_ict"
    version = "1.0.0"
    description = (
        "One-candle model with ICT context on 5m/15m bars: bias from 4h/daily key levels "
        "(FVG, IFVG, order and breaker blocks) with the 01:00/05:00 candles (Type 1) or a 1h "
        "swing at a key level / equal-lows sweep (Type 2); after the 09:00 New York candle's "
        "manipulation leg, enter on a CISD or inverse FVG; stop beyond the leg, target 1x/2x "
        "the leg, exit at the candle close."
    )
    Params = OneCandleIctParams
    grid: ClassVar[dict[str, list[Any]]] = {
        "trigger": ["cisd", "ifvg"],
        "target_mult": [1.0, 2.0],
    }

    def generate_signals(self, data: PriceData, params: StrategyParams) -> Signals:
        assert isinstance(params, OneCandleIctParams)
        n = len(data)
        entry, exit_long, exit_short = _empty(n)
        stop, target = np.full(n, np.nan), np.full(n, np.nan)
        step = _ltf_step(data)
        if step is None or n < 10:
            return Signals(entry, exit_long, exit_short, stop, target)
        p = params
        o, h, lo, c = data.open, data.high, data.low, data.close
        h1 = ict.higher_timeframe(data.ts, o, h, lo, c, step, Timeframe.H1)
        h4 = ict.higher_timeframe(data.ts, o, h, lo, c, step, Timeframe.H4)
        d1 = ict.higher_timeframe(data.ts, o, h, lo, c, step, Timeframe.D1)
        atr1 = ind.atr(h1.high, h1.low, h1.close, p.atr_period)
        atr4 = ind.atr(h4.high, h4.low, h4.close, p.atr_period)
        atrd = ind.atr(d1.high, d1.low, d1.close, p.atr_period)
        levels = _Levels.build([(h4, _zones(h4, atr4, p)), (d1, _zones(d1, atrd, p))], n)
        h1_highs, h1_lows = ict.swing_points(h1.high, h1.low, p.swing)
        pools = ict.equal_levels(h1.high, h1.low, atr1, p.swing, p.eq_tol_atr, 120)
        bull_cisd, bear_cisd = ict.cisd(o, c)
        smt_bull = smt_bear = np.zeros(n, dtype=np.bool_)
        if p.use_smt:
            if data.companion is None:
                return Signals(entry, exit_long, exit_short, stop, target)
            look = max(2, int(timedelta(minutes=p.smt_minutes) / step))
            smt_bull, smt_bear = ict.smt(lo, h, data.companion.low, data.companion.high, look)
        h4_start_hour = [t.astimezone(NEW_YORK).hour for t in h4.ts]
        h1_start = [t.astimezone(NEW_YORK) for t in h1.ts]
        # LTF index of the first bar of each 4h candle (``current`` is non-decreasing)
        first_bar = np.searchsorted(h4.current, np.arange(len(h4.ts) + 1), side="left")

        for k9 in range(2, len(h4.ts)):
            if h4_start_hour[k9] != p.candle_hour:
                continue
            t0 = int(first_bar[k9])
            k5, k1 = k9 - 1, k9 - 2
            if (
                t0 < 1
                or h4_start_hour[k5] != (p.candle_hour - 4)
                or h4_start_hour[k1] != (p.candle_hour - 8)
                or h4.closed[t0 - 1] < k5
            ):
                continue
            bars = np.arange(t0, int(first_bar[k9 + 1]), dtype=np.int64)
            self._time_exit(data, bars, step, h4, k9, exit_long, exit_short)
            bias = self._bias(
                p,
                h4,
                k1,
                k5,
                int(first_bar[k1]),
                t0 - 1,
                levels,
                h1,
                h1_start,
                h1_highs,
                h1_lows,
                pools,
            )
            if bias == 0 or (bias < 0 and not p.allow_short):
                continue
            self._trade(
                p,
                data,
                bars,
                bias,
                step,
                atr1,
                h1,
                bull_cisd,
                bear_cisd,
                smt_bull,
                smt_bear,
                entry,
                stop,
                target,
            )
        return Signals(entry, exit_long, exit_short, stop, target)

    # ------------------------------------------------------------------ pieces

    @staticmethod
    def _time_exit(
        data: PriceData,
        bars: NDArray[np.int64],
        step: timedelta,
        h4: ict.HigherTimeframe,
        k9: int,
        exit_long: NDArray[np.bool_],
        exit_short: NDArray[np.bool_],
    ) -> None:
        end = int(bars[-1])
        candle_end = h4.ts[k9] + timedelta(hours=4)
        if data.ts[end] + step >= candle_end or end + 1 < len(data):
            exit_long[end] = exit_short[end] = True

    @staticmethod
    def _bias(
        p: OneCandleIctParams,
        h4: ict.HigherTimeframe,
        k1: int,
        k5: int,
        s: int,
        c: int,
        levels: _Levels,
        h1: ict.HigherTimeframe,
        h1_start: list[Any],
        h1_highs: list[tuple[int, int]],
        h1_lows: list[tuple[int, int]],
        pools: list[ict.Pool],
    ) -> int:
        before = max(s - 1, 0)  # levels known before the 01:00 candle opened
        type1 = 0
        body_hi = max(h4.open[k1], h4.close[k1])
        body_lo = min(h4.open[k1], h4.close[k1])
        touched = {
            d: any(
                levels.touched(d, before, c, float(h4.low[k]), float(h4.high[k])) for k in (k1, k5)
            )
            for d in (1, -1)
        }
        if touched[1] and h4.close[k5] > body_hi:
            type1 = 1
        elif touched[-1] and h4.close[k5] < body_lo:
            type1 = -1

        type2 = 0
        h1_closed = int(h1.closed[c])
        window = [
            j
            for j in range(max(0, h1_closed - 12), h1_closed + 1)
            if h1_start[j].date() == h1_start[h1_closed].date()
            and (p.candle_hour - 8) <= h1_start[j].hour < p.candle_hour
        ]
        if window:
            w0, w1 = window[0], window[-1]
            bull = any(
                w0 <= j <= w1
                and known <= h1_closed
                and levels.touched(1, c, c, float(h1.low[j]), float(h1.low[j]))
                for j, known in h1_lows
            )
            bear = any(
                w0 <= j <= w1
                and known <= h1_closed
                and levels.touched(-1, c, c, float(h1.high[j]), float(h1.high[j]))
                for j, known in h1_highs
            )
            for pool in pools:
                if not (w0 - 120 <= pool.formed < w0):
                    continue
                # liquidity already taken before the window is gone
                between = slice(pool.formed + 1, w0)
                if pool.direction < 0 and (h1.low[between] < pool.level).any():
                    continue
                if pool.direction > 0 and (h1.high[between] > pool.level).any():
                    continue
                for j in range(w0, w1 + 1):
                    if pool.direction < 0 and h1.low[j] < pool.level < h1.close[j]:
                        bull = True
                    if pool.direction > 0 and h1.high[j] > pool.level > h1.close[j]:
                        bear = True
            type2 = 1 if bull and not bear else -1 if bear and not bull else 0

        if p.bias_mode == "type1":
            return type1
        if p.bias_mode == "type2":
            return type2
        if type1 and type2 and type1 != type2:
            return 0
        return type1 or type2

    @staticmethod
    def _trade(
        p: OneCandleIctParams,
        data: PriceData,
        bars: NDArray[np.int64],
        bias: int,
        step: timedelta,
        atr1: FloatArray,
        h1: ict.HigherTimeframe,
        bull_cisd: NDArray[np.bool_],
        bear_cisd: NDArray[np.bool_],
        smt_bull: NDArray[np.bool_],
        smt_bear: NDArray[np.bool_],
        entry: NDArray[np.int8],
        stop: FloatArray,
        target: FloatArray,
    ) -> None:
        o, h, lo, c = data.open, data.high, data.low, data.close
        t0 = int(bars[0])
        c_open = float(o[t0])
        last_entry_ts = data.ts[t0] + timedelta(hours=3) - step  # an hour must remain
        ltf_gaps: list[ict.Zone] = []
        if p.trigger == "ifvg":
            lo_i, hi_i = t0, int(bars[-1]) + 1
            local = ict.fvgs(h[lo_i:hi_i], lo[lo_i:hi_i], c[lo_i:hi_i], np.zeros(hi_i - lo_i), 0.0)
            ltf_gaps = [z for z in local if z.direction == -bias]
        extreme, extreme_at = c_open, t0
        smt_seen = False
        for k in (int(b) for b in bars):
            if data.ts[k] > last_entry_ts:
                break
            if (bias > 0 and lo[k] < extreme) or (bias < 0 and h[k] > extreme):
                extreme, extreme_at = (float(lo[k]) if bias > 0 else float(h[k])), k
            smt_seen = smt_seen or bool(smt_bull[k] if bias > 0 else smt_bear[k])
            leg = (c_open - extreme) * bias
            a = atr1[h1.closed[k]] if h1.closed[k] >= 0 else np.nan
            if not (leg > 0 and np.isfinite(a) and leg >= p.min_manip_atr * a):
                continue
            if p.use_smt and not smt_seen:
                continue
            if p.trigger == "cisd":
                fired = k > extreme_at and bool(bull_cisd[k] if bias > 0 else bear_cisd[k])
            else:
                fired = any(z.invalidated == k - t0 for z in ltf_gaps)
            if not fired:
                continue
            stop_d = abs(float(c[k]) - extreme) + p.atr_buffer * float(a)
            target_d = (c_open + bias * p.target_mult * leg - float(c[k])) * bias
            if stop_d > 0 and target_d > 0 and target_d >= p.min_rr * stop_d:
                entry[k], stop[k], target[k] = bias, stop_d, target_d
            return  # one decision per candle


class OneCandleIctSmtParams(OneCandleIctParams):
    use_smt: bool = True


class OneCandleIctSmt(OneCandleIct):
    name = "one_candle_ict_smt"
    version = "1.0.0"
    description = OneCandleIct.description + (
        " Also requires SMT divergence against the companion market (silver for gold)."
    )
    Params = OneCandleIctSmtParams
    needs_companion = True


STRATEGIES[OneCandleIct.name] = OneCandleIct
STRATEGIES[OneCandleIctSmt.name] = OneCandleIctSmt
