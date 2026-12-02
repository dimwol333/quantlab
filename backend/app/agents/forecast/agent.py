"""Agent 6 — Forecasting (probabilities only).

Classes over the horizon h (default 5 bars), with relative band
b = k x ATR(14) / close at the origin:

* bullish: return > +b
* bearish: return < -b
* neutral: otherwise

Models (each gives class probabilities and p10/p50/p90 horizon returns):

1. ``baseline``: historical h-bar forward returns at bars in the same regime
   as the origin (Agent 2 trend x volatility regimes). Only forward returns
   fully known at the origin are used. Below ``regime_min_samples`` it falls
   back to all history.
2. ``garch``: GARCH(1,1) with constant mean on log returns (``arch``). The
   h-step variance is the sum of the variance forecasts; the classes come
   from a normal model of the h-bar log return.
3. ``bootstrap``: Monte Carlo of h-bar returns resampled from the last
   ``window`` one-bar log returns (fixed seed).

Evaluation: rolling origins, one horizon apart, newest first. Each model is
re-fitted using only data up to that origin. Multi-class Brier score =
mean over origins of sum over classes of (p_c - o_c)^2. A model whose Brier
is worse than the baseline's is dropped. The ensemble averages the kept
models (probabilities and quantiles).

* Reference: climatology, i.e. the unconditional historical class frequencies
  at each origin.
* Reliability curve: bullish and bearish one-vs-rest pairs pooled into equal
  bins; ECE = sum over bins of (n_b / N) x |mean predicted - observed|.
* calibrated = at least min_origins origins and ECE <= max_ece.
* confidence = max(0, 1 - Brier_ensemble / Brier_reference), halved when not
  calibrated.

Statements say "probability of"; nothing is stated as a certainty.
"""

from __future__ import annotations

import math
import warnings as _warnings
from collections.abc import Callable
from decimal import Decimal
from statistics import NormalDist

import numpy as np
from arch import arch_model

from app.agents.base import Agent
from app.agents.forecast.models import (
    SCHEMA_VERSION,
    ClassProbs,
    ForecastInput,
    ForecastOutput,
    ForecastSnapshot,
    ModelResult,
    ReliabilityBin,
)
from app.agents.technical import indicators as ind
from app.agents.technical.analysis import trend_regime_series, volatility_regime_series
from app.agents.technical.indicators import FloatArray
from app.core.config import ForecastConfig, TechnicalConfig

QS = (10, 50, 90)
Forecast = tuple[float, float, float, dict[str, float]]  # bull, bear, neutral, quantiles
ND = NormalDist()


class InsufficientHistoryError(ValueError):
    pass


def _classes(returns: FloatArray, band: float) -> tuple[float, float, float]:
    if returns.size == 0:
        return 1 / 3, 1 / 3, 1 / 3
    bull = float(np.mean(returns > band))
    bear = float(np.mean(returns < -band))
    return bull, bear, 1.0 - bull - bear


def _quantiles(returns: FloatArray) -> dict[str, float]:
    if returns.size == 0:
        return {f"p{q}": 0.0 for q in QS}
    return {f"p{q}": float(np.percentile(returns, q)) for q in QS}


def _normalize(b: float, s: float, n: float) -> ClassProbs:
    b, s = round(max(0.0, b), 6), round(max(0.0, s), 6)
    total = b + s
    if total > 1:
        b, s = round(b / total, 6), round(1 - b / total, 6)
    return ClassProbs(bullish=b, bearish=s, neutral=round(max(0.0, 1.0 - b - s), 6))


class ForecastAgent(Agent[ForecastInput, ForecastSnapshot, ForecastOutput]):
    name = "forecast"
    version = "1.0.0"
    schema_version = SCHEMA_VERSION

    def __init__(self, cfg: ForecastConfig, technical: TechnicalConfig) -> None:
        self.cfg = cfg
        self.tech = technical

    # ------------------------------------------------------------------ models

    def _baseline(self, t: int, h: int, band: float) -> Forecast:
        idx = np.arange(0, t - h + 1)
        fwd = self.close[idx + h] / self.close[idx] - 1
        regime = self.regime[t]
        mask = (
            np.array([self.regime[i] == regime for i in idx], dtype=bool)
            if regime
            else np.zeros(len(idx), bool)
        )
        sample = fwd[mask] if mask.sum() >= self.cfg.regime_min_samples else fwd
        b, s, n = _classes(sample, band)
        return b, s, n, _quantiles(sample)

    def _garch(self, t: int, h: int, band: float) -> Forecast:
        lr = self.logret[max(1, t - self.cfg.garch.window + 1) : t + 1] * 100
        with _warnings.catch_warnings():
            _warnings.simplefilter("ignore")
            res = arch_model(
                lr, mean="constant", vol="garch", p=1, q=1, dist="normal", rescale=False
            ).fit(disp="off", show_warning=False)
            var = res.forecast(horizon=h, reindex=False).variance.to_numpy()[-1]
        mu = float(res.params["mu"]) * h / 100
        sigma = math.sqrt(float(np.sum(var))) / 100
        if not math.isfinite(sigma) or sigma <= 0:
            raise ValueError("degenerate GARCH variance")
        up, down = math.log(1 + band), math.log(1 - band) if band < 1 else -math.inf
        bull = 1 - ND.cdf((up - mu) / sigma)
        bear = ND.cdf((down - mu) / sigma) if math.isfinite(down) else 0.0
        q = {f"p{p}": math.exp(mu + ND.inv_cdf(p / 100) * sigma) - 1 for p in QS}
        return bull, bear, 1 - bull - bear, q

    def _bootstrap(self, t: int, h: int, band: float) -> Forecast:
        lr = self.logret[max(1, t - self.cfg.bootstrap.window + 1) : t + 1]
        rng = np.random.default_rng(self.cfg.bootstrap.seed)
        paths = (
            np.exp(rng.choice(lr, size=(self.cfg.bootstrap.paths, h), replace=True).sum(axis=1)) - 1
        )
        b, s, n = _classes(paths, band)
        return b, s, n, _quantiles(paths)

    def _climatology(self, t: int, h: int, band: float) -> tuple[float, float, float]:
        idx = np.arange(0, t - h + 1)
        return _classes(self.close[idx + h] / self.close[idx] - 1, band)

    # ------------------------------------------------------------------ run

    def run(self, inp: ForecastInput, snap: ForecastSnapshot) -> ForecastOutput:
        cfg = self.cfg
        n, h = len(snap.close), inp.horizon
        if n < cfg.min_history_bars:
            raise InsufficientHistoryError(f"{n} bars; need {cfg.min_history_bars}")
        if snap.ts[-1] > inp.as_of:
            raise ValueError("snapshot contains bars after as_of")
        self.close = np.array(snap.close, dtype=np.float64)
        hi, lo = np.array(snap.high), np.array(snap.low)
        self.logret = np.concatenate([[0.0], np.diff(np.log(self.close))])
        atr = ind.atr(hi, lo, self.close, self.tech.indicators.atr)
        adx = ind.adx(hi, lo, self.close, self.tech.indicators.adx).adx
        trend = trend_regime_series(adx, self.tech.adx_trend_threshold)
        vol = volatility_regime_series(
            atr / self.close,
            self.tech.volatility.percentile_lookback,
            self.tech.volatility.low_percentile,
            self.tech.volatility.high_percentile,
        )
        self.regime = [f"{a}/{b}" if a and b else "" for a, b in zip(trend, vol, strict=True)]
        band_rel = cfg.neutral_atr_multiple * atr / self.close
        warnings: list[str] = []
        last = n - 1
        if not math.isfinite(band_rel[last]):
            raise InsufficientHistoryError("ATR not available at the last bar")

        models: dict[str, Callable[[int, int, float], Forecast]] = {
            "baseline": self._baseline,
            "garch": self._garch,
            "bootstrap": self._bootstrap,
        }

        # rolling-origin evaluation
        origins = [last - h - j * h for j in range(cfg.evaluation.origins)]
        origins = [
            t for t in origins if t >= cfg.evaluation.min_train_bars and math.isfinite(band_rel[t])
        ]
        preds: dict[str, list[tuple[float, float, float]]] = {m: [] for m in models}
        failed: dict[str, str] = {}
        outcomes: list[tuple[int, int, int]] = []
        clim: list[tuple[float, float, float]] = []
        for t in origins:
            r = self.close[t + h] / self.close[t] - 1
            b = float(band_rel[t])
            outcomes.append((int(r > b), int(r < -b), int(-b <= r <= b)))
            clim.append(self._climatology(t, h, b))
            for name, fn in models.items():
                if name in failed:
                    continue
                try:
                    pb, ps, pn, _ = fn(t, h, b)
                    preds[name].append((pb, ps, pn))
                except (ValueError, np.linalg.LinAlgError) as exc:
                    failed[name] = str(exc)

        def brier(ps: list[tuple[float, float, float]]) -> float | None:
            if not ps or len(ps) != len(outcomes):
                return None
            return float(
                np.mean(
                    [
                        sum((p - o) ** 2 for p, o in zip(pp, oo, strict=True))
                        for pp, oo in zip(ps, outcomes, strict=True)
                    ]
                )
            )

        briers = {m: brier(preds[m]) for m in models}
        base_brier = briers["baseline"]
        enough = len(outcomes) >= cfg.calibration.min_origins
        kept = []
        for m in models:
            if m in failed:
                continue
            if m == "baseline":
                kept.append(m)
            else:
                bm = briers[m]
                if enough and base_brier is not None and bm is not None and bm <= base_brier:
                    kept.append(m)
        if not enough:
            warnings.append(
                f"only {len(outcomes)} evaluation origins; using the baseline model only"
            )

        ens_preds = (
            [
                tuple(float(np.mean([preds[m][i][c] for m in kept])) for c in range(3))
                for i in range(len(outcomes))
            ]
            if outcomes
            else []
        )
        ens_brier = brier(ens_preds)  # type: ignore[arg-type]
        ref_brier = brier(clim)

        # reliability (one-vs-rest, bullish + bearish pooled)
        pairs = [(p[0], o[0]) for p, o in zip(ens_preds, outcomes, strict=True)]
        pairs += [(p[1], o[1]) for p, o in zip(ens_preds, outcomes, strict=True)]
        k = cfg.calibration.bins
        curve: list[ReliabilityBin] = []
        ece = 0.0
        for i in range(k):
            lo_b, hi_b = i / k, (i + 1) / k
            sel = [(p, o) for p, o in pairs if lo_b <= p < hi_b or (i == k - 1 and p == 1.0)]
            if sel:
                mp = float(np.mean([p for p, _ in sel]))
                fo = float(np.mean([o for _, o in sel]))
                ece += len(sel) / len(pairs) * abs(mp - fo)
                curve.append(
                    ReliabilityBin(
                        bin_low=lo_b,
                        bin_high=hi_b,
                        mean_predicted=round(mp, 6),
                        observed_frequency=round(fo, 6),
                        count=len(sel),
                    )
                )
            else:
                curve.append(
                    ReliabilityBin(
                        bin_low=lo_b,
                        bin_high=hi_b,
                        mean_predicted=None,
                        observed_frequency=None,
                        count=0,
                    )
                )
        calibrated = enough and ece <= cfg.calibration.max_ece
        skill = max(0.0, 1 - ens_brier / ref_brier) if ens_brier is not None and ref_brier else 0.0
        confidence = skill * (1.0 if calibrated else 0.5)

        # current forecast
        b_now = float(band_rel[last])
        results: list[ModelResult] = []
        current: dict[str, Forecast] = {}
        for m, fn in models.items():
            if m in failed:
                results.append(
                    ModelResult(
                        name=m,
                        probabilities=ClassProbs(bullish=0, bearish=0, neutral=1),
                        expected_range_returns={},
                        brier_score=None,
                        kept=False,
                        note=f"failed: {failed[m]}",
                    )
                )
                continue
            try:
                current[m] = fn(last, h, b_now)
            except (ValueError, np.linalg.LinAlgError) as exc:
                kept = [x for x in kept if x != m]
                results.append(
                    ModelResult(
                        name=m,
                        probabilities=ClassProbs(bullish=0, bearish=0, neutral=1),
                        expected_range_returns={},
                        brier_score=briers[m],
                        kept=False,
                        note=f"failed at as_of: {exc}",
                    )
                )
                continue
            pb, ps, pn, q = current[m]
            note = (
                "reference model"
                if m == "baseline"
                else (
                    "kept: Brier <= baseline"
                    if m in kept
                    else "dropped: Brier worse than baseline"
                    if enough
                    else "dropped: not enough evaluation origins"
                )
            )
            results.append(
                ModelResult(
                    name=m,
                    probabilities=_normalize(pb, ps, pn),
                    expected_range_returns={k_: round(v, 8) for k_, v in q.items()},
                    brier_score=None if briers[m] is None else round(briers[m], 6),  # type: ignore[arg-type]
                    kept=m in kept,
                    note=note,
                )
            )
        avg = [float(np.mean([current[m][c] for m in kept])) for c in range(3)]
        probs = _normalize(avg[0], avg[1], avg[2])
        qs = {f"p{q}": float(np.mean([current[m][3][f"p{q}"] for m in kept])) for q in QS}
        qd = Decimal(1).scaleb(-snap.price_decimals)
        last_close = self.close[last]

        def price(x: float) -> Decimal:
            return Decimal(repr(float(x))).quantize(qd)

        levels = {k_: price(last_close * (1 + v)) for k_, v in qs.items()}
        band_px = price(b_now * last_close)
        up, down = price(last_close * (1 + b_now)), price(last_close * (1 - b_now))
        statements = [
            f"Probability of a close above {up} within {h} bars: {probs.bullish:.0%}",
            f"Probability of a close below {down} within {h} bars: {probs.bearish:.0%}",
            f"Probability of staying within ±{band_px} of {price(last_close)}: {probs.neutral:.0%}",
            f"Estimated range after {h} bars (p10-p90): {levels['p10']} to {levels['p90']}",
            f"Models used: {', '.join(kept)}; Brier "
            f"{ens_brier if ens_brier is None else round(ens_brier, 4)} vs reference "
            f"{ref_brier if ref_brier is None else round(ref_brier, 4)}; "
            f"calibrated={calibrated}",
        ]
        return ForecastOutput(
            schema_version=SCHEMA_VERSION,
            symbol=inp.symbol,
            as_of=inp.as_of,
            data_sources=[snap.source],
            warnings=warnings,
            asset_class=inp.asset_class,
            timeframe=inp.timeframe,
            horizon=h,
            last_bar_ts=snap.ts[-1],
            last_close=price(last_close),
            neutral_band=band_px,
            bullish_probability=probs.bullish,
            bearish_probability=probs.bearish,
            neutral_probability=probs.neutral,
            expected_range=levels,
            confidence=round(confidence, 6),
            calibrated=calibrated,
            brier_score=None if ens_brier is None else round(ens_brier, 6),
            brier_reference=None if ref_brier is None else round(ref_brier, 6),
            expected_calibration_error=round(ece, 6) if pairs else None,
            evaluation_origins=len(outcomes),
            reliability_curve=curve,
            models=results,
            current_regime=self.regime[last] or "UNKNOWN",
            statements=statements,
        )
