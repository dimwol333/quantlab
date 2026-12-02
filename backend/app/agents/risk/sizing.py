"""Position sizing and currency conversion (pure, shared with the backtester).

FX conventions: a position of ``u`` units of BASE_QUOTE gains ``u x dP`` in the
QUOTE currency when the price moves by ``dP``. Pip size is 0.01 for JPY-quoted
pairs and 0.0001 otherwise. Converting quote to account currency uses, in
order: the identity, a direct pair (QUOTE_ACCT), an inverse pair (ACCT_QUOTE),
or a cross through USD (for example JPY -> EUR = JPY->USD x USD->EUR).
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_FLOOR, Decimal

from app.core.config import UnitRule


class ConversionError(LookupError):
    """No rate path between two currencies in the supplied rates."""


def pip_size(quote_currency: str) -> Decimal:
    return Decimal("0.01") if quote_currency == "JPY" else Decimal("0.0001")


def _direct(src: str, dst: str, rates: Mapping[str, Decimal]) -> Decimal | None:
    if src == dst:
        return Decimal(1)
    if f"{src}_{dst}" in rates:
        return rates[f"{src}_{dst}"]
    inverse = rates.get(f"{dst}_{src}")
    if inverse is not None and inverse != 0:
        return Decimal(1) / inverse
    return None


def conversion_rate(src: str, dst: str, rates: Mapping[str, Decimal]) -> Decimal:
    """Amount of ``dst`` per one unit of ``src``."""
    direct = _direct(src, dst, rates)
    if direct is not None:
        return direct
    a, b = _direct(src, "USD", rates), _direct("USD", dst, rates)
    if a is not None and b is not None:
        return a * b
    raise ConversionError(f"no FX rate path from {src} to {dst}")


def units_for_risk(
    risk_amount: Decimal, stop_distance: Decimal, quote_to_account: Decimal, rule: UnitRule
) -> int:
    """Largest unit count, rounded down to ``rule.step``, whose stop-out loss is
    at most ``risk_amount`` (account currency). 0 if below ``rule.min``."""
    if risk_amount <= 0 or stop_distance <= 0 or quote_to_account <= 0:
        return 0
    raw = risk_amount / (stop_distance * quote_to_account)
    steps = (raw / rule.step).to_integral_value(rounding=ROUND_FLOOR)
    units = int(steps) * rule.step
    return units if units >= rule.min else 0
