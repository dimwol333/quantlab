"""Bar validation rules (pure functions)."""

from __future__ import annotations

from decimal import Decimal

from app.agents.market_data.models import RawBar


def _ohlc_reasons(prefix: str, o: Decimal, h: Decimal, low: Decimal, c: Decimal) -> list[str]:
    reasons: list[str] = []
    for name, value in (("open", o), ("high", h), ("low", low), ("close", c)):
        if value <= 0:  # NaN/inf are rejected earlier by the RawBar model
            reasons.append(f"{prefix}{name}_not_positive")
    if reasons:
        return reasons
    if h < max(o, c):
        reasons.append(f"{prefix}high_below_max_open_close")
    if low > min(o, c):
        reasons.append(f"{prefix}low_above_min_open_close")
    if h < low:
        reasons.append(f"{prefix}high_below_low")
    return reasons


def validate_bar(bar: RawBar) -> list[str]:
    """Return the list of rule violations; empty means the bar is valid.

    Rules: prices > 0, high >= max(open, close), low <= min(open, close),
    high >= low, volume >= 0. Adjusted prices, when present, must satisfy the
    same rules and be all-present or all-absent.
    """
    reasons = _ohlc_reasons("", bar.open, bar.high, bar.low, bar.close)
    if bar.volume is not None and bar.volume < 0:
        reasons.append("volume_negative")
    adj = (bar.adj_open, bar.adj_high, bar.adj_low, bar.adj_close)
    present = [v is not None for v in adj]
    if any(present) and not all(present):
        reasons.append("adjusted_prices_incomplete")
    elif all(present):
        assert bar.adj_open is not None
        assert bar.adj_high is not None
        assert bar.adj_low is not None
        assert bar.adj_close is not None
        reasons.extend(
            _ohlc_reasons("adj_", bar.adj_open, bar.adj_high, bar.adj_low, bar.adj_close)
        )
    return reasons
