import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { useBacktest, useBacktestEquity, useBacktests, useBacktestTrades } from "../api/hooks";
import type { Metrics } from "../api/types";
import { Chart } from "../components/Plot";
import { Badge, Card, Empty, ErrorBox, Loading } from "../components/ui";
import { equityFigure, heatmapFigure } from "../lib/charts";
import { day, money, num, pct, price } from "../lib/format";

const METRIC_ROWS: { key: keyof Metrics; label: string; fmt: (v: number | null) => string }[] = [
  { key: "cagr", label: "CAGR", fmt: (v) => pct(v) },
  { key: "sharpe", label: "Sharpe", fmt: (v) => num(v) },
  { key: "sortino", label: "Sortino", fmt: (v) => num(v) },
  { key: "max_drawdown", label: "Max drawdown", fmt: (v) => pct(v) },
  { key: "profit_factor", label: "Profit factor", fmt: (v) => (v === null ? "∞ (no losses)" : num(v)) },
  { key: "expectancy", label: "Expectancy", fmt: (v) => money(v) },
  { key: "win_rate", label: "Win rate", fmt: (v) => pct(v) },
  { key: "avg_r_multiple", label: "Avg R", fmt: (v) => num(v) },
  { key: "trade_count", label: "Trades", fmt: (v) => String(v ?? 0) },
  { key: "exposure_pct", label: "Exposure", fmt: (v) => pct(v) },
];

export function BacktestList() {
  const [status, setStatus] = useState("");
  const list = useBacktests({ status: status || undefined });
  return (
    <div>
      <h1>Backtesting Dashboard</h1>
      <div className="toolbar">
        <label>Status
          <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="status">
            <option value="">all</option><option>VALIDATED</option><option>REJECTED</option>
          </select>
        </label>
      </div>
      <Card title="Backtests">
        {list.isLoading ? <Loading /> : list.error ? <ErrorBox error={list.error} /> : !list.data?.items.length ? (
          <Empty>No backtests yet. Run one from the Strategy Lab.</Empty>
        ) : (
          <table>
            <thead><tr><th>Strategy</th><th>Symbol</th><th>TF</th><th>Status</th><th>Params</th><th>Data</th><th>Commit</th></tr></thead>
            <tbody>
              {list.data.items.map((b) => (
                <tr key={b.id}>
                  <td><Link to={`/backtests/${b.id}`}>{b.strategy}</Link>{b.avoid_news ? " · no news" : ""}</td><td>{b.symbol}</td><td>{b.timeframe}</td>
                  <td><Badge value={b.status} /></td><td className="mono">{JSON.stringify(b.params)}</td>
                  <td>{day(b.data_start)} → {day(b.data_end)}</td><td className="mono">{b.git_commit}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}

export function BacktestDetailPage() {
  const { id } = useParams();
  const bt = useBacktest(id);
  const equity = useBacktestEquity(id);
  const trades = useBacktestTrades(id);
  if (bt.isLoading) return <Loading />;
  if (bt.error) return <ErrorBox error={bt.error} />;
  const b = bt.data;
  if (!b) return null;
  const r = b.result;
  const segments = [r.metrics_in_sample, r.metrics_out_of_sample, r.metrics_full];
  return (
    <div>
      <h1>{b.strategy} · {b.symbol} {b.timeframe} <Badge value={r.status} /></h1>
      <p className="muted">Params {JSON.stringify(r.best_params)} · {r.n_trials} trials · data {day(b.data_start)} → {day(b.data_end)} ·
        holdout from {day(b.holdout_start)} · commit {b.git_commit}
        {b.avoid_news ? " · entries around high-impact news skipped" : ""}</p>
      {r.warnings?.length ? <p className="muted" data-testid="warnings">Note: {r.warnings.join(" · ")}</p> : null}
      {r.reasons.length ? (
        <Card title="Rejection reasons"><ul className="plain">{r.reasons.map((x) => <li key={x} className="neg">{x}</li>)}</ul></Card>
      ) : null}
      <Card title="Validation checks">
        <table>
          <thead><tr><th>Check</th><th>Result</th><th>Value</th><th>Threshold</th><th>Detail</th></tr></thead>
          <tbody>{r.checks.map((c) => (
            <tr key={c.name} className={c.passed ? "pass" : "fail"}><td>{c.name}</td><td>{c.passed ? "PASS" : "FAIL"}</td>
              <td>{num(c.value, 3)}</td><td>{num(c.threshold, 3)}</td><td>{c.detail}</td></tr>
          ))}</tbody>
        </table>
      </Card>
      <Card title="Metrics">
        <table>
          <thead><tr><th>Metric</th><th>In-sample</th><th>Holdout (OOS)</th><th>Full</th></tr></thead>
          <tbody>{METRIC_ROWS.map((m) => (
            <tr key={m.key}><td>{m.label}</td>{segments.map((s, i) => <td key={i}>{m.fmt(s[m.key] as number | null)}</td>)}</tr>
          ))}</tbody>
        </table>
      </Card>
      <Card title="Equity and drawdown">
        {equity.data?.items.length ? <Chart testId="equity" figure={equityFigure(equity.data.items)} /> : <Loading />}
      </Card>
      <div className="grid2">
        <Card title={`Walk-forward (efficiency ${num(r.walk_forward_efficiency)}, profitable ${pct(r.profitable_window_fraction)})`}>
          <table>
            <thead><tr><th>Test window</th><th>Train CAGR</th><th>Test CAGR</th><th>Trades</th></tr></thead>
            <tbody>{r.walk_forward.map((w, i) => (
              <tr key={i}><td>{day(w.test_start)} → {day(w.test_end)}</td><td>{pct(w.train_cagr)}</td>
                <td>{pct(w.test_cagr)}</td><td>{w.test_trades}</td></tr>
            ))}</tbody>
          </table>
        </Card>
        <Card title="Monte Carlo and deflated Sharpe">
          <p>{r.monte_carlo.runs} reshuffles of {r.monte_carlo.trades} trades: max drawdown p5/p50/p95{" "}
            {pct(r.monte_carlo.reshuffle_max_dd["p5"])} / {pct(r.monte_carlo.reshuffle_max_dd["p50"])} /{" "}
            {pct(r.monte_carlo.reshuffle_max_dd["p95"])}</p>
          <p>Bootstrap total return p5/p50/p95: {pct(r.monte_carlo.bootstrap_total_return["p5"])} /{" "}
            {pct(r.monte_carlo.bootstrap_total_return["p50"])} / {pct(r.monte_carlo.bootstrap_total_return["p95"])}</p>
          <p>Deflated Sharpe ratio {num(r.deflated_sharpe, 3)} · sensitivity base Sharpe {num(r.sensitivity.base_sharpe)}
            {r.sensitivity.collapsed ? <strong className="neg"> — collapses under ±20% shifts</strong> : " — stable"}</p>
        </Card>
      </div>
      {r.heatmap ? (
        <Card title={`Sensitivity heatmap: in-sample Sharpe by ${r.heatmap.x_param} × ${r.heatmap.y_param}`}>
          <Chart testId="heatmap" figure={heatmapFigure(r.heatmap)} />
        </Card>
      ) : null}
      <Card title="Regimes (at entry)">
        {r.regimes["news"] ? (
          <p className="muted">News: NEAR_NEWS trades were entered within an hour of red-folder news
            (any currency; on 4h and 1d only CPI, FOMC and NFP). Compare their win rate and average R with AWAY_FROM_NEWS.</p>
        ) : null}
        {Object.entries(r.regimes).map(([kind, rows]) => (
          <table key={kind}>
            <thead><tr><th>{kind}</th><th>Trades</th><th>Win rate</th><th>Avg R</th><th>Net P&amp;L</th></tr></thead>
            <tbody>{rows.map((x) => (
              <tr key={x.regime}><td>{x.regime}</td><td>{x.trades}</td><td>{pct(x.win_rate)}</td>
                <td>{num(x.avg_r_multiple)}</td><td>{money(x.net_pnl)}</td></tr>
            ))}</tbody>
          </table>
        ))}
      </Card>
      <Card title={`Trade log${trades.data ? ` (${trades.data.total})` : ""}`}>
        {trades.data ? (
          <table>
            <thead><tr><th>#</th><th>Segment</th><th>Dir</th><th>Entry</th><th>Exit</th><th>Units</th><th>Entry px</th><th>Exit px</th><th>Net P&amp;L</th><th>R</th><th>Exit</th></tr></thead>
            <tbody>{trades.data.items.map((t) => (
              <tr key={t.seq}><td>{t.seq}</td><td>{t.segment}</td><td>{t.direction}</td><td>{day(t.entry_ts)}</td><td>{day(t.exit_ts)}</td>
                <td>{t.units}</td><td>{price(t.entry_price)}</td><td>{price(t.exit_price)}</td>
                <td className={Number(t.net_pnl) >= 0 ? "pos" : "neg"}>{money(t.net_pnl)}</td><td>{num(t.r_multiple)}</td><td>{t.exit_reason}</td></tr>
            ))}</tbody>
          </table>
        ) : <Loading />}
      </Card>
    </div>
  );
}
