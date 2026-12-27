import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { useJob, useStartJob, useStrategies, useSymbols } from "../api/hooks";
import type { Timeframe } from "../api/types";
import { Card, ErrorBox, Loading } from "../components/ui";

export default function StrategyLab() {
  const strategies = useStrategies();
  const symbols = useSymbols();
  const [strategy, setStrategy] = useState("");
  const [symbol, setSymbol] = useState("");
  const [timeframe, setTimeframe] = useState<Timeframe>("1d");
  const [grid, setGrid] = useState("");
  const [avoidNews, setAvoidNews] = useState(false);
  const [gridError, setGridError] = useState<string | null>(null);
  const start = useStartJob("/backtests");
  const job = useJob(start.data?.job_id);
  const selected = strategies.data?.find((s) => s.name === strategy);

  useEffect(() => {
    if (!strategy && strategies.data?.[0]) setStrategy(strategies.data[0].name);
  }, [strategy, strategies.data]);
  useEffect(() => {
    if (!symbol && symbols.data?.items[0]) setSymbol(symbols.data.items[0].ticker);
  }, [symbol, symbols.data]);
  useEffect(() => {
    if (selected) setGrid(JSON.stringify(selected.default_grid, null, 2));
  }, [selected]);

  function submit(e: FormEvent) {
    e.preventDefault();
    let parsed: unknown;
    try {
      parsed = JSON.parse(grid);
    } catch {
      setGridError("Grid must be valid JSON: {\"param\": [values]}");
      return;
    }
    setGridError(null);
    start.mutate({ strategy, symbol, timeframe, grid: parsed, avoid_news: avoidNews });
  }

  const backtestId = job.data?.result?.["backtest_id"] as string | undefined;
  return (
    <div>
      <h1>Strategy Lab</h1>
      {strategies.isLoading ? <Loading /> : strategies.error ? <ErrorBox error={strategies.error} /> : (
        <Card title="Configure and run a backtest (optimisation + walk-forward + holdout + Monte Carlo)">
          <form onSubmit={submit} className="form" aria-label="backtest">
            <label>Strategy
              <select value={strategy} onChange={(e) => setStrategy(e.target.value)} aria-label="strategy">
                {strategies.data?.map((s) => <option key={s.name} value={s.name}>{s.name}</option>)}
              </select>
            </label>
            <label>Symbol
              <select value={symbol} onChange={(e) => setSymbol(e.target.value)} aria-label="symbol">
                {symbols.data?.items.map((s) => <option key={s.ticker}>{s.ticker}</option>)}
              </select>
            </label>
            <label>Timeframe
              <select value={timeframe} onChange={(e) => setTimeframe(e.target.value as Timeframe)} aria-label="timeframe">
                <option value="5m">5m</option><option value="15m">15m</option><option value="1h">1h</option><option value="4h">4h</option><option value="1d">1d</option>
              </select>
            </label>
            {selected ? <p className="muted">{selected.description} · version {selected.version} ({selected.code_hash})</p> : null}
            <label>Parameter grid (JSON)
              <textarea rows={6} value={grid} onChange={(e) => setGrid(e.target.value)} aria-label="grid" />
            </label>
            <label className="check"><input type="checkbox" checked={avoidNews} aria-label="avoid news"
              onChange={(e) => setAvoidNews(e.target.checked)} /> Avoid news: skip entries within 1 hour of any red-folder news (4h and 1d: CPI, FOMC and NFP only)</label>
            <button type="submit" disabled={start.isPending || !strategy || !symbol}>Run backtest</button>
          </form>
          {gridError ? <p className="error" role="alert">{gridError}</p> : null}
          {start.error ? <ErrorBox error={start.error} /> : null}
          {job.data ? (
            <div className="job" data-testid="job-status">
              Job {job.data.id.slice(0, 8)}: <strong>{job.data.status}</strong>
              {job.data.error ? <span className="error"> {job.data.error}</span> : null}
              {backtestId ? <> · status <strong>{String(job.data.result?.["status"])}</strong> ·{" "}
                <Link to={`/backtests/${backtestId}`}>open backtest</Link></> : null}
            </div>
          ) : null}
        </Card>
      )}
    </div>
  );
}
