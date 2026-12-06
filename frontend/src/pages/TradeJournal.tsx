// Trade Journal: record your own trades and measure whether *you* have an edge.
import { useState, type FormEvent } from "react";

import { downloadFile } from "../api/client";
import { useJournalMutations, useJournalSetups, useJournalStats, useJournalTrades, useSymbols } from "../api/hooks";
import type { JournalBreakdown, JournalTrade } from "../api/types";
import { Chart } from "../components/Plot";
import { Badge, Card, Empty, ErrorBox, Loading } from "../components/ui";
import { journalCurveFigure } from "../lib/charts";
import { dateTime, num, pct, price, signed } from "../lib/format";

const nowLocal = () => {
  const d = new Date();
  d.setSeconds(0, 0);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
};
const sr = (x: number | null, digits: number) => (x === null ? "—" : signed(x, digits));
const toIso = (local: string) => new Date(local).toISOString();

const EMPTY = {
  symbol: "XAU_USD", account: "DEMO", direction: "LONG", setup: "", entry_time: nowLocal(), entry_price: "",
  stop_price: "", target_price: "", exit_time: "", exit_price: "", risk_amount: "", account_balance: "", pnl: "",
  followed_plan: true, notes: "",
};

function Breakdown({ title, rows }: { title: string; rows: JournalBreakdown[] }) {
  if (!rows.length) return null;
  return (
    <table>
      <thead><tr><th>{title}</th><th>Trades</th><th>Win rate</th><th>Avg R</th><th>Total R</th></tr></thead>
      <tbody>{rows.map((r) => (
        <tr key={r.key}><td>{r.key}</td><td>{r.trades}</td><td>{pct(r.win_rate)}</td>
          <td className={(r.avg_r ?? 0) >= 0 ? "pos" : "neg"}>{sr(r.avg_r, 2)}</td><td>{signed(r.total_r, 1)}</td></tr>
      ))}</tbody>
    </table>
  );
}

function CloseForm({ trade, onDone }: { trade: JournalTrade; onDone: () => void }) {
  const { update } = useJournalMutations();
  const [exitPrice, setExitPrice] = useState("");
  const [exitTime, setExitTime] = useState(nowLocal());
  const [pnl, setPnl] = useState("");
  function submit(e: FormEvent) {
    e.preventDefault();
    update.mutate(
      { id: trade.id, exit_price: exitPrice, exit_time: toIso(exitTime), ...(pnl ? { pnl } : {}) },
      { onSuccess: onDone },
    );
  }
  return (
    <form onSubmit={submit} className="form inline" aria-label={`close trade ${trade.id}`}>
      <input placeholder="exit price" value={exitPrice} onChange={(e) => setExitPrice(e.target.value)} aria-label="exit price" />
      <input type="datetime-local" value={exitTime} onChange={(e) => setExitTime(e.target.value)} aria-label="exit time" />
      <input placeholder="P/L (optional)" value={pnl} onChange={(e) => setPnl(e.target.value)} aria-label="P/L" />
      <button type="submit" disabled={!exitPrice || update.isPending}>Save exit</button>
      {update.error ? <ErrorBox error={update.error} /> : null}
    </form>
  );
}

export default function TradeJournal() {
  const [account, setAccount] = useState("");
  const [setup, setSetup] = useState("");
  const filters = { account: account || undefined, setup: setup || undefined };
  const trades = useJournalTrades(filters);
  const stats = useJournalStats(filters);
  const setups = useJournalSetups();
  const symbols = useSymbols("FX");
  const { create, remove } = useJournalMutations();
  const [form, setForm] = useState(EMPTY);
  const [closing, setClosing] = useState<number>();
  const set = (k: keyof typeof EMPTY) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });

  function add(e: FormEvent) {
    e.preventDefault();
    const opt = (k: keyof typeof EMPTY) => (form[k] ? { [k]: form[k] } : {});
    create.mutate(
      {
        symbol: form.symbol, account: form.account, direction: form.direction, setup: form.setup,
        entry_time: toIso(form.entry_time), entry_price: form.entry_price, stop_price: form.stop_price,
        ...opt("target_price"), ...opt("risk_amount"), ...opt("account_balance"), ...opt("pnl"),
        ...(form.exit_price && form.exit_time ? { exit_price: form.exit_price, exit_time: toIso(form.exit_time) } : {}),
        followed_plan: form.followed_plan, notes: form.notes,
      },
      { onSuccess: () => setForm({ ...EMPTY, symbol: form.symbol, account: form.account, setup: form.setup, entry_time: nowLocal() }) },
    );
  }

  const s = stats.data;
  return (
    <div>
      <h1>Trade Journal</h1>
      <p className="muted">
        Record every trade you take (demo or live) and QuantLab measures your real edge with the same standard as the
        backtests. Aim for 100+ closed trades before trusting any result. Nothing here is sent to a broker.
      </p>
      <div className="toolbar">
        <label>Account
          <select value={account} onChange={(e) => setAccount(e.target.value)} aria-label="account filter">
            <option value="">all</option><option value="DEMO">demo</option><option value="LIVE">live</option>
          </select>
        </label>
        <label>Setup
          <select value={setup} onChange={(e) => setSetup(e.target.value)} aria-label="setup filter">
            <option value="">all</option>
            {setups.data?.map((x) => <option key={x}>{x}</option>)}
          </select>
        </label>
        <button onClick={() => void downloadFile("/api/v1/journal/export.csv", "quantlab-journal.csv",
          { account: account || undefined })}>Export CSV</button>
      </div>

      <Card title="Your edge">
        {stats.isLoading ? <Loading /> : stats.error ? <ErrorBox error={stats.error} /> : s ? (
          <div data-testid="journal-stats">
            <p className={s.avg_r !== null && s.avg_r > 0 && (s.t_stat ?? 0) >= 2 ? "verdict pos" : "verdict warn"} role="status">
              {s.verdict}
            </p>
            <table className="metrics">
              <tbody>
                <tr><th>Closed trades</th><td>{s.trades}</td><th>Win rate</th><td>{pct(s.win_rate)}</td>
                  <th>Break-even win rate</th><td>{pct(s.breakeven_win_rate)}</td></tr>
                <tr><th>Average R</th><td className={(s.avg_r ?? 0) >= 0 ? "pos" : "neg"}>{sr(s.avg_r, 2)}</td>
                  <th>Total R</th><td>{signed(s.total_r, 1)}</td><th>Profit factor</th><td>{num(s.profit_factor)}</td></tr>
                <tr><th>t-stat</th><td>{num(s.t_stat)}</td><th>Max drawdown</th><td>{num(s.max_drawdown_r, 1)}R</td>
                  <th>Longest losing streak</th><td>{s.longest_losing_streak}</td></tr>
                <tr><th>Avg win / loss</th><td>{sr(s.avg_win_r, 2)} / {sr(s.avg_loss_r, 2)}</td>
                  <th>Total P/L</th><td>{s.total_pnl === null ? "—" : num(s.total_pnl, 2)}</td><th></th><td></td></tr>
              </tbody>
            </table>
            {s.equity_curve.length ? <Chart testId="journal-curve" figure={journalCurveFigure(s.equity_curve)} /> : null}
            <h3>Risk rules</h3>
            <ul className="plain" data-testid="journal-rules">
              <li className={s.rules.oversized_trades.length ? "neg" : "pos"}>
                {s.rules.oversized_trades.length} trade(s) risked more than {s.rules.max_risk_pct}% of the account
              </li>
              <li className={s.rules.trades_after_daily_limit.length ? "neg" : "pos"}>
                {s.rules.trades_after_daily_limit.length} trade(s) taken after {s.rules.daily_loss_limit} losses in the same day
              </li>
              {s.rules.trades_without_risk_info ? (
                <li className="muted">{s.rules.trades_without_risk_info} trade(s) without risk amount and balance (risk % unknown)</li>
              ) : null}
            </ul>
            <div className="grid2">
              <Breakdown title="Setup" rows={s.by_setup} />
              <Breakdown title="Session (NY time)" rows={s.by_session} />
              <Breakdown title="Direction" rows={s.by_direction} />
              <Breakdown title="Day" rows={s.by_weekday} />
              <Breakdown title="Plan" rows={s.by_plan} />
            </div>
          </div>
        ) : null}
      </Card>

      <Card title="Add a trade">
        <form onSubmit={add} className="form" aria-label="add trade">
          <div className="form inline">
            <label>Symbol<select value={form.symbol} onChange={set("symbol")} aria-label="symbol">
              {(symbols.data?.items ?? [{ ticker: "XAU_USD" }]).map((x) => <option key={x.ticker}>{x.ticker}</option>)}
            </select></label>
            <label>Account<select value={form.account} onChange={set("account")} aria-label="account">
              <option value="DEMO">demo</option><option value="LIVE">live</option></select></label>
            <label>Direction<select value={form.direction} onChange={set("direction")} aria-label="direction">
              <option>LONG</option><option>SHORT</option></select></label>
            <label>Setup<input value={form.setup} onChange={set("setup")} list="journal-setups" aria-label="setup"
              placeholder="e.g. 4h range sweep" /></label>
            <datalist id="journal-setups">{setups.data?.map((x) => <option key={x} value={x} />)}</datalist>
          </div>
          <div className="form inline">
            <label>Entry time<input type="datetime-local" value={form.entry_time} onChange={set("entry_time")} aria-label="entry time" /></label>
            <label>Entry<input value={form.entry_price} onChange={set("entry_price")} aria-label="entry price" /></label>
            <label>Stop<input value={form.stop_price} onChange={set("stop_price")} aria-label="stop price" /></label>
            <label>Target<input value={form.target_price} onChange={set("target_price")} aria-label="target price" placeholder="optional" /></label>
          </div>
          <div className="form inline">
            <label>Risk amount<input value={form.risk_amount} onChange={set("risk_amount")} aria-label="risk amount" placeholder="e.g. 5" /></label>
            <label>Account balance<input value={form.account_balance} onChange={set("account_balance")} aria-label="account balance" placeholder="e.g. 500" /></label>
            <label>Exit time<input type="datetime-local" value={form.exit_time} onChange={set("exit_time")} aria-label="new exit time" /></label>
            <label>Exit<input value={form.exit_price} onChange={set("exit_price")} aria-label="new exit price" placeholder="if already closed" /></label>
            <label>P/L<input value={form.pnl} onChange={set("pnl")} aria-label="new P/L" placeholder="optional" /></label>
          </div>
          <label className="check"><input type="checkbox" checked={form.followed_plan}
            onChange={(e) => setForm({ ...form, followed_plan: e.target.checked })} aria-label="followed plan" /> I followed my plan</label>
          <label>Notes<textarea rows={2} value={form.notes} onChange={set("notes")} aria-label="notes" /></label>
          <button type="submit" disabled={!form.setup || !form.entry_price || !form.stop_price || create.isPending}>Add trade</button>
        </form>
        {create.error ? <ErrorBox error={create.error} /> : null}
      </Card>

      <Card title={`Trades${trades.data ? ` (${trades.data.total})` : ""}`}>
        {trades.isLoading ? <Loading /> : trades.error ? <ErrorBox error={trades.error} /> : !trades.data?.items.length ? (
          <Empty>No trades yet. Add your first one above.</Empty>
        ) : (
          <table data-testid="journal-trades">
            <thead><tr><th>Entry</th><th>Symbol</th><th>Acct</th><th>Dir</th><th>Setup</th><th>Session</th><th>Entry</th>
              <th>Stop</th><th>Target</th><th>Exit</th><th>R</th><th>Risk %</th><th></th></tr></thead>
            <tbody>{trades.data.items.map((t) => (
              <tr key={t.id}>
                <td>{dateTime(t.entry_time)}</td><td>{t.symbol}</td><td>{t.account.toLowerCase()}</td>
                <td><Badge value={t.direction} /></td><td>{t.setup}{t.followed_plan ? "" : " ⚠"}</td><td>{t.session}</td>
                <td>{price(t.entry_price)}</td><td>{price(t.stop_price)}</td><td>{price(t.target_price)}</td>
                <td>{t.status === "OPEN" ? (closing === t.id ? <CloseForm trade={t} onDone={() => setClosing(undefined)} />
                  : <button onClick={() => setClosing(t.id)}>Close…</button>) : price(t.exit_price)}</td>
                <td className={(t.r_multiple ?? 0) >= 0 ? "pos" : "neg"}>{t.r_multiple === null ? "open" : signed(t.r_multiple, 2)}</td>
                <td>{t.risk_pct === null ? "—" : `${num(t.risk_pct, 2)}%`}</td>
                <td><button aria-label={`delete trade ${t.id}`} onClick={() => {
                  if (window.confirm("Delete this trade?")) remove.mutate(t.id);
                }}>Delete</button></td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
