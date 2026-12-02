"""Agent 3 — Fundamental Analysis (point-in-time).

Only data published at or before ``as_of`` may be in the snapshot; the agent
re-checks this and fails on any later record. Restated values are resolved
"as known then": for each period, the value from the latest filing or vintage
published by ``as_of`` is used.

Stocks (SEC XBRL, annual 10-K data)
-----------------------------------
Metrics for the latest fiscal year (FY): revenue growth YoY, diluted EPS growth
YoY, free cash flow (OCF - capex) and FCF margin, ROE (net income / average
equity), debt/equity, net margin, P/E (price / diluted EPS) and EV/EBITDA
(market cap + debt - cash) / (operating income + D&A).

EPS growth takes both years from the same filing, so a stock split between
filings cannot distort it. Each metric is compared with the median of the same
metric over the company's previous ``history_years`` fiscal years (at least 2
values needed). Higher is better except debt/equity, P/E and EV/EBITDA.

* bullish if better than the median by more than ``relative_margin x |median|``
* bearish if worse by more than that margin
* negative revenue growth, negative EPS growth or negative FCF is always bearish

FX pairs (FRED macro, per currency)
-----------------------------------
Base vs quote currency:

* rate differential (+/- threshold)
* 2-year yield spread level and its 3-month change
* relative central-bank stance (TIGHTENING=+1, HOLD=0, EASING=-1)
* GDP growth differential
* differential of the 3-month unemployment change (rising unemployment is bearish)

Stance comes only from the direction of the latest rate decision within
``stance_lookback_days``; there is no forecasting. The inflation differential
is reported as a metric but is not scored: its sign is ambiguous (higher
inflation can mean expected hikes or currency debasement).

Score and confidence (also in docs/scoring.md)
----------------------------------------------
* score s = (n_bullish - n_bearish) / n_evaluated, in [-1, 1]
* bias = BULLISH if s >= t, BEARISH if s <= -t, else NEUTRAL
* coverage = n_evaluated / n_possible (8 for stocks, 6 for FX)
* confidence = |s| x coverage x freshness. For stocks, freshness = 1 while the
  latest 10-K is at most ``stale_filing_days`` old, then decays linearly to 0
  over 365 days. For FX, freshness = 1, because stale series are already
  excluded.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise

from app.agents.base import Agent
from app.agents.fundamental.models import (
    SCHEMA_VERSION,
    CurrencyMacro,
    Factor,
    FactPoint,
    FundamentalInput,
    FundamentalOutput,
    FxFundamentalSnapshot,
    MacroPoint,
    PricePoint,
    RateDecision,
    StanceLabel,
    StockFundamentalSnapshot,
)
from app.core.config import FundamentalConfig, MacroConfig, MacroSeriesConfig
from app.core.enums import AssetClass, Bias

STOCK_METRICS = (
    "revenue_growth_yoy",
    "eps_growth_yoy",
    "fcf_margin",
    "roe",
    "debt_to_equity",
    "net_margin",
    "pe_ratio",
    "ev_to_ebitda",
)
LOWER_IS_BETTER = frozenset({"debt_to_equity", "pe_ratio", "ev_to_ebitda"})
FX_FACTORS = 6


class LookaheadError(ValueError):
    """Snapshot contains data published after as_of."""


def _midnight(d: date) -> datetime:
    return datetime.combine(d, time(0), tzinfo=UTC)


def _bias(score: float, threshold: float) -> Bias:
    if score >= threshold:
        return Bias.BULLISH
    if score <= -threshold:
        return Bias.BEARISH
    return Bias.NEUTRAL


# =============================================================== stocks


@dataclass(frozen=True, slots=True)
class _Val:
    value: float
    accession: str
    filed_at: datetime
    period_end: date


def _is_annual(f: FactPoint) -> bool:
    if not f.form.startswith("10-K"):
        return False
    if f.period_start is None:
        return True
    return 350 <= (f.period_end - f.period_start).days <= 380


def annual_series(facts: Iterable[FactPoint], concepts: list[str]) -> dict[date, _Val]:
    """period_end -> value as last filed; earlier concepts in the list take priority."""
    by_concept: dict[str, dict[date, _Val]] = {}
    for f in facts:
        if f.concept not in concepts or not _is_annual(f):
            continue
        current = by_concept.setdefault(f.concept, {}).get(f.period_end)
        cand = _Val(float(f.value), f.accession, f.filed_at, f.period_end)
        if current is None or (f.filed_at, f.accession) > (current.filed_at, current.accession):
            by_concept[f.concept][f.period_end] = cand
    merged: dict[date, _Val] = {}
    for concept in reversed(concepts):  # higher priority overwrites
        merged.update(by_concept.get(concept, {}))
    return merged


def _near(series: dict[date, _Val], target: date, tolerance_days: int = 20) -> _Val | None:
    best = [v for d, v in series.items() if abs((d - target).days) <= tolerance_days]
    return min(best, key=lambda v: abs((v.period_end - target).days)) if best else None


def _price_at(prices: list[PricePoint], when: datetime) -> float | None:
    eligible = [p for p in prices if p.ts <= when]
    return float(eligible[-1].close) if eligible else None


def _ratio(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


class FundamentalAgent(
    Agent[FundamentalInput, StockFundamentalSnapshot | FxFundamentalSnapshot, FundamentalOutput]
):
    name = "fundamental"
    version = "1.0.0"
    schema_version = SCHEMA_VERSION

    def __init__(self, config: FundamentalConfig, macro: MacroConfig) -> None:
        self.cfg = config
        self.macro = macro

    def run(
        self, inp: FundamentalInput, snapshot: StockFundamentalSnapshot | FxFundamentalSnapshot
    ) -> FundamentalOutput:
        if isinstance(snapshot, StockFundamentalSnapshot):
            if inp.asset_class is not AssetClass.STOCK:
                raise ValueError("stock snapshot for a non-stock symbol")
            return self._stock(inp, snapshot)
        if inp.asset_class is not AssetClass.FX:
            raise ValueError("FX snapshot for a non-FX symbol")
        return self._fx(inp, snapshot)

    # ------------------------------------------------------------------ stocks

    def _stock(self, inp: FundamentalInput, snap: StockFundamentalSnapshot) -> FundamentalOutput:
        late = [f for f in snap.facts if f.filed_at > inp.as_of]
        if late or any(p.ts > inp.as_of for p in snap.prices):
            raise LookaheadError("snapshot contains data published after as_of")
        cfg = self.cfg.stocks
        warnings: list[str] = []
        reasoning: list[str] = []
        prices = sorted(snap.prices, key=lambda p: p.ts)
        series = {
            key: annual_series(snap.facts, concepts) for key, concepts in cfg.concepts.items()
        }
        revenue = series.get("revenue", {})
        if not revenue:
            return self._empty(inp, snap.source, ["no annual revenue facts filed by as_of"])
        fy_ends = sorted(revenue)

        def metrics_for(fy: date, price: float | None, latest: bool) -> dict[str, float | None]:
            prev_fy = _near(revenue, fy - timedelta(days=365))
            rev = revenue[fy].value
            out: dict[str, float | None] = {}
            out["revenue_growth_yoy"] = (
                rev / prev_fy.value - 1 if prev_fy and prev_fy.value > 0 else None
            )
            out["eps_growth_yoy"] = self._eps_growth(
                snap.facts, fy, cfg.concepts.get("eps_diluted", [])
            )
            ni = _near(series.get("net_income", {}), fy)
            ocf = _near(series.get("operating_cash_flow", {}), fy)
            capex = _near(series.get("capex", {}), fy)
            fcf = ocf.value - capex.value if ocf and capex else None
            out["fcf"] = fcf
            out["fcf_margin"] = _ratio(fcf, rev)
            eq = _near(series.get("equity", {}), fy)
            eq_prev = _near(series.get("equity", {}), fy - timedelta(days=365))
            avg_eq = (eq.value + eq_prev.value) / 2 if eq and eq_prev else eq.value if eq else None
            out["roe"] = _ratio(ni.value if ni else None, avg_eq) if avg_eq and avg_eq > 0 else None
            ltd = _near(series.get("long_term_debt", {}), fy)
            cur = _near(series.get("current_debt", {}), fy)
            debt = (
                (ltd.value if ltd else 0.0) + (cur.value if cur else 0.0) if (ltd or cur) else None
            )
            out["debt_to_equity"] = _ratio(debt, eq.value) if eq and eq.value > 0 else None
            out["net_margin"] = _ratio(ni.value if ni else None, rev)
            eps = _near(series.get("eps_diluted", {}), fy)
            out["pe_ratio"] = (
                price / eps.value if price is not None and eps and eps.value > 0 else None
            )
            shares = self._shares(snap.facts, fy, inp.as_of if latest else None)
            op = _near(series.get("operating_income", {}), fy)
            da = _near(series.get("depreciation_amortization", {}), fy)
            cash = _near(series.get("cash", {}), fy)
            ebitda = op.value + da.value if op and da else None
            if price is not None and shares and ebitda and ebitda > 0:
                ev = price * shares + (debt or 0.0) - (cash.value if cash else 0.0)
                out["ev_to_ebitda"] = ev / ebitda
            else:
                out["ev_to_ebitda"] = None
            return out

        latest_fy = fy_ends[-1]
        price_now = _price_at(prices, inp.as_of)
        if price_now is None:
            warnings.append("no price history: P/E and EV/EBITDA unavailable")
        current = metrics_for(latest_fy, price_now, latest=True)
        history: dict[str, list[float]] = {m: [] for m in STOCK_METRICS}
        prior = [
            fy for fy in fy_ends[:-1] if fy >= latest_fy - timedelta(days=366 * cfg.history_years)
        ]
        for fy in prior[-cfg.history_years :]:
            past = metrics_for(
                fy, _price_at(prices, _midnight(fy + timedelta(days=1))), latest=False
            )
            for m in STOCK_METRICS:
                v = past.get(m)
                if v is not None:
                    history[m].append(v)

        filing = revenue[latest_fy]
        src = f"sec_edgar:{filing.accession}"
        bull: list[Factor] = []
        bear: list[Factor] = []
        neutral: list[Factor] = []
        evaluated = 0
        for m in STOCK_METRICS:
            value = current.get(m)
            if value is None:
                warnings.append(f"{m}: not computable from filed data")
                continue
            hist = history[m]
            source = src + ("+ohlcv" if m in ("pe_ratio", "ev_to_ebitda") else "")
            as_of_dt = inp.as_of if m in ("pe_ratio", "ev_to_ebitda") else _midnight(latest_fy)
            always_bear = m in ("revenue_growth_yoy", "eps_growth_yoy") and value < 0
            if m == "fcf_margin" and (current.get("fcf") or 0.0) < 0:
                always_bear = True
            if len(hist) < 2 and not always_bear:
                warnings.append(f"{m}: fewer than 2 prior fiscal years for comparison")
                continue
            evaluated += 1
            median = statistics.median(hist) if len(hist) >= 2 else None
            detail = f"{m} = {value:.4g}"
            if median is not None:
                detail += f" vs own {len(hist)}y median {median:.4g}"
            band = cfg.relative_margin * abs(median) if median is not None else 0.0
            if always_bear:
                bear.append(
                    Factor(
                        metric=m,
                        value=value,
                        as_of=as_of_dt,
                        source=source,
                        detail=detail + " (negative)",
                    )
                )
                continue
            assert median is not None
            better = value < median - band if m in LOWER_IS_BETTER else value > median + band
            worse = value > median + band if m in LOWER_IS_BETTER else value < median - band
            factor = Factor(metric=m, value=value, as_of=as_of_dt, source=source, detail=detail)
            (bull if better else bear if worse else neutral).append(factor)

        reasoning.append(
            f"Latest 10-K period ending {latest_fy} (filing {filing.accession}, filed "
            f"{filing.filed_at.date()}); {len(prior)} prior fiscal year(s) available"
        )
        reasoning.extend(f"BULLISH: {f.detail}" for f in bull)
        reasoning.extend(f"BEARISH: {f.detail}" for f in bear)
        reasoning.extend(f"NEUTRAL: {f.detail}" for f in neutral)

        age = (inp.as_of - filing.filed_at).days
        freshness = (
            1.0
            if age <= cfg.stale_filing_days
            else max(0.0, 1.0 - (age - cfg.stale_filing_days) / 365.0)
        )
        if freshness < 1.0:
            warnings.append(f"latest 10-K is {age} days old; freshness factor {freshness:.2f}")
        metrics = {m: current.get(m) for m in ("fcf", *STOCK_METRICS)}
        return self._finish(
            inp,
            [snap.source] + (["ohlcv"] if prices else []),
            warnings,
            reasoning,
            bull,
            bear,
            neutral,
            evaluated,
            len(STOCK_METRICS),
            freshness,
            cfg.bias_threshold,
            metrics,
            fiscal_period_end=latest_fy,
            latest_filing=filing.accession,
        )

    def _eps_growth(self, facts: list[FactPoint], fy: date, concepts: list[str]) -> float | None:
        """EPS growth with both years taken from the latest filing that reports FY ``fy``."""
        annual = [f for f in facts if f.concept in concepts and _is_annual(f)]
        current = [f for f in annual if f.period_end == fy]
        if not current:
            return None
        filing = max(current, key=lambda f: (f.filed_at, f.accession))
        prev = [
            f
            for f in annual
            if f.accession == filing.accession
            and f.concept == filing.concept
            and 345 <= (fy - f.period_end).days <= 385
        ]
        if not prev or float(prev[0].value) <= 0:
            return None
        return float(filing.value) / float(prev[0].value) - 1

    def _shares(self, facts: list[FactPoint], fy: date, as_of: datetime | None) -> float | None:
        concepts = self.cfg.stocks.concepts.get("shares_outstanding", [])
        pts = [f for f in facts if f.concept in concepts]
        if as_of is None:
            pts = [f for f in pts if fy < f.period_end <= fy + timedelta(days=120)]
        if not pts:
            return None
        return float(max(pts, key=lambda f: (f.period_end, f.filed_at)).value)

    # ------------------------------------------------------------------ fx

    def _currency(
        self, currency: str, snap: FxFundamentalSnapshot, as_of: datetime, warnings: list[str]
    ) -> tuple[CurrencyMacro, dict[str, list[tuple[date, float]]]]:
        cfg = self.macro.currencies.get(currency)
        values: dict[str, float | None] = {}
        dates: dict[str, date] = {}
        known: dict[str, list[tuple[date, float]]] = {}
        series_cfg: dict[str, MacroSeriesConfig] = cfg.series() if cfg else {}
        if cfg is None:
            warnings.append(f"{currency}: no macro series configured")
        for indicator in ("policy_rate", "cpi_yoy", "gdp_growth", "unemployment", "yield_2y"):
            sc = series_cfg.get(indicator)
            if sc is None:
                values[indicator] = None
                if cfg is not None:
                    warnings.append(f"{currency} {indicator}: no free source configured")
                continue
            pts = as_known(snap.observations.get(sc.series_id, []), as_of)
            if not pts:
                values[indicator] = None
                warnings.append(f"{currency} {indicator}: no data for {sc.series_id} at as_of")
                continue
            last_date = pts[-1][0]
            if (as_of.date() - last_date).days > sc.max_age_days:
                values[indicator] = None
                warnings.append(
                    f"{currency} {indicator}: {sc.series_id} last observation {last_date} "
                    f"older than {sc.max_age_days} days; excluded"
                )
                continue
            known[indicator] = pts
            dates[indicator] = last_date
            if sc.transform == "yoy_pct":
                prior = dict(pts).get(_shift_months(last_date, -12))
                values[indicator] = (100.0 * (pts[-1][1] / prior - 1)) if prior else None
                if prior is None:
                    warnings.append(f"{currency} {indicator}: no observation one year earlier")
            else:
                values[indicator] = pts[-1][1]
        unemp_change = None
        if "unemployment" in known:
            unemp = dict(known["unemployment"])
            last = known["unemployment"][-1][0]
            before = unemp.get(_shift_months(last, -3))
            unemp_change = unemp[last] - before if before is not None else None
        decisions: list[RateDecision] = []
        stance: StanceLabel | None = None
        if "policy_rate" in known:
            decisions = rate_decisions(known["policy_rate"])
            window_start = as_of.date() - timedelta(days=self.cfg.fx.stance_lookback_days)
            recent = [d for d in decisions if d.effective_date >= window_start]
            if not recent:
                stance = StanceLabel.HOLD
            else:
                stance = (
                    StanceLabel.TIGHTENING if recent[-1].direction == "HIKE" else StanceLabel.EASING
                )
        macro = CurrencyMacro(
            currency=currency,
            policy_rate=values["policy_rate"],
            cpi_yoy=values["cpi_yoy"],
            gdp_growth=values["gdp_growth"],
            unemployment=values["unemployment"],
            unemployment_3m_change=unemp_change,
            yield_2y=values["yield_2y"],
            observation_dates=dates,
            central_bank_stance=stance,
            recent_rate_decisions=decisions[-3:],
        )
        return macro, known

    def _fx(self, inp: FundamentalInput, snap: FxFundamentalSnapshot) -> FundamentalOutput:
        for pts in snap.observations.values():
            if any(p.published_at > inp.as_of for p in pts):
                raise LookaheadError("snapshot contains data published after as_of")
        fx = self.cfg.fx
        warnings: list[str] = []
        base, base_known = self._currency(snap.base, snap, inp.as_of, warnings)
        quote, quote_known = self._currency(snap.quote, snap, inp.as_of, warnings)
        b, q = snap.base, snap.quote
        bull: list[Factor] = []
        bear: list[Factor] = []
        neutral: list[Factor] = []
        evaluated = 0
        src = snap.source

        def judge(
            metric: str,
            value: float | None,
            threshold: float,
            when: date | None,
            detail: str,
            invert: bool = False,
        ) -> None:
            nonlocal evaluated
            if value is None or when is None:
                warnings.append(f"{metric}: unavailable")
                return
            evaluated += 1
            signed = -value if invert else value
            f = Factor(metric=metric, value=value, as_of=_midnight(when), source=src, detail=detail)
            (bull if signed > threshold else bear if signed < -threshold else neutral).append(f)

        def diff(a: float | None, c: float | None) -> float | None:
            return None if a is None or c is None else a - c

        def later(*keys: tuple[CurrencyMacro, str]) -> date | None:
            ds = [m.observation_dates.get(k) for m, k in keys]
            return None if any(d is None for d in ds) else max(d for d in ds if d is not None)

        rd = diff(base.policy_rate, quote.policy_rate)
        judge(
            "rate_differential",
            rd,
            fx.rate_differential_pp,
            later((base, "policy_rate"), (quote, "policy_rate")),
            f"policy rate {b} {base.policy_rate} - {q} {quote.policy_rate} = {rd} pp",
        )
        spread = diff(base.yield_2y, quote.yield_2y)
        judge(
            "yield_spread_2y",
            spread,
            fx.yield_spread_pp,
            later((base, "yield_2y"), (quote, "yield_2y")),
            f"2y yield {b} {base.yield_2y} - {q} {quote.yield_2y} = {spread} pp",
        )
        change = None
        if spread is not None and "yield_2y" in base_known and "yield_2y" in quote_known:
            target = max(base.observation_dates["yield_2y"], quote.observation_dates["yield_2y"])
            target -= timedelta(days=fx.spread_change_days)
            past_b = _on_or_before(base_known["yield_2y"], target)
            past_q = _on_or_before(quote_known["yield_2y"], target)
            if past_b is not None and past_q is not None:
                change = spread - (past_b - past_q)
        judge(
            "yield_spread_2y_3m_change",
            change,
            fx.yield_spread_change_pp,
            later((base, "yield_2y"), (quote, "yield_2y")),
            f"2y spread change over {fx.spread_change_days} days = {change} pp",
        )
        rank = {StanceLabel.TIGHTENING: 1.0, StanceLabel.HOLD: 0.0, StanceLabel.EASING: -1.0}
        stance_diff = None
        if base.central_bank_stance and quote.central_bank_stance:
            stance_diff = rank[base.central_bank_stance] - rank[quote.central_bank_stance]
        judge(
            "central_bank_stance",
            stance_diff,
            0.0,
            later((base, "policy_rate"), (quote, "policy_rate")),
            f"stance {b} {base.central_bank_stance} vs {q} {quote.central_bank_stance} "
            "(latest rate decision direction)",
        )
        gd = diff(base.gdp_growth, quote.gdp_growth)
        judge(
            "gdp_growth_differential",
            gd,
            fx.gdp_growth_differential_pp,
            later((base, "gdp_growth"), (quote, "gdp_growth")),
            f"real GDP growth YoY {b} {base.gdp_growth} - {q} {quote.gdp_growth} = {gd} pp",
        )
        ud = diff(base.unemployment_3m_change, quote.unemployment_3m_change)
        judge(
            "unemployment_change_differential",
            ud,
            fx.unemployment_change_differential_pp,
            later((base, "unemployment"), (quote, "unemployment")),
            f"3m unemployment change {b} {base.unemployment_3m_change} - {q} "
            f"{quote.unemployment_3m_change} = {ud} pp (rising unemployment is bearish)",
            invert=True,
        )
        inflation_diff = diff(base.cpi_yoy, quote.cpi_yoy)
        reasoning = [f"{b}/{q}: base {b} vs quote {q}; factors are from {b}'s perspective"]
        reasoning.extend(f"BULLISH: {f.detail}" for f in bull)
        reasoning.extend(f"BEARISH: {f.detail}" for f in bear)
        reasoning.extend(f"NEUTRAL: {f.detail}" for f in neutral)
        if inflation_diff is not None:
            reasoning.append(
                f"Inflation differential {inflation_diff:.2f} pp (reported, not scored)"
            )
        metrics = {
            "rate_differential": rd,
            "yield_spread_2y": spread,
            "yield_spread_2y_3m_change": change,
            "inflation_differential": inflation_diff,
            "gdp_growth_differential": gd,
            "unemployment_change_differential": ud,
            "stance_differential": stance_diff,
        }
        return self._finish(
            inp,
            [src],
            warnings,
            reasoning,
            bull,
            bear,
            neutral,
            evaluated,
            FX_FACTORS,
            1.0,
            fx.bias_threshold,
            metrics,
            currencies={b: base, q: quote},
        )

    # ------------------------------------------------------------------ shared

    def _finish(
        self,
        inp: FundamentalInput,
        sources: list[str],
        warnings: list[str],
        reasoning: list[str],
        bull: list[Factor],
        bear: list[Factor],
        neutral: list[Factor],
        evaluated: int,
        possible: int,
        freshness: float,
        threshold: float,
        metrics: dict[str, float | None],
        **extra: object,
    ) -> FundamentalOutput:
        score = (len(bull) - len(bear)) / evaluated if evaluated else 0.0
        coverage = evaluated / possible
        confidence = abs(score) * coverage * freshness
        bias = _bias(score, threshold)
        reasoning.append(
            f"Score ({len(bull)} bullish - {len(bear)} bearish) / {evaluated} evaluated = "
            f"{score:+.3f} -> {bias.value}; coverage {coverage:.2f}, freshness {freshness:.2f}, "
            f"confidence {confidence:.3f}"
        )
        return FundamentalOutput(
            schema_version=SCHEMA_VERSION,
            symbol=inp.symbol,
            as_of=inp.as_of,
            data_sources=sources,
            warnings=warnings,
            asset_class=inp.asset_class,
            bullish_factors=bull,
            bearish_factors=bear,
            neutral_factors=neutral,
            metrics={k: None if v is None else round(v, 10) for k, v in metrics.items()},
            score=round(score, 6),
            coverage=round(coverage, 6),
            fundamental_bias=bias,
            confidence_score=round(confidence, 6),
            reasoning=reasoning,
            **extra,
        )

    def _empty(self, inp: FundamentalInput, source: str, warnings: list[str]) -> FundamentalOutput:
        return self._finish(
            inp,
            [source],
            warnings,
            [],
            [],
            [],
            [],
            0,
            len(STOCK_METRICS),
            0.0,
            self.cfg.stocks.bias_threshold,
            {},
        )


# =============================================================== helpers


def as_known(points: Iterable[MacroPoint], as_of: datetime) -> list[tuple[date, float]]:
    """For each observation date, the latest vintage published at or before ``as_of``."""
    best: dict[date, MacroPoint] = {}
    for p in points:
        if p.published_at > as_of:
            continue
        cur = best.get(p.observation_date)
        if cur is None or p.published_at > cur.published_at:
            best[p.observation_date] = p
    return [(d, float(best[d].value)) for d in sorted(best)]


def rate_decisions(levels: list[tuple[date, float]]) -> list[RateDecision]:
    out: list[RateDecision] = []
    for (_, prev), (d, cur) in pairwise(levels):
        if cur != prev:
            out.append(
                RateDecision(
                    effective_date=d,
                    previous=prev,
                    new=cur,
                    direction="HIKE" if cur > prev else "CUT",
                )
            )
    return out


def _shift_months(d: date, months: int) -> date:
    total = d.year * 12 + (d.month - 1) + months
    year, month = divmod(total, 12)
    day = min(d.day, 28) if d.day > 28 else d.day
    return date(year, month + 1, day)


def _on_or_before(points: list[tuple[date, float]], target: date) -> float | None:
    eligible = [v for d, v in points if d <= target]
    return eligible[-1] if eligible else None
