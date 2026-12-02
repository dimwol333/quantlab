// Market Scan: backtest every strategy on every symbol, then rank the latest results.
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { useJob, useLeaderboard, useStartJob } from "../api/hooks";
import { Badge, Card, Empty, ErrorBox, Loading } from "../components/ui";
import { day, num, pct } from "../lib/format";

export default function MarketScan() {
  const [timeframe, setTimeframe] = useState("1d");
  const [assetClass, setAssetClass] = useState("");
  const [onlyValidated, setOnlyValidated] = useState(false);
  const start = useStartJob("/backtests/scan");
  const job = useJob(start.data?.job_id);
  const running = job.data?.status === "PENDING" || job.data?.status === "RUNNING";
  const finished = job.data?.status === "SUCCEEDED" || job.data?.status === "FAILED";
  const qc = useQueryClient();
  useEffect(() => {
    // Pick up the scan's last backtests once it ends.
    if (finished) void qc.invalidateQueries({ queryKey: ["leaderboard"] });
  }, [finished, qc]);
  const board = useLeaderboard(
    { timeframe, asset_class: assetClass || undefined, status: onlyValidated ? "VALIDATED" : undefined },
    running ? 10_000 : false,
  );
  const progress = job.data?.result as
    | { done?: number; total?: number; VALIDATED?: number; REJECTED?: number; ERROR?: number }
    | null
    | undefined;

  function run(e: FormEvent) {
    e.preventDefault();
    start.mutate({ timeframe, ...(assetClass ? { asset_class: assetClass } : {}) });
  }

  const rows = board.data ?? [];
  const validated = rows.filter((r) => r.status === "VALIDATED").length;
  return (
    <div>
      <h1>Market Scan</h1>
      <p className="muted">
        Backtests every strategy on every symbol with the same strict validation as the Strategy Lab, then ranks the
        latest result for each pair: validated first, then by checks passed and holdout Sharpe. Load prices for the
        timeframe first (e.g. <code>ingest-all 4h</code>).
      </p>
      <Card title="Run a scan">
        <form onSubmit={run} className="form inline" aria-label="scan">
          <label>Timeframe
            <select value={timeframe} onChange={(e) => setTimeframe(e.target.value)} aria-label="timeframe">
              <option value="1d">1d</option><option value="4h">4h</option><option value="1h">1h</option>
            </select>
          </label>
          <label>Markets
            <select value={assetClass} onChange={(e) => setAssetClass(e.target.value)} aria-label="markets">
              <option value="">stocks and FX</option><option value="STOCK">stocks</option><option value="FX">FX and metals</option>
            </select>
          </label>
          <button type="submit" disabled={start.isPending || running}>{running ? "Scanning…" : "Run scan"}</button>
        </form>
        {start.error ? <ErrorBox error={start.error} /> : null}
        {job.data ? (
          <p data-testid="scan-status">
            Scan {job.data.status}
            {progress?.total ? <> · {progress.done ?? 0} / {progress.total} backtests · validated {progress.VALIDATED ?? 0} ·
              rejected {progress.REJECTED ?? 0} · errors {progress.ERROR ?? 0}</> : null}
            {job.data.error ? <span className="error"> {job.data.error}</span> : null}
          </p>
        ) : null}
      </Card>
      <Card title={`Ranked results (${timeframe})${rows.length ? ` · ${validated} of ${rows.length} validated` : ""}`}>
        <label className="toolbar">
          <input type="checkbox" checked={onlyValidated} onChange={(e) => setOnlyValidated(e.target.checked)} />
          only validated
        </label>
        {board.isLoading ? <Loading /> : board.error ? <ErrorBox error={board.error} /> : !rows.length ? (
          <Empty>No backtests on this timeframe yet. Run a scan.</Empty>
        ) : (
          <table data-testid="leaderboard">
            <thead><tr><th>#</th><th>Symbol</th><th>Strategy</th><th>Status</th><th>Checks</th><th>Holdout Sharpe</th>
              <th>Holdout return</th><th>Holdout trades</th><th>Deflated Sharpe</th><th>Failed checks</th><th>Data to</th></tr></thead>
            <tbody>{rows.map((r, i) => (
              <tr key={r.backtest_id}>
                <td>{i + 1}</td><td>{r.symbol}</td>
                <td><Link to={`/backtests/${r.backtest_id}`}>{r.strategy}</Link></td>
                <td><Badge value={r.status} /></td><td>{r.checks_passed}/{r.checks_total}</td>
                <td>{num(r.oos_sharpe)}</td><td>{pct(r.oos_total_return)}</td><td>{r.oos_trades ?? "—"}</td>
                <td>{num(r.deflated_sharpe, 3)}</td>
                <td className="muted">{r.failed_checks.join(", ") || "—"}</td><td>{day(r.data_end)}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
