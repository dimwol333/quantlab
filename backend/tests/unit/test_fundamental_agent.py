from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from app.agents.fundamental.agent import (
    FundamentalAgent,
    LookaheadError,
    annual_series,
    as_known,
    rate_decisions,
)
from app.agents.fundamental.models import (
    FactPoint,
    FundamentalInput,
    FxFundamentalSnapshot,
    MacroPoint,
    PricePoint,
    StanceLabel,
    StockFundamentalSnapshot,
)
from app.core.config import get_yaml_config
from app.core.enums import AssetClass, Bias

CFG = get_yaml_config()
AGENT = FundamentalAgent(CFG.fundamental, CFG.macro)


def dt(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, 23, 59, tzinfo=UTC)


def fact(
    concept: str,
    end: date,
    value: float,
    filed: datetime,
    accn: str,
    *,
    start: date | None = "auto",
    form: str = "10-K",
    unit: str = "USD",
) -> FactPoint:  # type: ignore[assignment]
    if start == "auto":
        start = date(end.year, 1, 1)
    return FactPoint(
        concept=concept,
        unit=unit,
        period_start=start,
        period_end=end,
        form=form,
        value=Decimal(str(value)),
        accession=accn,
        filed_at=filed,
    )


REVENUE = {2018: 100.0, 2019: 110.0, 2020: 121.0, 2021: 133.1, 2022: 146.41, 2023: 175.0}


def company(revenue: dict[int, float] = REVENUE) -> list[FactPoint]:
    """10-K for FY t filed Feb 15 t+1 with current + prior year. 2:1 split before FY2022 10-K."""
    facts: list[FactPoint] = []
    years = sorted(revenue)
    for t in [*years[1:], years[0]]:
        filed = dt(t + 1, 2, 15)
        accn = f"0000-{t}"
        shares = 20.0 if t >= 2022 else 10.0
        for y in (t, t - 1):
            if y not in revenue:
                continue
            end = date(y, 12, 31)
            rev = revenue[y]
            ni = rev * (0.12 if y == 2023 else 0.10)
            facts += [
                fact("us-gaap:Revenues", end, rev, filed, accn),
                fact("us-gaap:NetIncomeLoss", end, ni, filed, accn),
                fact(
                    "us-gaap:EarningsPerShareDiluted",
                    end,
                    round(ni / shares, 6),
                    filed,
                    accn,
                    unit="USD/shares",
                ),
                fact(
                    "us-gaap:NetCashProvidedByUsedInOperatingActivities",
                    end,
                    rev * 0.15,
                    filed,
                    accn,
                ),
                fact(
                    "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment",
                    end,
                    rev * 0.05,
                    filed,
                    accn,
                ),
                fact("us-gaap:OperatingIncomeLoss", end, rev * 0.15, filed, accn),
                fact("us-gaap:DepreciationDepletionAndAmortization", end, 5.0, filed, accn),
                fact(
                    "us-gaap:StockholdersEquity",
                    end,
                    50.0 + 10 * (y - 2017),
                    filed,
                    accn,
                    start=None,
                ),
                fact("us-gaap:LongTermDebt", end, 20.0, filed, accn, start=None),
                fact(
                    "us-gaap:CashAndCashEquivalentsAtCarryingValue",
                    end,
                    10.0,
                    filed,
                    accn,
                    start=None,
                ),
            ]
        facts.append(
            fact(
                "dei:EntityCommonStockSharesOutstanding",
                date(t + 1, 1, 31),
                shares,
                filed,
                accn,
                start=None,
                unit="shares",
            )
        )
    return facts


PRICES = [
    PricePoint(ts=datetime(y, 12, 31, 21, tzinfo=UTC), close=Decimal(str(10 + y - 2018)))
    for y in range(2018, 2024)
] + [PricePoint(ts=datetime(2024, 3, 28, 20, tzinfo=UTC), close=Decimal("20"))]


def stock(
    as_of: datetime, facts: list[FactPoint] | None = None, prices: list[PricePoint] | None = None
):  # type: ignore[no-untyped-def]
    facts = company() if facts is None else facts
    prices = PRICES if prices is None else prices
    inp = FundamentalInput(symbol="ACME", as_of=as_of, asset_class=AssetClass.STOCK)
    snap = StockFundamentalSnapshot(
        facts=[f for f in facts if f.filed_at <= as_of], prices=[p for p in prices if p.ts <= as_of]
    )
    return AGENT.run(inp, snap)


def test_stock_metrics_and_factors() -> None:
    out = stock(dt(2024, 4, 1))
    m = out.metrics
    assert out.fiscal_period_end == date(2023, 12, 31)
    assert out.latest_filing == "0000-2023"
    assert m["revenue_growth_yoy"] == pytest.approx(175 / 146.41 - 1)
    # EPS growth from the same (post-split) filing equals net income growth
    assert m["eps_growth_yoy"] == pytest.approx((175 * 0.12) / (146.41 * 0.10) - 1, rel=1e-5)
    assert m["fcf_margin"] == pytest.approx(0.10)
    assert m["net_margin"] == pytest.approx(0.12)
    assert m["debt_to_equity"] == pytest.approx(20 / 110)
    assert m["roe"] == pytest.approx(21 / 105)
    assert m["pe_ratio"] == pytest.approx(20 / 1.05)
    assert m["ev_to_ebitda"] == pytest.approx((20 * 20 + 20 - 10) / (175 * 0.15 + 5))
    bull = {f.metric for f in out.bullish_factors}
    neutral = {f.metric for f in out.neutral_factors}
    assert {"revenue_growth_yoy", "net_margin", "debt_to_equity", "roe"} <= bull
    assert "fcf_margin" in neutral
    f = next(f for f in out.bullish_factors if f.metric == "revenue_growth_yoy")
    assert f.source == "sec_edgar:0000-2023"
    assert f.as_of == datetime(2023, 12, 31, tzinfo=UTC)
    assert "median" in f.detail
    assert out.fundamental_bias is Bias.BULLISH
    assert 0 < out.confidence_score <= 1
    assert out.coverage == pytest.approx(
        len(out.bullish_factors + out.bearish_factors + out.neutral_factors) / 8
    )


def test_point_in_time_uses_only_filed_data() -> None:
    before = stock(dt(2023, 1, 10))  # FY2022 10-K not filed yet
    assert before.fiscal_period_end == date(2021, 12, 31)
    with pytest.raises(LookaheadError):
        AGENT.run(
            FundamentalInput(symbol="ACME", as_of=dt(2020, 1, 1), asset_class=AssetClass.STOCK),
            StockFundamentalSnapshot(facts=company(), prices=[]),
        )
    with pytest.raises(LookaheadError):
        AGENT.run(
            FundamentalInput(symbol="ACME", as_of=dt(2020, 1, 1), asset_class=AssetClass.STOCK),
            StockFundamentalSnapshot(facts=[], prices=PRICES),
        )


def test_restatement_known_only_after_amendment() -> None:
    facts = [
        *company(),
        fact(
            "us-gaap:Revenues",
            date(2021, 12, 31),
            140.0,
            dt(2022, 6, 1),
            "0000-2021A",
            form="10-K/A",
        ),
    ]
    s = annual_series([f for f in facts if f.filed_at <= dt(2022, 3, 1)], ["us-gaap:Revenues"])
    assert s[date(2021, 12, 31)].value == 133.1
    s2 = annual_series([f for f in facts if f.filed_at <= dt(2022, 7, 1)], ["us-gaap:Revenues"])
    assert s2[date(2021, 12, 31)].value == 140.0


def test_concept_priority_and_quarterly_excluded() -> None:
    facts = [
        fact("us-gaap:SalesRevenueNet", date(2017, 12, 31), 90.0, dt(2018, 2, 1), "a"),
        fact("us-gaap:Revenues", date(2017, 12, 31), 91.0, dt(2018, 2, 1), "a"),
        fact(
            "us-gaap:Revenues",
            date(2018, 3, 31),
            20.0,
            dt(2018, 5, 1),
            "q",
            start=date(2018, 1, 1),
            form="10-Q",
        ),
    ]
    s = annual_series(facts, ["us-gaap:Revenues", "us-gaap:SalesRevenueNet"])
    assert list(s) == [date(2017, 12, 31)]
    assert s[date(2017, 12, 31)].value == 91.0


def test_negative_growth_always_bearish_and_stale_filing() -> None:
    falling = {2018: 100.0, 2019: 110.0, 2020: 121.0, 2021: 133.1, 2022: 146.41, 2023: 120.0}
    out = stock(dt(2025, 12, 1), facts=company(falling), prices=[])
    assert "revenue_growth_yoy" in {f.metric for f in out.bearish_factors}
    assert any("freshness" in w for w in out.warnings)
    assert any("no price history" in w for w in out.warnings)
    assert out.metrics["pe_ratio"] is None


def test_no_facts_gives_neutral_zero_confidence() -> None:
    out = stock(dt(2024, 1, 1), facts=[], prices=[])
    assert out.fundamental_bias is Bias.NEUTRAL
    assert out.confidence_score == 0
    assert out.warnings == ["no annual revenue facts filed by as_of"]


def test_asset_class_mismatch() -> None:
    with pytest.raises(ValueError, match="stock snapshot"):
        AGENT.run(
            FundamentalInput(symbol="EUR_USD", as_of=dt(2024, 1, 1), asset_class=AssetClass.FX),
            StockFundamentalSnapshot(facts=[], prices=[]),
        )
    with pytest.raises(ValueError, match="FX snapshot"):
        AGENT.run(
            FundamentalInput(symbol="ACME", as_of=dt(2024, 1, 1), asset_class=AssetClass.STOCK),
            FxFundamentalSnapshot(base="EUR", quote="USD", observations={}),
        )


# ----------------------------------------------------------------- FX


def mp(sid: str, d: date, v: float, published: datetime | None = None) -> MacroPoint:
    return MacroPoint(
        series_id=sid,
        observation_date=d,
        value=Decimal(str(v)),
        published_at=published or datetime(d.year, d.month, d.day, 23, tzinfo=UTC),
    )


AS_OF = dt(2024, 6, 30)


def fx_obs(stale_eur_unemployment: bool = False) -> dict[str, list[MacroPoint]]:
    eur_u = [
        mp("LRHUTTTTEZM156S", date(2024, 2, 1), 6.5, dt(2024, 3, 5)),
        mp("LRHUTTTTEZM156S", date(2024, 5, 1), 6.4, dt(2024, 6, 5)),
    ]
    if stale_eur_unemployment:
        eur_u = [mp("LRHUTTTTEZM156S", date(2023, 1, 1), 6.5, dt(2023, 2, 5))]
    return {
        "DFEDTARU": [
            mp("DFEDTARU", date(2023, 7, 26), 5.25),
            mp("DFEDTARU", date(2023, 7, 27), 5.5),
            mp("DFEDTARU", date(2024, 6, 28), 5.5),
        ],
        "ECBDFR": [
            mp("ECBDFR", date(2024, 6, 11), 4.0),
            mp("ECBDFR", date(2024, 6, 12), 3.75),
            mp("ECBDFR", date(2024, 6, 28), 3.75),
        ],
        "CPIAUCSL": [
            mp("CPIAUCSL", date(2023, 5, 1), 300.0, dt(2023, 6, 12)),
            mp("CPIAUCSL", date(2024, 5, 1), 310.0, dt(2024, 6, 12)),
            mp("CPIAUCSL", date(2024, 5, 1), 310.2, dt(2024, 6, 20)),
        ],
        "CP0000EZ19M086NEST": [
            mp("CP0000EZ19M086NEST", date(2023, 5, 1), 120.0, dt(2023, 6, 1)),
            mp("CP0000EZ19M086NEST", date(2024, 5, 1), 123.0, dt(2024, 6, 1)),
        ],
        "GDPC1": [
            mp("GDPC1", date(2023, 1, 1), 100.0, dt(2023, 4, 27)),
            mp("GDPC1", date(2024, 1, 1), 103.0, dt(2024, 4, 25)),
        ],
        "CLVMNACSCAB1GQEA19": [
            mp("CLVMNACSCAB1GQEA19", date(2023, 1, 1), 100.0, dt(2023, 4, 30)),
            mp("CLVMNACSCAB1GQEA19", date(2024, 1, 1), 100.5, dt(2024, 4, 30)),
        ],
        "UNRATE": [
            mp("UNRATE", date(2024, 2, 1), 3.9, dt(2024, 3, 8)),
            mp("UNRATE", date(2024, 5, 1), 4.0, dt(2024, 6, 7)),
        ],
        "LRHUTTTTEZM156S": eur_u,
        "DGS2": [mp("DGS2", date(2024, 6, 28), 4.71)],
    }


def fx(obs: dict[str, list[MacroPoint]], base: str = "USD", quote: str = "EUR"):  # type: ignore[no-untyped-def]
    inp = FundamentalInput(symbol=f"{base}_{quote}", as_of=AS_OF, asset_class=AssetClass.FX)
    return AGENT.run(inp, FxFundamentalSnapshot(base=base, quote=quote, observations=obs))


def test_fx_pair_factors() -> None:
    out = fx(fx_obs())
    usd, eur = out.currencies["USD"], out.currencies["EUR"]  # type: ignore[index]
    assert usd.central_bank_stance is StanceLabel.TIGHTENING
    assert eur.central_bank_stance is StanceLabel.EASING
    assert usd.cpi_yoy == pytest.approx(100 * (310.2 / 300 - 1))  # latest vintage at as_of
    assert eur.gdp_growth == pytest.approx(0.5)
    assert usd.unemployment_3m_change == pytest.approx(0.1)
    assert eur.yield_2y is None
    bull = {f.metric for f in out.bullish_factors}
    assert bull == {"rate_differential", "central_bank_stance", "gdp_growth_differential"}
    assert {f.metric for f in out.neutral_factors} == {"unemployment_change_differential"}
    assert out.metrics["rate_differential"] == pytest.approx(1.75)
    assert out.metrics["inflation_differential"] == pytest.approx(usd.cpi_yoy - eur.cpi_yoy)
    assert any("not scored" in r for r in out.reasoning)
    assert any("yield_spread_2y: unavailable" in w for w in out.warnings)
    assert out.score == pytest.approx(0.75)
    assert out.coverage == pytest.approx(4 / 6)
    assert out.fundamental_bias is Bias.BULLISH
    inverse = fx(fx_obs(), base="EUR", quote="USD")
    assert inverse.fundamental_bias is Bias.BEARISH


def test_fx_stale_series_excluded_and_lookahead() -> None:
    out = fx(fx_obs(stale_eur_unemployment=True))
    assert out.currencies["EUR"].unemployment is None  # type: ignore[index]
    assert any("older than" in w for w in out.warnings)
    obs = fx_obs()
    obs["UNRATE"].append(mp("UNRATE", date(2024, 6, 1), 4.1, dt(2024, 7, 5)))
    with pytest.raises(LookaheadError):
        fx(obs)


def test_fx_unknown_currency_and_missing_series() -> None:
    out = fx({}, base="USD", quote="CHF")
    assert any("CHF: no macro series configured" in w for w in out.warnings)
    assert any("no data for DFEDTARU" in w for w in out.warnings)
    assert out.confidence_score == 0


def test_as_known_and_rate_decisions() -> None:
    pts = [
        mp("X", date(2024, 1, 1), 1.0, dt(2024, 2, 1)),
        mp("X", date(2024, 1, 1), 1.5, dt(2024, 3, 1)),
        mp("X", date(2024, 2, 1), 2.0, dt(2024, 3, 1)),
    ]
    assert as_known(pts, dt(2024, 2, 15)) == [(date(2024, 1, 1), 1.0)]
    assert as_known(pts, dt(2024, 3, 2)) == [(date(2024, 1, 1), 1.5), (date(2024, 2, 1), 2.0)]
    decisions = rate_decisions(
        [
            (date(2024, 1, 1), 1.0),
            (date(2024, 2, 1), 1.0),
            (date(2024, 3, 1), 0.75),
            (date(2024, 4, 1), 1.0),
        ]
    )
    assert [d.direction for d in decisions] == ["CUT", "HIKE"]
