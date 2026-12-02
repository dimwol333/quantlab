"""Indicators vs TA-Lib reference values (tests/fixtures/indicator_reference.json)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from app.agents.technical import indicators as ind

REF = json.loads((Path(__file__).parents[1] / "fixtures" / "indicator_reference.json").read_text())


def arr(values: list[float | None]) -> np.ndarray:
    return np.array([np.nan if v is None else v for v in values], dtype=np.float64)


H, L, C = arr(REF["input"]["high"]), arr(REF["input"]["low"]), arr(REF["input"]["close"])


def _cases() -> dict[str, np.ndarray]:
    m = ind.macd(C, 12, 26, 9)
    b = ind.bollinger(C, 20, 2.0)
    a = ind.adx(H, L, C, 14)
    return {
        "sma_20": ind.sma(C, 20),
        "ema_20": ind.ema(C, 20),
        "rsi_14": ind.rsi(C, 14),
        "atr_14": ind.atr(H, L, C, 14),
        "adx_14": a.adx,
        "plus_di_14": a.plus_di,
        "minus_di_14": a.minus_di,
        "bb_upper": b.upper,
        "bb_middle": b.middle,
        "bb_lower": b.lower,
        "macd": m.macd,
        "macd_signal": m.signal,
        "macd_hist": m.histogram,
    }


CASES = _cases()


@pytest.mark.parametrize("name", sorted(CASES))
def test_matches_talib_everywhere_talib_has_a_value(name: str) -> None:
    ref = arr(REF[name])
    mine = CASES[name]
    valid = ~np.isnan(ref)
    assert valid.sum() > 400
    assert not np.isnan(mine[valid]).any(), "missing values where TA-Lib has them"
    np.testing.assert_allclose(mine[valid], ref[valid], rtol=0, atol=1e-8)
    if name != "macd":  # our MACD line starts at bar slow-1, before TA-Lib's combined output
        assert np.isnan(mine[~valid]).all(), "values during TA-Lib warm-up"


def test_reference_source_recorded() -> None:
    assert REF["source"].startswith("TA-Lib")


def test_short_inputs_are_all_nan() -> None:
    x = np.arange(5, dtype=np.float64) + 1
    assert np.isnan(ind.sma(x, 10)).all()
    assert np.isnan(ind.ema(x, 10)).all()
    assert np.isnan(ind.rsi(x, 14)).all()
    assert np.isnan(ind.atr(x, x, x, 14)).all()
    assert np.isnan(ind.adx(x, x, x, 14).adx).all()
    assert np.isnan(ind.bollinger(x, 10).upper).all()
    assert np.isnan(ind.true_range(x[:1], x[:1], x[:1])).all()
    assert np.isnan(ind.macd(x).macd).all()


def test_rsi_edge_cases() -> None:
    flat = np.full(30, 10.0)
    assert ind.rsi(flat, 14)[-1] == 50.0
    rising = np.arange(30, dtype=np.float64)
    assert ind.rsi(rising, 14)[-1] == 100.0
    assert ind.rsi(rising[::-1].copy(), 14)[-1] == 0.0


def test_ema_skips_leading_nans() -> None:
    x = np.array([np.nan, np.nan, 1.0, 2.0, 3.0, 4.0])
    out = ind.ema(x, 3)
    assert np.isnan(out[:4]).all()
    assert out[4] == 2.0
    assert out[5] == pytest.approx(0.5 * 4 + 0.5 * 2)


def test_vwap_session_and_rolling() -> None:
    h = np.array([11.0, 12.0, 13.0, 21.0])
    lo = np.array([9.0, 10.0, 11.0, 19.0])
    c = np.array([10.0, 11.0, 12.0, 20.0])
    v = np.array([100.0, 300.0, np.nan, 50.0])
    out = ind.vwap_session(h, lo, c, v, ["d1", "d1", "d1", "d2"])
    assert out[0] == 10.0
    assert out[1] == pytest.approx((10 * 100 + 11 * 300) / 400)
    assert np.isnan(out[2])  # no volume on that bar
    assert out[3] == 20.0  # reset at new session
    roll = ind.vwap_rolling(h, lo, c, np.array([100.0, 300.0, 100.0, 0.0]), 2)
    assert np.isnan(roll[0])
    assert roll[1] == pytest.approx((10 * 100 + 11 * 300) / 400)
    assert roll[3] == pytest.approx(12.0)


def test_percentile_rank() -> None:
    assert ind.percentile_rank(np.array([np.nan, 1.0, 2.0, 3.0, 4.0]), 4) == 1.0
    assert ind.percentile_rank(np.array([4.0, 3.0, 2.0, 1.0]), 2) == 0.5
    assert np.isnan(ind.percentile_rank(np.array([np.nan]), 5))
