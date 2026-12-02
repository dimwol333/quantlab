"""Agent 2 — Technical Analysis.

Input: completed bars up to ``as_of`` (stocks use split/dividend-adjusted prices).
Output: trend, momentum, volatility regime, market structure, S/R levels,
volume analysis (stocks only), a bias, a confidence and plain-fact reasoning.

Scoring (also in docs/scoring.md)
---------------------------------
Component directions, each in [-1, 1]:

* trend      = +1 UPTREND, -1 DOWNTREND, 0 RANGE or MIXED
* structure  = +1 BULLISH (HH+HL), -1 BEARISH (LH+LL), 0 otherwise
* momentum   = 2 x momentum_score - 1
* volume     = stocks only: sign(close - VWAP) when relative volume >= 1, else 0

momentum_score = 0.5 x RSI/100 + 0.5 x logistic(4 x MACD_hist / ATR)

directional_score d = sum(w_i x c_i) / sum(w_i). Weights come from config; the
volume weight is dropped for FX (tick volume).

bias = BULLISH if d >= t, BEARISH if d <= -t, else NEUTRAL (t = bias_threshold).

confidence = |d| x agreement x quality, where

* agreement = share of non-zero components whose sign equals sign(d)
* quality   = 1 - min(1, gap_penalty_factor x missing_bars / bars_used)

trend_strength = min(1, ADX / 50). volatility_score = percentile rank of
ATR/close over the configured lookback.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from decimal import Decimal

import numpy as np

from app.agents.base import Agent
from app.agents.technical import indicators as ind
from app.agents.technical.analysis import (
    Level,
    StructureLabel,
    Swing,
    Trend,
    classify_trend,
    find_swings,
    market_structure,
    support_resistance,
    volatility_regime,
)
from app.agents.technical.indicators import FloatArray
from app.agents.technical.models import (
    SCHEMA_VERSION,
    MarketStructure,
    PriceBar,
    PriceLevel,
    SwingPoint,
    TechnicalInput,
    TechnicalOutput,
    TechnicalSnapshot,
    VolumeAnalysis,
)
from app.core.config import TechnicalConfig
from app.core.enums import AssetClass, Bias, Timeframe


class InsufficientDataError(ValueError):
    """Not enough completed bars to compute the required indicators."""


def _arr(values: Sequence[Decimal | int | None]) -> FloatArray:
    return np.array([np.nan if v is None else float(v) for v in values], dtype=np.float64)


def _last(x: FloatArray) -> float:
    return float(x[-1])


def _fin(x: float) -> float | None:
    return None if math.isnan(x) or math.isinf(x) else x


def _logistic(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-50.0, min(50.0, x))))


def compute_indicator_series(
    snapshot: TechnicalSnapshot,
    cfg: TechnicalConfig,
    asset_class: AssetClass,
    timeframe: Timeframe,
) -> dict[str, FloatArray]:
    """Per-bar indicator series (also stored in the ``indicators`` table)."""
    p = cfg.indicators
    h = _arr([b.high for b in snapshot.bars])
    lo = _arr([b.low for b in snapshot.bars])
    c = _arr([b.close for b in snapshot.bars])
    m = ind.macd(c, p.macd_fast, p.macd_slow, p.macd_signal)
    bb = ind.bollinger(c, p.bb_period, p.bb_std)
    dmi = ind.adx(h, lo, c, p.adx)
    atr = ind.atr(h, lo, c, p.atr)
    series: dict[str, FloatArray] = {
        f"sma_{p.sma_fast}": ind.sma(c, p.sma_fast),
        f"sma_{p.sma_mid}": ind.sma(c, p.sma_mid),
        f"sma_{p.sma_slow}": ind.sma(c, p.sma_slow),
        f"ema_{p.sma_fast}": ind.ema(c, p.sma_fast),
        f"rsi_{p.rsi}": ind.rsi(c, p.rsi),
        "macd": m.macd,
        "macd_signal": m.signal,
        "macd_hist": m.histogram,
        f"atr_{p.atr}": atr,
        "atr_pct": atr / c,
        f"adx_{p.adx}": dmi.adx,
        "plus_di": dmi.plus_di,
        "minus_di": dmi.minus_di,
        "bb_upper": bb.upper,
        "bb_middle": bb.middle,
        "bb_lower": bb.lower,
    }
    if asset_class is AssetClass.STOCK:
        v = _arr([b.volume for b in snapshot.bars])
        if timeframe is Timeframe.D1:
            series["vwap"] = ind.vwap_rolling(h, lo, c, v, p.vwap_daily_window)
        else:
            series["vwap"] = ind.vwap_session(h, lo, c, v, list(snapshot.session_keys))
    return series


class TechnicalAgent(Agent[TechnicalInput, TechnicalSnapshot, TechnicalOutput]):
    name = "technical"
    version = "1.0.0"
    schema_version = SCHEMA_VERSION

    def __init__(self, config: TechnicalConfig) -> None:
        self.cfg = config

    def run(self, inp: TechnicalInput, snapshot: TechnicalSnapshot) -> TechnicalOutput:
        cfg, p = self.cfg, self.cfg.indicators
        bars = snapshot.bars
        n = len(bars)
        if n < cfg.min_bars:
            raise InsufficientDataError(
                f"{inp.symbol} {inp.timeframe}: {n} completed bars, need {cfg.min_bars}"
            )
        if any(b.ts > inp.as_of for b in bars):
            raise ValueError("snapshot contains bars after as_of")
        if [b.ts for b in bars] != sorted(b.ts for b in bars):
            raise ValueError("bars must be sorted by ts")

        is_stock = inp.asset_class is AssetClass.STOCK
        warnings: list[str] = []
        reasoning: list[str] = []
        q = Decimal(1).scaleb(-snapshot.price_decimals)

        def price(x: float) -> Decimal:
            return Decimal(repr(float(x))).quantize(q)

        def fmt(x: float) -> str:
            return f"{x:.{snapshot.price_decimals}f}"

        h = _arr([b.high for b in bars])
        lo = _arr([b.low for b in bars])
        c = _arr([b.close for b in bars])
        s = compute_indicator_series(snapshot, cfg, inp.asset_class, inp.timeframe)
        close = _last(c)
        sma_f, sma_m, sma_s = (_last(s[f"sma_{k}"]) for k in (p.sma_fast, p.sma_mid, p.sma_slow))
        rsi_v = _last(s[f"rsi_{p.rsi}"])
        atr_v = _last(s[f"atr_{p.atr}"])
        adx_v = _last(s[f"adx_{p.adx}"])
        hist = _last(s["macd_hist"])
        macd_v = _last(s["macd"])
        signal_v = _last(s["macd_signal"])
        core = [sma_f, sma_m, sma_s, rsi_v, atr_v, adx_v, hist]
        if any(math.isnan(x) for x in core):
            raise InsufficientDataError("indicator warm-up incomplete; increase lookback_bars")

        # ---- trend
        tr = classify_trend(close, sma_f, sma_m, sma_s, adx_v, cfg.adx_trend_threshold)
        trend_dir = {Trend.UPTREND: 1.0, Trend.DOWNTREND: -1.0}.get(tr.trend, 0.0)
        reasoning.append(
            f"Close {fmt(close)} vs SMA({p.sma_fast}) {fmt(sma_f)}, SMA({p.sma_mid}) {fmt(sma_m)}, "
            f"SMA({p.sma_slow}) {fmt(sma_s)}: bullish alignment {tr.bull_alignment}/3, "
            f"bearish alignment {tr.bear_alignment}/3"
        )
        adx_state = "trending" if adx_v >= cfg.adx_trend_threshold else "ranging"
        reasoning.append(
            f"ADX({p.adx}) = {adx_v:.1f}, {adx_state} (threshold {cfg.adx_trend_threshold:g}); "
            f"+DI {_last(s['plus_di']):.1f}, -DI {_last(s['minus_di']):.1f} "
            f"-> trend {tr.trend.value}"
        )

        # ---- momentum
        if rsi_v >= cfg.rsi_overbought:
            rsi_state = "overbought"
        elif rsi_v <= cfg.rsi_oversold:
            rsi_state = "oversold"
        else:
            rsi_state = "neutral"
        reasoning.append(f"RSI({p.rsi}) = {rsi_v:.1f}, {rsi_state}")
        hist_sign = "positive" if hist > 0 else "negative" if hist < 0 else "zero"
        reasoning.append(
            f"MACD({p.macd_fast},{p.macd_slow},{p.macd_signal}) = {macd_v:.6g}, signal "
            f"{signal_v:.6g}, histogram {hist:.6g} ({hist_sign})"
        )
        momentum = 0.5 * rsi_v / 100.0 + 0.5 * _logistic(4.0 * hist / atr_v if atr_v > 0 else 0.0)
        momentum = min(1.0, max(0.0, momentum))

        # ---- volatility
        vol_score = ind.percentile_rank(s["atr_pct"], cfg.volatility.percentile_lookback)
        regime = volatility_regime(
            vol_score, cfg.volatility.low_percentile, cfg.volatility.high_percentile
        )
        reasoning.append(
            f"ATR({p.atr}) = {fmt(atr_v)} ({100 * atr_v / close:.2f}% of price), "
            f"percentile {100 * vol_score:.0f} of last {cfg.volatility.percentile_lookback} bars: "
            f"{regime.value} volatility"
        )
        bb_u, bb_l = _last(s["bb_upper"]), _last(s["bb_lower"])
        reasoning.append(
            f"Bollinger({p.bb_period},{p.bb_std:g}) {fmt(bb_l)} - {fmt(bb_u)}; close "
            + (
                "above upper band"
                if close > bb_u
                else "below lower band"
                if close < bb_l
                else "inside bands"
            )
        )

        # ---- structure
        swings = find_swings(h, lo, cfg.swing_window)
        st = market_structure(swings)
        struct_dir = {StructureLabel.BULLISH: 1.0, StructureLabel.BEARISH: -1.0}.get(st.label, 0.0)

        def point(sw: Swing | None) -> SwingPoint | None:
            return None if sw is None else SwingPoint(ts=bars[sw.index].ts, price=price(sw.price))

        structure = MarketStructure(
            label=st.label,
            high_pattern=st.high_pattern,
            low_pattern=st.low_pattern,
            last_swing_high=point(st.last_high),
            prev_swing_high=point(st.prev_high),
            last_swing_low=point(st.last_low),
            prev_swing_low=point(st.prev_low),
        )
        if st.last_high and st.prev_high and st.last_low and st.prev_low:
            reasoning.append(
                f"Market structure {st.label.value}: swing high {fmt(st.last_high.price)} vs "
                f"{fmt(st.prev_high.price)} ({st.high_pattern}), swing low "
                f"{fmt(st.last_low.price)} vs {fmt(st.prev_low.price)} ({st.low_pattern})"
            )
        else:
            warnings.append("not enough confirmed swings for market structure")

        # ---- support / resistance
        levels = support_resistance(
            swings,
            n - 1,
            cfg.support_resistance.cluster_atr_mult * atr_v,
            cfg.support_resistance.half_life_bars,
        )
        k = cfg.support_resistance.max_levels

        def to_level(lv: Level) -> PriceLevel:
            return PriceLevel(
                price=price(lv.price),
                touches=lv.touches,
                last_touch=bars[lv.last_index].ts,
                strength=round(lv.strength, 6),
            )

        supports = [to_level(lv) for lv in levels if lv.price < close][:k]
        resistances = [to_level(lv) for lv in levels if lv.price > close][:k]
        if supports:
            reasoning.append(
                f"Strongest support {supports[0].price} ({supports[0].touches} touches)"
            )
        if resistances:
            reasoning.append(
                f"Strongest resistance {resistances[0].price} ({resistances[0].touches} touches)"
            )

        # ---- volume (stocks only)
        volume_analysis: VolumeAnalysis | None = None
        vol_dir = 0.0
        if is_stock:
            volume_analysis, vol_dir, lines = self._volume(bars, c, s, close, fmt, price)
            reasoning.extend(lines)
        else:
            warnings.append("FX volume is tick volume: VWAP and volume analysis disabled")

        # ---- score
        w = cfg.weights
        comps = {"trend": trend_dir, "structure": struct_dir, "momentum": 2 * momentum - 1}
        weights = {"trend": w.trend, "structure": w.structure, "momentum": w.momentum}
        if is_stock:
            comps["volume"] = vol_dir
            weights["volume"] = w.volume
        total_w = sum(weights.values())
        d = sum(weights[key] * comps[key] for key in comps) / total_w if total_w > 0 else 0.0
        d = max(-1.0, min(1.0, d))
        if d >= cfg.bias_threshold:
            bias = Bias.BULLISH
        elif d <= -cfg.bias_threshold:
            bias = Bias.BEARISH
        else:
            bias = Bias.NEUTRAL
        nonzero = [v for v in comps.values() if v != 0]
        sign = math.copysign(1.0, d) if d != 0 else 0.0
        agreement = (
            sum(1 for v in nonzero if math.copysign(1.0, v) == sign) / len(nonzero)
            if nonzero and sign != 0
            else 0.0
        )
        quality = 1.0 - min(1.0, cfg.gap_penalty_factor * snapshot.missing_bars_in_window / n)
        confidence = abs(d) * agreement * quality
        if snapshot.missing_bars_in_window:
            warnings.append(
                f"{snapshot.missing_bars_in_window} missing bar(s) in the analysed window; "
                f"data quality factor {quality:.2f}"
            )
        reasoning.append(
            "Directional score "
            + ", ".join(f"{key} {comps[key]:+.2f} x {weights[key] / total_w:.2f}" for key in comps)
            + f" = {d:+.3f} -> {bias.value}; agreement {agreement:.2f}, quality {quality:.2f}, "
            f"confidence {confidence:.3f}"
        )

        last_values = {name: _fin(_last(arr)) for name, arr in s.items()}
        return TechnicalOutput(
            schema_version=SCHEMA_VERSION,
            symbol=inp.symbol,
            as_of=inp.as_of,
            data_sources=[snapshot.source],
            warnings=warnings,
            asset_class=inp.asset_class,
            timeframe=inp.timeframe,
            last_bar_ts=bars[-1].ts,
            last_close=bars[-1].close,
            bars_used=n,
            trend=tr.trend,
            trend_strength=round(min(1.0, adx_v / 50.0), 6),
            momentum_score=round(momentum, 6),
            volatility_score=round(vol_score, 6),
            volatility_regime=regime,
            support_levels=supports,
            resistance_levels=resistances,
            market_structure=structure,
            volume_analysis=volume_analysis,
            technical_bias=bias,
            confidence=round(confidence, 6),
            directional_score=round(d, 6),
            score_components={key: round(v, 6) for key, v in comps.items()},
            indicators={key: None if v is None else round(v, 10) for key, v in last_values.items()},
            reasoning=reasoning,
        )

    def _volume(
        self,
        bars: list[PriceBar],
        c: FloatArray,
        s: dict[str, FloatArray],
        close: float,
        fmt: Callable[[float], str],
        price: Callable[[float], Decimal],
    ) -> tuple[VolumeAnalysis, float, list[str]]:
        window = self.cfg.volume.relative_window
        vols = _arr([b.volume for b in bars])
        lines: list[str] = []
        rel: float | None = None
        prev = vols[-window - 1 : -1]
        if (
            len(prev) == window
            and not np.isnan(prev).any()
            and prev.mean() > 0
            and not np.isnan(vols[-1])
        ):
            rel = float(vols[-1] / prev.mean())
            lines.append(f"Volume {int(vols[-1])} = {rel:.2f}x the {window}-bar average")
        vwap_v = _fin(_last(s["vwap"]))
        position: str | None = None
        if vwap_v is not None:
            position = "ABOVE" if close > vwap_v else "BELOW" if close < vwap_v else "AT"
            lines.append(f"Close {fmt(close)} {position.lower()} VWAP {fmt(vwap_v)}")
        direction = np.sign(np.diff(c[-window - 1 :]))
        obv_change = float(np.nansum(direction * vols[-window:]))
        obv_sign = int(np.sign(obv_change))
        lines.append(f"OBV change over {window} bars: {obv_change:+.0f}")
        vol_dir = 0.0
        if rel is not None and rel >= 1.0 and position in ("ABOVE", "BELOW"):
            vol_dir = 1.0 if position == "ABOVE" else -1.0
        analysis = VolumeAnalysis(
            relative_volume=None if rel is None else round(rel, 6),
            vwap=None if vwap_v is None else price(vwap_v),
            close_vs_vwap=position,
            obv_slope_sign=obv_sign,
        )
        return analysis, vol_dir, lines
