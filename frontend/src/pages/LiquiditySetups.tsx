// Liquidity Setups: recent liquidity sweeps across the universe, with entry, stop and target.
import { useState } from "react";
import { Link } from "react-router-dom";

import { useBars, useSweepSetups } from "../api/hooks";
import type { SweepSetup, Timeframe } from "../api/types";
import { Chart } from "../components/Plot";
import { Badge, Card, Empty, ErrorBox, Loading } from "../components/ui";
import { sweepFigure } from "../lib/charts";
import { dateTime, num } from "../lib/format";

const STATUS_TEXT: Record<SweepSetup["status"], string> = {
  PENDING: "pending (fills at next open)",
  ACTIVE: "active",
  TARGET_HIT: "target hit",
  STOPPED: "stopped out",
};

const px = (v: number) => Number(v.toPrecision(6)).toString();

function SetupChart({ setup }: { setup: SweepSetup }) {
  const bars = useBars(setup.symbol, setup.timeframe as Timeframe, 150, false);
  if (bars.isLoading) return <Loading />;
  if (bars.error) return <ErrorBox error={bars.error} />;
  return <Chart testId="sweep-chart" figure={sweepFigure(bars.data?.items ?? [], setup)} />;
}

export default function LiquiditySetups() {
  const [strategy, setStrategy] = useState("asia_sweep_trend");
  const [timeframe, setTimeframe] = useState("1h");
  const [within, setWithin] = useState(10);
  const [selected, setSelected] = useState<string>();
  const setups = useSweepSetups({ strategy, timeframe, within });
  const rows = setups.data ?? [];
  const current = rows.find((r) => r.symbol === selected) ?? rows[0];

  return (
    <div>
      <h1>Liquidity Setups</h1>
      <p className="muted">
        A <strong>liquidity sweep</strong> is a bar that runs the stops beyond the trading range (buyside liquidity above
        the range high, sellside below the range low) and then closes back inside. The setup fades it: enter at the next
        open, stop beyond the sweep wick, target the liquidity on the other side of the range. <em>asia_sweep</em> uses the
        Asia session range (19:00-02:00 New York) and trades London/New York morning; <em>london_sweep</em> uses the London
        range (02:00-07:00) and trades the New York open; <em>liquidity_sweep</em> uses the last N bars' confirmed swing
        high/low; <em>session_sweep</em> the previous New York day. The <em>_trend</em> versions only take sweeps in
        the direction of the 50-day trend (buy sellside sweeps in an uptrend, sell buyside sweeps in a downtrend). Session strategies need 1h bars (import HistData history).
        Research only: check the backtest column before trusting any of these.
      </p>
      <div className="toolbar">
        <label>Strategy
          <select value={strategy} onChange={(e) => setStrategy(e.target.value)} aria-label="strategy">
            <option value="asia_sweep_trend">asia_sweep_trend (Asia range, with 50-day trend)</option>
            <option value="asia_sweep">asia_sweep (Asia range)</option>
            <option value="london_sweep_trend">london_sweep_trend (London range, with trend)</option>
            <option value="london_sweep">london_sweep (London range)</option>
            <option value="liquidity_sweep_trend">liquidity_sweep_trend (swing range, with trend)</option>
            <option value="liquidity_sweep">liquidity_sweep (swing range)</option>
            <option value="session_sweep_trend">session_sweep_trend (previous day, with trend)</option>
            <option value="session_sweep">session_sweep (previous day)</option>
          </select>
        </label>
        <label>Timeframe
          <select value={timeframe} onChange={(e) => setTimeframe(e.target.value)} aria-label="timeframe">
            <option value="1d">1d</option><option value="4h">4h</option><option value="1h">1h</option><option value="15m">15m</option><option value="5m">5m</option>
          </select>
        </label>
        <label>Sweeps in the last
          <select value={within} onChange={(e) => setWithin(Number(e.target.value))} aria-label="within">
            {[3, 5, 10, 20, 50].map((n) => <option key={n} value={n}>{n} bars</option>)}
          </select>
        </label>
      </div>
      <Card title={`Recent sweeps${rows.length ? ` (${rows.length})` : ""}`}>
        {setups.isLoading ? <Loading what="Scanning for sweeps" /> : setups.error ? <ErrorBox error={setups.error} /> : !rows.length ? (
          <Empty>No sweeps in the last {within} bars on {timeframe}. Try a longer window, another timeframe, or load more data.</Empty>
        ) : (
          <table data-testid="sweeps">
            <thead><tr><th>Symbol</th><th>Direction</th><th>Swept</th><th>Sweep bar</th><th>Entry</th><th>Stop</th><th>Target</th>
              <th>R:R</th><th>Status</th><th>Backtest</th><th></th></tr></thead>
            <tbody>{rows.map((r) => (
              <tr key={r.symbol} className={r.symbol === current?.symbol ? "selected" : undefined}>
                <td>{r.symbol}</td><td><Badge value={r.direction} /></td>
                <td>{r.swept_side === "BUYSIDE" ? "buyside" : "sellside"} {px(r.swept_level)}</td>
                <td>{dateTime(r.sweep_ts)} ({r.bars_ago} bars ago)</td>
                <td title={r.entry_basis}>{px(r.entry)}{r.filled_at ? "" : " *"}</td>
                <td>{px(r.stop)}</td><td>{px(r.target)}</td><td className={r.rr_below_min ? "neg" : undefined}
                  title={r.rr_below_min ? "Below the strategy's minimum R:R at the actual entry (the open gapped)" : undefined}>
                  {num(r.risk_reward)}{r.rr_below_min ? " ⚠" : ""}</td>
                <td>{STATUS_TEXT[r.status]}</td>
                <td>{r.backtest_id ? <Link to={`/backtests/${r.backtest_id}`}><Badge value={r.backtest_status} /></Link>
                  : <span className="muted">not tested</span>}</td>
                <td><button onClick={() => setSelected(r.symbol)} aria-label={`chart ${r.symbol}`}>Chart</button></td>
              </tr>
            ))}</tbody>
          </table>
        )}
        {rows.some((r) => !r.filled_at) ? <p className="muted">* pending: the entry is the next bar's open; the sweep close is shown.</p> : null}
        {rows.some((r) => r.rr_below_min) ? (
          <p className="muted">⚠ R:R below the strategy's minimum at the actual entry: the next open gapped toward the target, so the trade no longer qualifies.</p>
        ) : null}
      </Card>
      {current ? (
        <Card title={`${current.symbol} ${current.timeframe}: ${current.direction} after a ${current.swept_side.toLowerCase()} sweep`}>
          <p>
            Range {px(current.range_low)} to {px(current.range_high)} · wick {px(current.sweep_extreme)} · entry {px(current.entry)} ·
            stop {px(current.stop)} · target {px(current.target)} · R:R {num(current.risk_reward)} · last close {px(current.last_close)}
          </p>
          {current.backtest_status !== "VALIDATED" ? (
            <p className="warn" role="note">
              {current.backtest_status === "NOT_TESTED"
                ? `${current.strategy} has not been backtested on ${current.symbol} ${current.timeframe}; default parameters are used. Run it in the Strategy Lab or the Market Scan first.`
                : `${current.strategy} was REJECTED in backtesting on ${current.symbol} ${current.timeframe}: this setup has no proven edge.`}
            </p>
          ) : null}
          <SetupChart setup={current} />
        </Card>
      ) : null}
    </div>
  );
}
