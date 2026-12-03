import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";

import { useJob, useRecommendation, useRecommendations, useReplay, useStartJob } from "../api/hooks";
import { Chart } from "../components/Plot";
import type { TradeSetup } from "../api/types";
import { Badge, Card, Empty, ErrorBox, GateList, Loading, Reasoning, ScoreTable } from "../components/ui";
import { scoreFigure } from "../lib/charts";
import { dateTime, pct, price, signed } from "../lib/format";

/** Entry/stop/targets for the current direction, labelled by whether a validated strategy backs it. */
export function SetupCard({ setup, action }: { setup: TradeSetup | null; action: string }) {
  if (!setup) {
    return (
      <Card title="Trade setup">
        <p className="muted">No setup: no validated signal and the technical bias is neutral.</p>
      </Card>
    );
  }
  const actionable = setup.validated && (action === "LONG" || action === "SHORT");
  return (
    <Card title={actionable ? "Trade setup (validated)" : "Trade setup (unvalidated, for study)"}>
      <div data-testid="setup" className={actionable ? "setup validated" : "setup unvalidated"}>
        {!actionable ? (
          <p className="warn" role="note">
            {setup.validated
              ? `Backed by a validated strategy, but the action is ${action}: see the gates below.`
              : "No validated strategy confirms this setup. It follows the technical bias only and is not a recommendation to trade."}
          </p>
        ) : null}
        <table>
          <tbody>
            <tr><th>Direction</th><td><Badge value={setup.direction} /></td></tr>
            <tr><th>Entry</th><td>{price(setup.entry_price)}</td></tr>
            <tr><th>Stop loss</th><td>{price(setup.stop_loss)}</td></tr>
            {setup.take_profit.map((t) => (
              <tr key={t.label}><th>Take profit {t.label}</th><td>{price(t.price)} ({t.r_multiple.toFixed(1)}R)</td></tr>
            ))}
            <tr><th>Risk : reward</th><td>{setup.risk_reward_ratio.toFixed(2)}</td></tr>
            <tr><th>Size</th><td>{setup.position_size} units · risk {price(setup.risk_amount)}</td></tr>
            <tr><th>Risk limits</th><td className={setup.approved ? "pos" : "neg"}>{setup.approved ? "pass" : "fail"}</td></tr>
          </tbody>
        </table>
        <p className="muted">Basis: {setup.basis}</p>
      </div>
    </Card>
  );
}

export function RecommendationList() {
  const [action, setAction] = useState("");
  const [symbol, setSymbol] = useState("");
  const list = useRecommendations({ action: action || undefined, symbol: symbol || undefined });
  const start = useStartJob("/recommendations/run");
  const job = useJob(start.data?.job_id);
  const [runSymbol, setRunSymbol] = useState("");
  const [runTf, setRunTf] = useState("1d");

  function run(e: FormEvent) {
    e.preventDefault();
    start.mutate({ symbol: runSymbol, timeframe: runTf });
  }
  const recId = job.data?.result?.["recommendation_id"] as string | undefined;

  return (
    <div>
      <h1>Trade Recommendations</h1>
      <Card title="Run the pipeline for a symbol">
        <form onSubmit={run} className="form inline" aria-label="run pipeline">
          <input placeholder="symbol, e.g. EUR_USD" value={runSymbol} onChange={(e) => setRunSymbol(e.target.value.toUpperCase())} />
          <select value={runTf} onChange={(e) => setRunTf(e.target.value)} aria-label="pipeline timeframe">
            <option value="1d">1d</option><option value="4h">4h</option><option value="1h">1h</option><option value="15m">15m</option><option value="5m">5m</option>
          </select>
          <button type="submit" disabled={!runSymbol || start.isPending}>Run pipeline</button>
        </form>
        {start.error ? <ErrorBox error={start.error} /> : null}
        {job.data ? (
          <p data-testid="pipeline-status">Job {job.data.id.slice(0, 8)}: <strong>{job.data.status}</strong>
            {recId ? <> · <Link to={`/recommendations/${recId}`}>open recommendation</Link></> : null}</p>
        ) : null}
      </Card>
      <div className="toolbar">
        <label>Symbol<input value={symbol} onChange={(e) => setSymbol(e.target.value.toUpperCase())} /></label>
        <label>Action
          <select value={action} onChange={(e) => setAction(e.target.value)} aria-label="action">
            <option value="">all</option><option>LONG</option><option>SHORT</option><option>WATCHLIST</option><option>HOLD</option>
          </select>
        </label>
      </div>
      <Card title="Recommendations">
        {list.isLoading ? <Loading /> : list.error ? <ErrorBox error={list.error} /> : !list.data?.items.length ? (
          <Empty>No recommendations.</Empty>
        ) : (
          <table>
            <thead><tr><th>As of</th><th>Symbol</th><th>Action</th><th>Score</th><th>Confidence</th><th>Setup</th><th>Entry</th><th>Stop</th><th>Failed gates</th></tr></thead>
            <tbody>{list.data.items.map((r) => (
              <tr key={r.id}>
                <td><Link to={`/recommendations/${r.id}`}>{dateTime(r.as_of)}</Link></td><td>{r.symbol}</td>
                <td><Badge value={r.action} /></td><td>{signed(r.score)}</td><td>{pct(r.confidence_score)}</td>
                <td>{r.setup ? <>{r.setup.direction} <span className="muted">{r.setup.validated ? "validated" : "unvalidated"}</span></> : "—"}</td>
                <td>{price(r.setup?.entry_price ?? r.entry_price)}</td><td>{price(r.setup?.stop_loss ?? r.stop_loss)}</td>
                <td>{r.gates.filter((g) => !g.passed).map((g) => g.name).join(", ") || "—"}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </Card>
    </div>
  );
}

export function RecommendationDetail() {
  const { id } = useParams();
  const rec = useRecommendation(id);
  const replay = useReplay(id);
  if (rec.isLoading) return <Loading />;
  if (rec.error) return <ErrorBox error={rec.error} />;
  const r = rec.data;
  if (!r) return null;
  return (
    <div>
      <h1>{r.symbol} {r.timeframe} <Badge value={r.action} /></h1>
      <p className="muted">As of {dateTime(r.as_of)} · score {signed(r.score)} · confidence {pct(r.confidence_score)}</p>
      {r.action === "LONG" || r.action === "SHORT" ? (
        <Card title="Trade plan (research only)">
          <p>{r.entry_type} entry {price(r.entry_price)} · stop {price(r.stop_loss)} · size {r.position_size} units</p>
          <p>Take profit: {r.take_profit.map((t) => `${t.label} ${price(t.price)}`).join(" · ")}</p>
        </Card>
      ) : null}
      <SetupCard setup={r.setup} action={r.action} />
      <div className="grid2">
        <Card title="Score breakdown">
          <Chart testId="score" figure={scoreFigure(r.score_breakdown)} />
        </Card>
        <Card title="Gates"><GateList gates={r.gates} /></Card>
      </div>
      <Card title="Components"><ScoreTable components={r.score_breakdown} /></Card>
      <Card title="Reasoning"><Reasoning lines={r.reasoning} /></Card>
      <Card title="Agent outputs used" actions={
        <button onClick={() => replay.mutate()} disabled={replay.isPending}>Replay from stored outputs</button>}>
        <table><tbody>{Object.entries(r.agent_output_ids).map(([k, v]) => (
          <tr key={k}><td>{k}</td><td className="mono">{v}</td></tr>
        ))}</tbody></table>
        {replay.error ? <ErrorBox error={replay.error} /> : null}
        {replay.data ? (
          <p data-testid="replay" className={replay.data.reproducible ? "pos" : "neg"}>
            {replay.data.reproducible ? "Reproducible: recomputed decision matches the stored one."
              : `Not reproducible: ${replay.data.differences.join(", ")}`}
          </p>
        ) : null}
      </Card>
      <p className="disclaimer">{r.disclaimer}</p>
    </div>
  );
}
