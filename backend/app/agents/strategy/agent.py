"""Agent 5 — Strategy Research and Backtesting.

Pipeline for one (strategy, symbol, timeframe):

1. Split: the last ``holdout_fraction`` of bars is an untouched holdout (OOS);
   the rest is in-sample (IS).
2. Optimise every valid grid combination on IS (objective from config); the
   number of combinations is the trial count N for the Deflated Sharpe Ratio.
3. Walk-forward inside IS: k rolling windows. Each optimises on its train part
   and is evaluated on the following test part.
   WFE = mean(test CAGR) / mean(train CAGR); profitable windows = share of test
   parts with a positive return.
4. Holdout: the IS-best parameters run once on the holdout.
5. Parameter sensitivity: each numeric, non-structural parameter shifted by +/- ``shift``
   (other parameters fixed), IS Sharpe vs the base. "Collapse" means base
   Sharpe <= 0, or a shifted Sharpe < collapse_ratio x base. Also a Sharpe
   heatmap over the first two grid parameters.
6. Monte Carlo on full-period trades (per-trade return = net P&L / equity at
   entry): trade-order reshuffles (drawdown) and bootstrap resamples (return
   and drawdown), seeded so results repeat.
7. Regimes: trades grouped by the Agent 2 trend regime (ADX) and volatility
   regime (ATR% percentile) at entry, and by whether they were entered around
   scheduled high-impact news. With ``avoid_news`` those entries are skipped
   in every step above (see ``news_filter``).
8. Rejection rules (all thresholds in config/backtest.yaml). Any failure
   means REJECTED:
   IS trades < min, OOS trades < min, OOS Sharpe < ratio x IS Sharpe,
   WFE < min, profitable windows < min, Monte Carlo p95 drawdown > max,
   Deflated Sharpe Ratio < min.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import numpy as np

from app.agents.base import Agent
from app.agents.strategy.engine import CostModel, SimResult, rollover_counts, simulate
from app.agents.strategy.metrics import (
    Metrics,
    bar_returns,
    compute_metrics,
    deflated_sharpe_ratio,
    max_drawdown,
    per_period_sharpe,
)
from app.agents.strategy.models import (
    SCHEMA_VERSION,
    BacktestInput,
    BacktestOutput,
    BacktestSnapshot,
    Check,
    Heatmap,
    MonteCarloSummary,
    RegimeStat,
    Sensitivity,
    SensitivityPoint,
    TradeRecord,
    WalkForwardWindow,
)
from app.agents.strategy.news_filter import near_news, without_news_entries
from app.agents.strategy.signal import companion_from
from app.agents.strategy.strategies import (
    PriceData,
    Signals,
    Strategy,
    StrategyParams,
    get_strategy,
)
from app.agents.technical import indicators as ind
from app.agents.technical.analysis import trend_regime_series, volatility_regime_series
from app.core.config import BacktestConfig, RiskConfig, TechnicalConfig
from app.core.enums import AssetClass

MIN_BARS = 300


class InsufficientHistoryError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class BacktestResult:
    output: BacktestOutput
    trades: list[TradeRecord]
    equity_curve: list[tuple[Any, float, float]]  # (ts, equity, drawdown) full period


def _pct(values: np.ndarray, qs: tuple[int, ...] = (5, 50, 95)) -> dict[str, float]:
    if values.size == 0:
        return {f"p{q}": 0.0 for q in qs}
    return {f"p{q}": round(float(np.percentile(values, q)), 6) for q in qs}


class BacktestAgent(Agent[BacktestInput, BacktestSnapshot, BacktestOutput]):
    name = "strategy_backtest"
    version = "1.0.0"
    schema_version = SCHEMA_VERSION

    def __init__(self, cfg: BacktestConfig, risk: RiskConfig, technical: TechnicalConfig) -> None:
        self.cfg = cfg
        self.risk = risk
        self.tech = technical

    def run(self, inp: BacktestInput, snapshot: BacktestSnapshot) -> BacktestOutput:
        return self.process(inp, snapshot).output

    # ------------------------------------------------------------------ helpers

    def _setup(self, inp: BacktestInput, snap: BacktestSnapshot) -> None:
        self.data = PriceData.of(
            snap.ts, snap.open, snap.high, snap.low, snap.close, companion_from(snap)
        )
        self.q2a = np.array(snap.quote_to_account, dtype=np.float64)
        self.rolls = rollover_counts(snap.ts, inp.asset_class)
        metal = (
            self.risk.metals.get(inp.symbol.split("_")[0])
            if inp.asset_class is AssetClass.FX
            else None
        )
        self.cost = CostModel.from_config(
            self.cfg.costs[inp.asset_class], inp.asset_class, inp.quote_currency, metal
        )
        self.rule = metal.units if metal else self.risk.units[inp.asset_class]
        self._signals: dict[str, Signals] = {}
        self.avoid_news = inp.avoid_news
        self.news_span = (
            (snap.news_start, snap.news_end) if snap.news_ts and snap.news_start else None
        )
        self.near_news = near_news(
            snap.ts,
            inp.timeframe.duration,
            snap.news_ts,
            before=timedelta(minutes=inp.news_before_minutes),
            after=timedelta(minutes=inp.news_after_minutes),
        )

    def _sig(self, strat: Strategy, p: StrategyParams) -> Signals:
        key = p.model_dump_json()
        if key not in self._signals:
            sig = strat.generate_signals(self.data, p)
            self._signals[key] = (
                without_news_entries(sig, self.near_news) if self.avoid_news else sig
            )
        return self._signals[key]

    def _sim(self, strat: Strategy, p: StrategyParams, start: int, end: int) -> SimResult:
        return simulate(
            self.data,
            self._sig(strat, p),
            cost=self.cost,
            unit_rule=self.rule,
            risk_fraction=self.risk.risk_per_trade,
            initial_equity=self.cfg.initial_equity,
            quote_to_account=self.q2a,
            rollovers=self.rolls,
            start=start,
            end=end,
            reverse_on_opposite=type(strat).reverse_on_opposite,
        )

    def _eval(
        self, strat: Strategy, p: StrategyParams, start: int, end: int
    ) -> tuple[Metrics, SimResult]:
        sim = self._sim(strat, p, start, end)
        return compute_metrics(sim, self.data.ts), sim

    def _score(self, m: Metrics) -> float:
        if m.trade_count == 0:
            return float("-inf")
        metric = self.cfg.optimization_metric
        if metric == "cagr":
            return m.cagr
        if metric == "profit_factor":
            return m.profit_factor if m.profit_factor is not None else 1e9
        return m.sharpe

    def _optimize(
        self, strat: Strategy, combos: list[StrategyParams], start: int, end: int
    ) -> tuple[StrategyParams, Metrics, list[tuple[StrategyParams, Metrics, SimResult]]]:
        results = [(p, *self._eval(strat, p, start, end)) for p in combos]
        best = max(range(len(results)), key=lambda i: (self._score(results[i][1]), -i))
        return results[best][0], results[best][1], results

    # ------------------------------------------------------------------ main

    def process(self, inp: BacktestInput, snap: BacktestSnapshot) -> BacktestResult:
        n = len(snap.ts)
        if n < MIN_BARS:
            raise InsufficientHistoryError(f"{n} bars; at least {MIN_BARS} needed")
        if snap.ts[-1] > inp.as_of:
            raise ValueError("snapshot contains bars after as_of")
        self._setup(inp, snap)
        strat = get_strategy(inp.strategy)
        combos = strat.combinations(inp.grid)
        if not combos:
            raise ValueError("parameter grid has no valid combination")
        cfg, rej = self.cfg, self.cfg.rejection
        warnings: list[str] = []
        if inp.avoid_news and self.news_span is None:
            raise ValueError(f"the news calendar has no releases for {inp.symbol}")
        if inp.avoid_news and snap.news_start and snap.news_start > snap.ts[0]:
            warnings.append(
                f"news calendar starts {snap.news_start:%Y-%m-%d}: earlier entries are not filtered"
            )
        complete = snap.news_complete_until
        if inp.avoid_news and complete and complete < snap.ts[-1]:
            warnings.append(
                f"the full red-folder news list ends {complete:%Y-%m-%d}: after that only the "
                "main releases (CPI, FOMC, NFP) are filtered"
            )
        hs = int(n * (1 - cfg.holdout_fraction))
        ts = snap.ts

        best, is_m, trials = self._optimize(strat, combos, 0, hs - 1)
        oos_m, _ = self._eval(strat, best, hs, n - 1)
        full_m, full_sim = self._eval(strat, best, 0, n - 1)
        is_sim = next(s for p, _, s in trials if p == best)

        # walk-forward
        k, f = cfg.walk_forward.windows, cfg.walk_forward.train_fraction
        test_len = int(hs / (k + f / (1 - f)))
        train_len = int(test_len * f / (1 - f))
        windows: list[WalkForwardWindow] = []
        if test_len >= 20 and train_len >= 20:
            for w in range(k):
                a = w * test_len
                b = a + train_len - 1
                c_, d = b + 1, min(b + test_len, hs - 1)
                wp, wm, _ = self._optimize(strat, combos, a, b)
                tm, _ = self._eval(strat, wp, c_, d)
                windows.append(
                    WalkForwardWindow(
                        train_start=ts[a],
                        train_end=ts[b],
                        test_start=ts[c_],
                        test_end=ts[d],
                        best_params=wp.model_dump(),
                        train_cagr=wm.cagr,
                        test_cagr=tm.cagr,
                        test_total_return=tm.total_return,
                        test_trades=tm.trade_count,
                    )
                )
        else:
            warnings.append("in-sample segment too short for walk-forward windows")
        mean_train = float(np.mean([w.train_cagr for w in windows])) if windows else 0.0
        mean_test = float(np.mean([w.test_cagr for w in windows])) if windows else 0.0
        wfe = mean_test / mean_train if mean_train > 0 else 0.0
        profitable = (
            sum(1 for w in windows if w.test_total_return > 0) / len(windows) if windows else 0.0
        )

        # sensitivity + heatmap (in-sample)
        base_sharpe = is_m.sharpe
        points: list[SensitivityPoint] = []
        collapsed = base_sharpe <= 0
        s = cfg.sensitivity.shift
        for name, value in best.model_dump().items():
            if isinstance(value, bool) or not isinstance(value, int | float):
                continue
            if name in type(strat).structural_params:
                continue
            for factor in (1 - s, 1 + s):
                shifted: float | int = value * factor
                if isinstance(value, int):
                    shifted = max(1, round(shifted))
                    if shifted == value:
                        shifted = value + (1 if factor > 1 else -1)
                try:
                    p2 = strat.Params(**{**best.model_dump(), name: shifted})
                except ValueError:
                    continue
                m2, _ = self._eval(strat, p2, 0, hs - 1)
                ratio = m2.sharpe / base_sharpe if base_sharpe > 0 else None
                points.append(
                    SensitivityPoint(
                        param=name, value=float(shifted), sharpe=m2.sharpe, ratio_to_base=ratio
                    )
                )
                if base_sharpe > 0 and m2.sharpe < cfg.sensitivity.collapse_ratio * base_sharpe:
                    collapsed = True
        heatmap = self._heatmap(strat, best, inp.grid or strat.grid, hs)

        # Monte Carlo on full-period trades
        mc = self._monte_carlo(full_sim)

        # Deflated Sharpe on IS returns of the selected parameters
        trial_srs = [per_period_sharpe(bar_returns(sim.equity)) for _, _, sim in trials]
        dsr, sr0 = deflated_sharpe_ratio(bar_returns(is_sim.equity), trial_srs)

        regimes = self._regimes(full_sim)

        checks = [
            Check(
                name="min_trades_in_sample",
                passed=is_m.trade_count >= rej.min_trades_in_sample,
                value=is_m.trade_count,
                threshold=rej.min_trades_in_sample,
                detail="trades in the in-sample segment",
            ),
            Check(
                name="min_trades_out_of_sample",
                passed=oos_m.trade_count >= rej.min_trades_out_of_sample,
                value=oos_m.trade_count,
                threshold=rej.min_trades_out_of_sample,
                detail="trades in the untouched holdout",
            ),
            Check(
                name="oos_to_is_sharpe",
                passed=is_m.sharpe > 0 and oos_m.sharpe >= rej.min_oos_to_is_sharpe * is_m.sharpe,
                value=round(oos_m.sharpe / is_m.sharpe, 6) if is_m.sharpe > 0 else 0.0,
                threshold=rej.min_oos_to_is_sharpe,
                detail=f"OOS Sharpe {oos_m.sharpe:.3f} vs IS Sharpe {is_m.sharpe:.3f}",
            ),
            Check(
                name="walk_forward_efficiency",
                passed=wfe >= rej.min_walk_forward_efficiency,
                value=round(wfe, 6),
                threshold=rej.min_walk_forward_efficiency,
                detail=f"mean test CAGR {mean_test:.4f} / mean train CAGR {mean_train:.4f}",
            ),
            Check(
                name="profitable_windows",
                passed=profitable >= rej.min_profitable_window_fraction,
                value=round(profitable, 6),
                threshold=rej.min_profitable_window_fraction,
                detail=f"{len(windows)} walk-forward test windows",
            ),
            Check(
                name="parameter_stability",
                passed=not collapsed,
                value=float(collapsed),
                threshold=0.0,
                detail=f"+/-{s:.0%} shifts vs base IS Sharpe {base_sharpe:.3f}",
            ),
            Check(
                name="monte_carlo_drawdown_p95",
                passed=mc.reshuffle_max_dd["p95"] <= rej.max_mc_drawdown_p95,
                value=mc.reshuffle_max_dd["p95"],
                threshold=rej.max_mc_drawdown_p95,
                detail=f"{mc.runs} trade-order reshuffles",
            ),
            Check(
                name="deflated_sharpe",
                passed=dsr >= rej.min_deflated_sharpe,
                value=round(dsr, 6),
                threshold=rej.min_deflated_sharpe,
                detail=f"{len(combos)} trials; benchmark per-period Sharpe {sr0:.4f}",
            ),
        ]
        reasons = [
            f"{c.name}: {c.detail} (value {c.value:g}, threshold {c.threshold:g})"
            for c in checks
            if not c.passed
        ]
        status = "VALIDATED" if not reasons else "REJECTED"

        trades = [
            TradeRecord(
                entry_ts=ts[t.entry_index],
                exit_ts=ts[t.exit_index],
                direction=t.direction,
                units=t.units,
                entry_price=t.entry_price,
                exit_price=t.exit_price,
                stop_price=t.stop_price,
                gross_pnl=t.gross_pnl,
                costs=t.costs,
                net_pnl=t.net_pnl,
                r_multiple=t.r_multiple,
                exit_reason=t.exit_reason,
                segment="OUT_OF_SAMPLE" if t.entry_index >= hs else "IN_SAMPLE",
            )
            for t in full_sim.trades
        ]
        peak = np.maximum.accumulate(full_sim.equity)
        dd = 1 - full_sim.equity / peak
        curve = [(ts[i], float(full_sim.equity[i]), float(dd[i])) for i in range(n)]

        output = BacktestOutput(
            schema_version=SCHEMA_VERSION,
            symbol=inp.symbol,
            as_of=inp.as_of,
            data_sources=[snap.source],
            warnings=warnings,
            asset_class=inp.asset_class,
            timeframe=inp.timeframe,
            strategy=inp.strategy,
            strategy_version=inp.strategy_version,
            status=status,
            reasons=reasons,
            checks=checks,
            best_params=best.model_dump(),
            n_trials=len(combos),
            data_start=ts[0],
            data_end=ts[-1],
            holdout_start=ts[hs],
            metrics_in_sample=is_m,
            metrics_out_of_sample=oos_m,
            metrics_full=full_m,
            walk_forward=windows,
            walk_forward_efficiency=round(wfe, 6),
            profitable_window_fraction=round(profitable, 6),
            monte_carlo=mc,
            sensitivity=Sensitivity(
                shift=s, base_sharpe=base_sharpe, points=points, collapsed=collapsed
            ),
            heatmap=heatmap,
            regimes=regimes,
            deflated_sharpe=round(dsr, 6),
            dsr_benchmark_sharpe=round(sr0, 6),
            avoid_news=inp.avoid_news,
        )
        return BacktestResult(output=output, trades=trades, equity_curve=curve)

    def _heatmap(
        self, strat: Strategy, best: StrategyParams, grid: dict[str, list[Any]], hs: int
    ) -> Heatmap | None:
        keys = sorted(k for k, v in grid.items() if len(v) > 1)
        if len(keys) < 2:
            return None
        xk, yk = keys[0], keys[1]
        rows: list[list[float | None]] = []
        for yv in grid[yk]:
            row: list[float | None] = []
            for xv in grid[xk]:
                try:
                    p = strat.Params(**{**best.model_dump(), xk: xv, yk: yv})
                except ValueError:
                    row.append(None)
                    continue
                row.append(round(self._eval(strat, p, 0, hs - 1)[0].sharpe, 6))
            rows.append(row)
        return Heatmap(
            x_param=xk, y_param=yk, x_values=list(grid[xk]), y_values=list(grid[yk]), sharpe=rows
        )

    def _monte_carlo(self, sim: SimResult) -> MonteCarloSummary:
        mc = self.cfg.monte_carlo
        r = np.array([t.net_pnl / t.equity_at_entry for t in sim.trades if t.equity_at_entry > 0])
        rng = np.random.default_rng(mc.seed)
        if r.size == 0:
            empty = _pct(np.array([]))
            return MonteCarloSummary(
                runs=mc.runs,
                seed=mc.seed,
                trades=0,
                reshuffle_max_dd=empty,
                bootstrap_max_dd=empty,
                bootstrap_total_return=empty,
            )
        perms = rng.permuted(np.tile(r, (mc.runs, 1)), axis=1)
        boots = rng.choice(r, size=(mc.runs, r.size), replace=True)

        def dd_rows(m: np.ndarray) -> np.ndarray:
            eq = np.cumprod(1 + np.clip(m, -0.999999, None), axis=1)
            eq = np.concatenate([np.ones((m.shape[0], 1)), eq], axis=1)
            return np.array([max_drawdown(row) for row in eq])

        totals = np.prod(1 + np.clip(boots, -0.999999, None), axis=1) - 1
        return MonteCarloSummary(
            runs=mc.runs,
            seed=mc.seed,
            trades=int(r.size),
            reshuffle_max_dd=_pct(dd_rows(perms)),
            bootstrap_max_dd=_pct(dd_rows(boots)),
            bootstrap_total_return=_pct(totals),
        )

    def _regimes(self, sim: SimResult) -> dict[str, list[RegimeStat]]:
        d, t = self.data, self.tech
        adx = ind.adx(d.high, d.low, d.close, t.indicators.adx).adx
        atr_pct = ind.atr(d.high, d.low, d.close, t.indicators.atr) / d.close
        trend = trend_regime_series(adx, t.adx_trend_threshold)
        vol = volatility_regime_series(
            atr_pct,
            t.volatility.percentile_lookback,
            t.volatility.low_percentile,
            t.volatility.high_percentile,
        )
        groupings: list[tuple[str, list[Any]]] = [("trend", trend), ("volatility", vol)]
        if self.news_span is not None:
            groupings.append(("news", self._news_labels()))
        out: dict[str, list[RegimeStat]] = {}
        for label, series in groupings:
            groups: dict[str, list[float]] = defaultdict(list)
            pnl: dict[str, float] = defaultdict(float)
            for tr in sim.trades:
                key = series[tr.entry_index - 1] if tr.entry_index > 0 else None
                key = key or "UNKNOWN"
                groups[key].append(tr.r_multiple)
                pnl[key] += tr.net_pnl
            out[label] = [
                RegimeStat(
                    regime=k,
                    trades=len(v),
                    win_rate=sum(1 for x in v if x > 0) / len(v),
                    avg_r_multiple=sum(v) / len(v),
                    net_pnl=pnl[k],
                )
                for k, v in sorted(groups.items())
            ]
        return out

    def _news_labels(self) -> list[str]:
        """Per signal bar: NEAR_NEWS, AWAY_FROM_NEWS, or NOT_COVERED by the calendar."""
        assert self.news_span is not None
        start, end = self.news_span
        return [
            "NOT_COVERED"
            if (start and t < start) or (end and t > end)
            else ("NEAR_NEWS" if near else "AWAY_FROM_NEWS")
            for t, near in zip(self.data.ts, self.near_news.tolist(), strict=True)
        ]
