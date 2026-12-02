from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from app.agents.forecast.agent import ForecastAgent, InsufficientHistoryError
from app.agents.forecast.models import ClassProbs, ForecastInput, ForecastSnapshot
from app.agents.strategy.signal import SignalAgent, SignalInput, SignalSnapshot
from app.core.config import get_yaml_config
from app.core.enums import AssetClass, Timeframe

CFG = get_yaml_config()
T0 = datetime(2018, 1, 1, tzinfo=UTC)


def fsnap(kind: str, n: int = 1200) -> ForecastSnapshot:
    rng = np.random.default_rng(1)
    if kind == "walk":
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    else:
        c = 100 + 5 * np.sin(np.arange(n) / 6) + rng.normal(0, 0.3, n)
    ts = [T0 + timedelta(days=i) for i in range(n)]
    return ForecastSnapshot(
        ts=ts,
        high=(c * 1.004).tolist(),
        low=(c * 0.996).tolist(),
        close=c.tolist(),
        price_decimals=4,
        source="syn",
    )


def finp(snap: ForecastSnapshot, h: int = 5) -> ForecastInput:
    return ForecastInput(
        symbol="X",
        as_of=snap.ts[-1] + timedelta(days=1),
        asset_class=AssetClass.STOCK,
        timeframe=Timeframe.D1,
        horizon=h,
    )


def test_forecast_probabilities_and_language() -> None:
    snap = fsnap("walk")
    out = ForecastAgent(CFG.forecast, CFG.technical).run(finp(snap), snap)
    total = out.bullish_probability + out.bearish_probability + out.neutral_probability
    assert total == pytest.approx(1.0, abs=1e-6)
    assert out.expected_range["p10"] < out.expected_range["p50"] < out.expected_range["p90"]
    assert out.evaluation_origins == CFG.forecast.evaluation.origins
    assert len(out.reliability_curve) == CFG.forecast.calibration.bins
    assert out.brier_score is not None
    assert out.brier_reference is not None
    assert {m.name for m in out.models} == {"baseline", "garch", "bootstrap"}
    assert next(m for m in out.models if m.name == "baseline").kept
    text = " ".join(out.statements).lower()
    assert "probability of" in text
    assert " will " not in f" {text} "
    assert 0 <= out.confidence <= 1
    assert out.horizon == 5
    again = ForecastAgent(CFG.forecast, CFG.technical).run(finp(snap), snap)
    assert again.model_dump_json() == out.model_dump_json()


def test_models_worse_than_baseline_are_dropped() -> None:
    snap = fsnap("revert")
    out = ForecastAgent(CFG.forecast, CFG.technical).run(finp(snap), snap)
    base = next(m for m in out.models if m.name == "baseline")
    for m in out.models:
        if m.name != "baseline" and m.brier_score is not None:
            assert m.kept == (m.brier_score <= base.brier_score)  # type: ignore[operator]
    assert any(not m.kept and "worse than baseline" in m.note for m in out.models)
    assert out.confidence > 0


def test_too_few_origins_uses_baseline_only_and_guards() -> None:
    cfg = CFG.forecast.model_copy(
        update={"evaluation": CFG.forecast.evaluation.model_copy(update={"origins": 5})}
    )
    snap = fsnap("walk", n=600)
    out = ForecastAgent(cfg, CFG.technical).run(finp(snap), snap)
    assert [m.name for m in out.models if m.kept] == ["baseline"]
    assert not out.calibrated
    assert any("baseline model only" in w for w in out.warnings)
    with pytest.raises(InsufficientHistoryError):
        ForecastAgent(CFG.forecast, CFG.technical).run(
            finp(fsnap("walk", n=100)), fsnap("walk", n=100)
        )
    late = finp(snap).model_copy(update={"as_of": snap.ts[-5]})
    with pytest.raises(ValueError, match="after as_of"):
        ForecastAgent(CFG.forecast, CFG.technical).run(late, snap)
    with pytest.raises(ValueError, match="sum to 1"):
        ClassProbs(bullish=0.5, bearish=0.5, neutral=0.5)


# ----------------------------------------------------------------- signal


def ssnap(close: list[float]) -> SignalSnapshot:
    c = np.array(close)
    o = np.concatenate([[c[0]], c[:-1]])
    return SignalSnapshot(
        ts=[T0 + timedelta(days=i) for i in range(len(c))],
        open=o.tolist(),
        high=(np.maximum(o, c) + 0.1).tolist(),
        low=(np.minimum(o, c) - 0.1).tolist(),
        close=c.tolist(),
    )


def sinp(snap: SignalSnapshot, **params: object) -> SignalInput:
    return SignalInput(
        symbol="X",
        as_of=snap.ts[-1] + timedelta(hours=1),
        asset_class=AssetClass.STOCK,
        timeframe=Timeframe.D1,
        strategy="ma_crossover_atr",
        params={"fast": 2, "slow": 5, "atr_period": 3, "atr_mult": 3.0, **params},
        backtest_id=uuid.uuid4(),
        backtest_status="VALIDATED",
        deflated_sharpe=0.97,
    )


def test_signal_states() -> None:
    base = [10.0] * 12
    fresh = ssnap([*base, 12.0])  # up-cross on the last bar
    out = SignalAgent().run(sinp(fresh), fresh)
    assert (out.direction, out.state, out.age_bars) == ("LONG", "FRESH", 0)
    assert out.stop_distance
    assert out.signal_bar_ts == fresh.ts[-1]
    active = ssnap([*base, 12.0, 12.5, 13.0, 13.5])
    out = SignalAgent().run(sinp(active), active)
    assert (out.direction, out.state, out.age_bars) == ("LONG", "ACTIVE", 3)
    flat = ssnap(base)
    assert SignalAgent().run(sinp(flat), flat).state == "NONE"
    stopped = ssnap([*base, 12.0, 12.2, 8.0, 8.0])  # opened at 12.0's next open, then stopped
    out = SignalAgent().run(sinp(stopped, atr_mult=0.5), stopped)
    assert (
        out.direction in ("NONE", "SHORT") and out.state != "ACTIVE"
    ) or out.direction == "SHORT"
    with pytest.raises(ValueError, match="not enough"):
        SignalAgent().run(sinp(ssnap([1.0, 2.0])), ssnap([1.0, 2.0]))
    with pytest.raises(ValueError, match="after as_of"):
        SignalAgent().run(sinp(fresh).model_copy(update={"as_of": fresh.ts[0]}), fresh)


def test_sweep_signal_carries_its_take_profit_target() -> None:
    c = [100 + 5 * math.sin(2 * math.pi * k / 20) for k in range(70)]
    o = [c[0], *c[:-1]]
    h = [max(a, b) + 0.3 for a, b in zip(o, c, strict=True)]
    lo = [min(a, b) - 0.3 for a, b in zip(o, c, strict=True)]

    def snap(extra: list[tuple[float, float, float, float]]) -> SignalSnapshot:
        rows = list(zip(o, h, lo, c, strict=True)) + extra
        return SignalSnapshot(
            ts=[T0 + timedelta(days=i) for i in range(len(rows))],
            open=[r[0] for r in rows],
            high=[r[1] for r in rows],
            low=[r[2] for r in rows],
            close=[r[3] for r in rows],
        )

    sweep = (104.0, 106.5, 103.5, 104.0)  # buyside sweep: short
    params = {"range_period": 40, "swing": 2}
    fresh = snap([sweep])
    inp = sinp(fresh).model_copy(update={"strategy": "liquidity_sweep", "params": params})
    out = SignalAgent().run(inp, fresh)
    assert (out.direction, out.state) == ("SHORT", "FRESH")
    assert out.target_distance is not None
    assert out.target_distance > out.stop_distance  # type: ignore[operator]

    active = snap([sweep, (103.8, 104.2, 102.9, 103.0)])
    inp = sinp(active).model_copy(update={"strategy": "liquidity_sweep", "params": params})
    out2 = SignalAgent().run(inp, active)
    assert (out2.direction, out2.state) == ("SHORT", "ACTIVE")
    # like the stop, the target distance is applied from the fill price
    assert out2.target_distance == pytest.approx(out.target_distance)

    # strategies without fixed targets leave it empty
    base = ssnap([10.0] * 12 + [12.0])
    assert SignalAgent().run(sinp(base), base).target_distance is None
