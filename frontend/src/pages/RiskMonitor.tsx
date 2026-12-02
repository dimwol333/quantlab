import { useState, type FormEvent } from "react";

import { useAddPosition, useAssessRisk, useCreatePortfolio, usePortfolios } from "../api/hooks";
import { Badge, Card, Empty, ErrorBox, LimitChecks, Loading, Reasoning } from "../components/ui";
import { money, pct, price } from "../lib/format";

export default function RiskMonitor() {
  const portfolios = usePortfolios();
  const create = useCreatePortfolio();
  const [selected, setSelected] = useState<number>();
  const pf = portfolios.data?.find((p) => p.id === selected) ?? portfolios.data?.[0];
  const add = useAddPosition(pf?.id);
  const assess = useAssessRisk();
  const [name, setName] = useState("research");
  const [equity, setEquity] = useState("100000");
  const [pos, setPos] = useState({ symbol: "", direction: "LONG", units: "", entry_price: "", stop_price: "" });
  const [req, setReq] = useState({ symbol: "", direction: "LONG", entry_price: "", stop_price: "" });

  function createPf(e: FormEvent) {
    e.preventDefault();
    create.mutate({ name, account_currency: "USD", equity });
  }
  function addPos(e: FormEvent) {
    e.preventDefault();
    add.mutate({ ...pos, units: Number(pos.units), opened_at: new Date().toISOString() });
  }
  function runAssess(e: FormEvent) {
    e.preventDefault();
    assess.mutate({
      symbol: req.symbol, direction: req.direction,
      ...(pf ? { portfolio_id: pf.id } : { equity: "100000", account_currency: "USD" }),
      ...(req.entry_price ? { entry_price: req.entry_price } : {}),
      ...(req.stop_price ? { stop_price: req.stop_price } : {}),
    });
  }

  const out = assess.data?.output;
  const dd = pf ? 1 - Number(pf.equity) / Number(pf.peak_equity) : 0;
  return (
    <div>
      <h1>Portfolio Risk Monitor</h1>
      <p className="muted">Paper portfolios for risk limits only. Nothing here is sent to a broker.</p>
      <div className="grid2">
        <Card title="Portfolios">
          {portfolios.isLoading ? <Loading /> : portfolios.error ? <ErrorBox error={portfolios.error} /> : portfolios.data?.length ? (
            <>
              <select value={pf?.id} onChange={(e) => setSelected(Number(e.target.value))} aria-label="portfolio">
                {portfolios.data.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
              {pf ? (
                <>
                  <p>Equity {money(pf.equity, pf.account_currency)} · peak {money(pf.peak_equity)} · drawdown {pct(dd)}</p>
                  {pf.open_positions.length ? (
                    <table>
                      <thead><tr><th>Symbol</th><th>Dir</th><th>Units</th><th>Entry</th><th>Stop</th></tr></thead>
                      <tbody>{pf.open_positions.map((p) => (
                        <tr key={p.id}><td>{p.symbol}</td><td>{p.direction}</td><td>{p.units}</td>
                          <td>{price(p.entry_price)}</td><td>{price(p.stop_price)}</td></tr>
                      ))}</tbody>
                    </table>
                  ) : <Empty>No open positions.</Empty>}
                </>
              ) : null}
            </>
          ) : <Empty>No portfolios yet.</Empty>}
          <form onSubmit={createPf} className="form inline" aria-label="create portfolio">
            <input value={name} onChange={(e) => setName(e.target.value)} aria-label="portfolio name" />
            <input value={equity} onChange={(e) => setEquity(e.target.value)} aria-label="equity" />
            <button type="submit">Create portfolio</button>
          </form>
          {create.error ? <ErrorBox error={create.error} /> : null}
          {pf ? (
            <form onSubmit={addPos} className="form inline" aria-label="add position">
              <input placeholder="symbol" value={pos.symbol} onChange={(e) => setPos({ ...pos, symbol: e.target.value.toUpperCase() })} />
              <select value={pos.direction} onChange={(e) => setPos({ ...pos, direction: e.target.value })}><option>LONG</option><option>SHORT</option></select>
              <input placeholder="units" value={pos.units} onChange={(e) => setPos({ ...pos, units: e.target.value })} />
              <input placeholder="entry" value={pos.entry_price} onChange={(e) => setPos({ ...pos, entry_price: e.target.value })} />
              <input placeholder="stop" value={pos.stop_price} onChange={(e) => setPos({ ...pos, stop_price: e.target.value })} />
              <button type="submit">Record paper position</button>
            </form>
          ) : null}
          {add.error ? <ErrorBox error={add.error} /> : null}
        </Card>
        <Card title="Assess a trade (Agent 7)">
          <form onSubmit={runAssess} className="form" aria-label="assess">
            <label>Symbol<input value={req.symbol} onChange={(e) => setReq({ ...req, symbol: e.target.value.toUpperCase() })} /></label>
            <label>Direction
              <select value={req.direction} onChange={(e) => setReq({ ...req, direction: e.target.value })}><option>LONG</option><option>SHORT</option></select>
            </label>
            <label>Entry (optional)<input value={req.entry_price} onChange={(e) => setReq({ ...req, entry_price: e.target.value })} /></label>
            <label>Stop (optional; default ATR × 2)<input value={req.stop_price} onChange={(e) => setReq({ ...req, stop_price: e.target.value })} /></label>
            <button type="submit" disabled={!req.symbol || assess.isPending}>Assess</button>
          </form>
          {assess.error ? <ErrorBox error={assess.error} /> : null}
          {out ? (
            <div data-testid="risk-result">
              <p><Badge value={out.approved ? "APPROVED" : "NOT APPROVED"} /> {out.direction} {out.units} units
                {out.lots !== null ? ` (${out.lots.toFixed(2)} lots)` : ""} · entry {price(out.entry_price)} · stop {price(out.stop_loss)} ·
                risk {money(out.actual_risk_amount, out.account_currency)} · R:R {out.risk_reward_ratio.toFixed(2)}</p>
              <p>Targets: {out.take_profit_targets.map((t) => `${t.label} ${price(t.price)}`).join(" · ")}</p>
              <LimitChecks checks={out.limit_checks} />
              <Reasoning lines={out.reasoning} />
            </div>
          ) : null}
        </Card>
      </div>
    </div>
  );
}
