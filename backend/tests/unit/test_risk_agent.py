from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.agents.risk.agent import RiskAgent, correlation
from app.agents.risk.models import DailyClose, OpenPosition, RiskInput, RiskSnapshot
from app.agents.risk.sizing import ConversionError, conversion_rate, pip_size, units_for_risk
from app.core.config import UnitRule, get_yaml_config
from app.core.enums import AssetClass, Direction

CFG = get_yaml_config().risk
AS_OF = datetime(2024, 6, 3, tzinfo=UTC)
D = Decimal
RATES = {"EUR_USD": D("1.08"), "USD_JPY": D("150"), "GBP_USD": D("1.25")}


def test_pip_size_and_conversion() -> None:
    assert pip_size("JPY") == D("0.01")
    assert pip_size("USD") == D("0.0001")
    assert conversion_rate("USD", "USD", RATES) == 1
    assert conversion_rate("EUR", "USD", RATES) == D("1.08")
    assert conversion_rate("JPY", "USD", RATES) == 1 / D("150")
    assert conversion_rate("JPY", "EUR", RATES) == (1 / D("150")) * (1 / D("1.08"))
    with pytest.raises(ConversionError):
        conversion_rate("CHF", "USD", RATES)


def test_units_for_risk() -> None:
    rule = UnitRule(step=1000, min=1000)
    assert units_for_risk(D(1000), D("0.0050"), D(1), rule) == 200_000
    assert units_for_risk(D(1000), D("0.0070"), D(1), rule) == 142_000
    assert units_for_risk(D(3), D("0.0050"), D(1), rule) == 0  # below one micro lot
    assert units_for_risk(D(100), D(0), D(1), rule) == 0
    assert units_for_risk(D(100), D("3"), D(1), UnitRule(step=1, min=1)) == 33


def snap(**kw: object) -> RiskSnapshot:
    base = {
        "account_equity": D(100_000),
        "peak_equity": D(100_000),
        "account_currency": "USD",
        "base_currency": None,
        "quote_currency": "USD",
        "sector": "Tech",
        "open_positions": [],
        "fx_rates": RATES,
        "daily_closes": {},
    }
    base.update(kw)
    return RiskSnapshot(**base)  # type: ignore[arg-type]


def stock_inp(**kw: object) -> RiskInput:
    base = {
        "symbol": "AAPL",
        "as_of": AS_OF,
        "asset_class": AssetClass.STOCK,
        "direction": Direction.LONG,
        "entry_price": D("190"),
        "atr": D("4"),
    }
    base.update(kw)
    return RiskInput(**base)  # type: ignore[arg-type]


def test_stock_atr_sizing_targets_and_approval() -> None:
    out = RiskAgent(CFG).run(stock_inp(structure_target=D("210")), snap())
    # stop = 190 - 2 x 4 = 182; budget 1,000; 1000 / 8 = 125 shares
    assert out.stop_loss == D("182")
    assert out.stop_method == "atr"
    assert out.units == 125
    assert out.actual_risk_amount == D("1000.00")
    assert out.actual_risk_fraction == 0.01
    assert [t.label for t in out.take_profit_targets] == ["1R", "2R", "structure"]
    assert out.take_profit_targets[1].price == D("206")
    assert out.risk_reward_ratio == 2.5
    assert out.rr_basis == "structure"
    assert out.approved
    assert not out.drawdown_breached
    assert out.lots is None
    names = {c.name for c in out.limit_checks}
    assert "max_sector_exposure" in names
    assert "max_currency_exposure" not in names


def test_fx_jpy_pair_lots_and_pip_value() -> None:
    inp = RiskInput(
        symbol="USD_JPY",
        as_of=AS_OF,
        asset_class=AssetClass.FX,
        direction=Direction.SHORT,
        entry_price=D("150.00"),
        stop_price=D("151.00"),
    )
    out = RiskAgent(CFG).run(inp, snap(base_currency="USD", quote_currency="JPY", sector=None))
    # risk 1,000 USD = 150,000 JPY; 1.00 stop -> 150,000 units
    assert out.units == 150_000
    assert out.lots == 1.5
    assert out.pip_value_per_lot == D("6.67")  # 0.01 x 100,000 JPY / 150
    assert out.actual_risk_amount == D("1000.00")
    assert out.rr_basis == "r_multiple"
    assert out.risk_reward_ratio == 2.0
    assert any(c.name == "max_currency_exposure" for c in out.limit_checks)


def test_gold_sizes_in_ounces_with_metal_lots() -> None:
    inp = RiskInput(
        symbol="XAU_USD",
        as_of=AS_OF,
        asset_class=AssetClass.FX,
        direction=Direction.LONG,
        entry_price=D("2400.00"),
        stop_price=D("2370.00"),
    )
    rates = {**RATES, "XAU_USD": D("2400")}  # the service adds every FX symbol's last close
    out = RiskAgent(CFG).run(
        inp, snap(base_currency="XAU", quote_currency="USD", sector=None, fx_rates=rates)
    )
    # risk 1,000 USD / 30 USD per ounce = 33.3 -> 33 oz (1-ounce steps, not 1,000-unit micro lots)
    assert out.units == 33
    assert out.lots == 0.33  # 100 oz per lot
    assert out.pip_value_per_lot == D("1.00")  # 0.01 x 100 oz
    assert out.actual_risk_amount == D("990.00")
    assert out.approved
    exposure = next(c for c in out.limit_checks if c.name == "max_currency_exposure")
    assert exposure.value == pytest.approx(33 * 2400 / 100_000)


def test_limit_breaches() -> None:
    agent = RiskAgent(CFG)
    dd = agent.run(stock_inp(), snap(account_equity=D(85_000), peak_equity=D(100_000)))
    assert dd.drawdown_breached
    assert not dd.approved
    pos = OpenPosition(
        symbol="MSFT",
        asset_class=AssetClass.STOCK,
        direction=Direction.LONG,
        units=2000,
        entry_price=D("400"),
        stop_price=D("370"),
        current_price=D("400"),
        sector="Tech",
        quote_currency="USD",
    )
    out = agent.run(stock_inp(), snap(open_positions=[pos]))
    failed = {c.name for c in out.limit_checks if not c.passed}
    assert failed == {"max_total_open_risk", "max_sector_exposure"}  # 60k open risk, 800k notional
    in_profit = pos.model_copy(update={"stop_price": D("410"), "units": 10})
    assert agent.run(stock_inp(), snap(open_positions=[in_profit])).approved
    tiny = agent.run(stock_inp(entry_price=D("5000"), atr=D("2000")), snap())
    assert tiny.units == 0
    assert not tiny.approved
    with pytest.raises(ValueError, match="conversion"):
        agent.run(
            stock_inp(), snap(open_positions=[pos.model_copy(update={"quote_currency": "CHF"})])
        )
    with pytest.raises(ValueError, match="rate path"):
        agent.run(stock_inp(), snap(quote_currency="CHF"))
    with pytest.raises(ValueError, match="at or below zero"):
        agent.run(stock_inp(entry_price=D("5"), atr=D("10")), snap())


def closes(
    seed: int, n: int = 70, follow: list[DailyClose] | None = None, flip: bool = False
) -> list[DailyClose]:
    import numpy as np

    rng = np.random.default_rng(seed)
    out, px = [], 100.0
    for i in range(n):
        if follow is not None:
            prev = follow[i - 1].close if i else follow[0].close
            r = follow[i].close / prev - 1
            r = -r if flip else r
        else:
            r = rng.normal(0, 0.01)
        px *= 1 + r
        out.append(DailyClose(day=date(2024, 1, 1) + timedelta(days=i), close=px))
    return out


def test_correlation_limit_is_direction_aware() -> None:
    a = closes(1)
    b = closes(2, follow=a)
    corr, n = correlation(a, b, 60)
    assert corr is not None
    assert corr > 0.99
    assert n == 60
    assert correlation(a, [], 60) == (None, 0)
    flat = [DailyClose(day=c.day, close=1.0) for c in a]
    assert correlation(a, flat, 60)[0] is None
    pos = OpenPosition(
        symbol="MSFT",
        asset_class=AssetClass.STOCK,
        direction=Direction.LONG,
        units=100,
        entry_price=D("100"),
        stop_price=D("70"),
        current_price=D("100"),
        sector="Other",
        quote_currency="USD",
    )  # 3,000 open risk
    agent = RiskAgent(CFG)
    same = agent.run(stock_inp(), snap(open_positions=[pos], daily_closes={"AAPL": a, "MSFT": b}))
    check = next(c for c in same.limit_checks if c.name == "correlated_risk")
    assert not check.passed
    assert check.value == pytest.approx(0.04)
    hedge = pos.model_copy(update={"direction": Direction.SHORT, "stop_price": D("130")})
    opposite = agent.run(
        stock_inp(), snap(open_positions=[hedge], daily_closes={"AAPL": a, "MSFT": b})
    )
    assert next(c for c in opposite.limit_checks if c.name == "correlated_risk").passed
    short_data = agent.run(
        stock_inp(), snap(open_positions=[pos], daily_closes={"AAPL": a[:10], "MSFT": b[:10]})
    )
    assert any("insufficient data" in w for w in short_data.warnings)


def test_input_validation_and_structure_warning() -> None:
    with pytest.raises(ValueError, match="stop_price or atr"):
        RiskInput(
            symbol="X",
            as_of=AS_OF,
            asset_class=AssetClass.STOCK,
            direction=Direction.LONG,
            entry_price=D(10),
        )
    with pytest.raises(ValueError, match="below entry"):
        stock_inp(stop_price=D("195"))
    with pytest.raises(ValueError, match="below entry"):
        stock_inp(direction=Direction.SHORT, stop_price=D("185"))
    out = RiskAgent(CFG).run(stock_inp(structure_target=D("180")), snap())
    assert out.rr_basis == "r_multiple"
    assert "not beyond" in out.warnings[0]
