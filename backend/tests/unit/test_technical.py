from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import numpy as np
import pytest

from app.agents.technical.agent import InsufficientDataError, TechnicalAgent
from app.agents.technical.analysis import (
    StructureLabel,
    Swing,
    SwingKind,
    Trend,
    VolatilityRegime,
    classify_trend,
    find_swings,
    market_structure,
    support_resistance,
    trend_regime_series,
    volatility_regime,
    volatility_regime_series,
)
from app.agents.technical.models import PriceBar, TechnicalInput, TechnicalSnapshot
from app.core.config import get_yaml_config
from app.core.enums import AssetClass, Bias, Timeframe, VolumeType

CFG = get_yaml_config().technical
T0 = datetime(2023, 1, 2, tzinfo=UTC)


# ----------------------------------------------------------------- swings & structure


def test_find_swings_requires_k_bars_each_side() -> None:
    high = np.array([1, 2, 5, 2, 1, 2, 6, 2, 1, 1], dtype=float)
    low = high - 0.5
    sw = find_swings(high, low, 2)
    highs = [(s.index, s.price) for s in sw if s.kind is SwingKind.HIGH]
    lows = [(s.index, s.price) for s in sw if s.kind is SwingKind.LOW]
    assert highs == [(2, 5.0), (6, 6.0)]
    assert lows == [(4, 0.5)]  # bar 8/9 tie lacks 2 confirmed bars after
    assert find_swings(high[:4], low[:4], 2) == []


def test_market_structure_labels() -> None:
    def s(i: int, p: float, k: SwingKind) -> Swing:
        return Swing(i, p, k)

    hi, lo = SwingKind.HIGH, SwingKind.LOW
    bull = market_structure([s(1, 10, hi), s(2, 5, lo), s(3, 12, hi), s(4, 6, lo)])
    assert bull.label is StructureLabel.BULLISH
    assert (bull.high_pattern, bull.low_pattern) == (
        "HH",
        "HL",
    )
    bear = market_structure([s(1, 12, hi), s(2, 6, lo), s(3, 10, hi), s(4, 5, lo)])
    assert bear.label is StructureLabel.BEARISH
    mixed = market_structure([s(1, 10, hi), s(2, 6, lo), s(3, 10, hi), s(4, 5, lo)])
    assert mixed.label is StructureLabel.MIXED
    assert mixed.high_pattern == "EH"
    assert market_structure([s(1, 10, hi)]).label is StructureLabel.INSUFFICIENT


def test_support_resistance_clusters_and_ranks() -> None:
    hi, lo = SwingKind.HIGH, SwingKind.LOW
    swings = [
        Swing(10, 100.0, lo),
        Swing(50, 100.3, lo),
        Swing(90, 100.2, hi),
        Swing(95, 110.0, hi),
        Swing(20, 120.0, hi),
    ]
    levels = support_resistance(swings, last_index=100, tolerance=0.5, half_life_bars=50)
    assert levels[0].touches == 3
    assert levels[0].strength == 1.0
    assert levels[0].price == pytest.approx(100.1666666, rel=1e-6)
    by_price = {round(lv.price): lv for lv in levels}
    assert by_price[110].strength > by_price[120].strength  # same touches, more recent
    assert support_resistance([], 10, 1.0, 10) == []
    assert support_resistance(swings, 10, 0.0, 10) == []


def test_trend_and_regime_classification() -> None:
    assert classify_trend(105, 104, 103, 100, 25, 20).trend is Trend.UPTREND
    assert classify_trend(95, 96, 97, 100, 25, 20).trend is Trend.DOWNTREND
    assert classify_trend(105, 104, 103, 100, 15, 20).trend is Trend.RANGE
    mixed = classify_trend(105, 104, 106, 100, 30, 20)
    assert mixed.trend is Trend.MIXED
    assert mixed.bull_alignment == 2
    assert volatility_regime(0.1, 0.33, 0.67) is VolatilityRegime.LOW
    assert volatility_regime(0.5, 0.33, 0.67) is VolatilityRegime.NORMAL
    assert volatility_regime(0.9, 0.33, 0.67) is VolatilityRegime.HIGH
    assert trend_regime_series(np.array([np.nan, 10, 30]), 20) == [None, "RANGE", "TREND"]
    vol = volatility_regime_series(np.array([np.nan, 1.0, 2.0, 0.5]), 3, 0.33, 0.67)
    assert vol == [None, "HIGH", "HIGH", "NORMAL"]  # 1/3 is not below 0.33
    assert volatility_regime_series(np.array([2.0, 1.0, 0.5]), 3, 0.34, 0.67)[-1] == "LOW"


# ----------------------------------------------------------------- agent


def series(n: int, step: float, *, wiggle: float = 0.6, volume: bool = True) -> list[PriceBar]:
    bars = []
    prev = 100.0
    for i in range(n):
        close = 100 + step * i + wiggle * math.sin(i / 3.0)
        o = prev
        bars.append(
            PriceBar(
                ts=T0 + timedelta(days=i),
                open=Decimal(f"{o:.5f}"),
                high=Decimal(f"{max(o, close) + 0.4:.5f}"),
                low=Decimal(f"{min(o, close) - 0.4:.5f}"),
                close=Decimal(f"{close:.5f}"),
                volume=(1000 + (i % 5) * 300) if volume else None,
            )
        )
        prev = close
    return bars


def run(
    bars: list[PriceBar],
    asset: AssetClass = AssetClass.FX,
    missing: int = 0,
    as_of: datetime | None = None,
):  # type: ignore[no-untyped-def]
    inp = TechnicalInput(
        symbol="EUR_USD" if asset is AssetClass.FX else "ACME",
        as_of=as_of or bars[-1].ts + timedelta(days=1),
        asset_class=asset,
        timeframe=Timeframe.D1,
    )
    snap = TechnicalSnapshot(
        bars=bars,
        source="fake",
        adjusted=asset is AssetClass.STOCK,
        price_decimals=5,
        volume_type=VolumeType.TICK if asset is AssetClass.FX else VolumeType.REAL,
        missing_bars_in_window=missing,
        session_keys=[b.ts.date().isoformat() for b in bars],
    )
    return TechnicalAgent(CFG).run(inp, snap)


def test_uptrend_is_bullish_with_reasoning() -> None:
    out = run(series(300, 0.25, wiggle=2.0))
    assert out.trend is Trend.UPTREND
    assert out.technical_bias is Bias.BULLISH
    assert 0 < out.confidence <= 1
    assert out.directional_score > CFG.bias_threshold
    assert 0.0 <= out.momentum_score <= 1.0
    assert any(r.startswith("RSI(14) = ") for r in out.reasoning)
    assert any(r.startswith("ADX(14) = ") for r in out.reasoning)
    assert out.volume_analysis is None
    assert any("tick volume" in w for w in out.warnings)
    assert out.support_levels
    assert all(lv.price < out.last_close for lv in out.support_levels)
    assert all(lv.price > out.last_close for lv in out.resistance_levels)
    assert set(out.score_components) == {"trend", "structure", "momentum"}
    json.loads(out.model_dump_json())  # finite, serialisable


def test_downtrend_is_bearish_and_stock_volume_analysis() -> None:
    out = run(series(300, -0.25, wiggle=2.0), asset=AssetClass.STOCK)
    assert out.trend is Trend.DOWNTREND
    assert out.technical_bias is Bias.BEARISH
    va = out.volume_analysis
    assert va is not None
    assert va.relative_volume is not None
    assert va.vwap is not None
    assert va.close_vs_vwap in ("ABOVE", "BELOW", "AT")
    assert "volume" in out.score_components
    assert any("VWAP" in r for r in out.reasoning)


def test_smooth_trend_has_no_swings_and_gaps_reduce_confidence() -> None:
    smooth = run(series(300, 0.25, wiggle=0.0))
    assert smooth.market_structure.label is StructureLabel.INSUFFICIENT
    assert smooth.support_levels == []
    assert any("swings" in w for w in smooth.warnings)
    clean = run(series(300, 0.25))
    gappy = run(series(300, 0.25), missing=15)
    assert gappy.confidence < clean.confidence
    assert any("missing bar" in w for w in gappy.warnings)


def test_deterministic() -> None:
    bars = series(260, 0.1)
    assert run(bars).model_dump_json() == run(bars).model_dump_json()


def test_guards() -> None:
    with pytest.raises(InsufficientDataError):
        run(series(100, 0.1))
    bars = series(260, 0.1)
    with pytest.raises(ValueError, match="after as_of"):
        run(bars, as_of=bars[-2].ts)
    with pytest.raises(ValueError, match="sorted"):
        run(list(reversed(bars)), as_of=bars[0].ts + timedelta(days=1000))


def test_no_volume_stock() -> None:
    out = run(series(260, 0.2, volume=False), asset=AssetClass.STOCK)
    assert out.volume_analysis is not None
    assert out.volume_analysis.relative_volume is None
    assert out.volume_analysis.vwap is None
