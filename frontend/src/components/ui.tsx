// Small shared UI pieces.
import type { ReactNode } from "react";

import type { Gate, LimitCheck, ScoreComponent } from "../api/types";
import { biasClass, num, pct, signed } from "../lib/format";

export function Loading({ what = "Loading" }: { what?: string }) {
  return <p className="muted" role="status">{what}…</p>;
}

export function ErrorBox({ error }: { error: unknown }) {
  const msg = error instanceof Error ? error.message : String(error);
  return <p className="error" role="alert">{msg}</p>;
}

export function Card({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="card" aria-label={title}>
      <header className="card-header">
        <h2>{title}</h2>
        {actions}
      </header>
      {children}
    </section>
  );
}

export function Badge({ value }: { value: string }) {
  return <span className={`badge ${biasClass(value)}`}>{value}</span>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="muted">{children}</p>;
}

export function Disclaimer() {
  return (
    <p className="disclaimer" role="note">
      Research output for human review. Not investment advice. This system never places orders.
    </p>
  );
}

/** Stacked bullish / neutral / bearish probability bar. */
export function ProbabilityBar({ bullish, neutral, bearish }: { bullish: number; neutral: number; bearish: number }) {
  return (
    <div className="probbar" aria-label="probabilities">
      <span className="pos" style={{ width: pct(bullish, 0) }} title={`bullish ${pct(bullish)}`}>{pct(bullish, 0)}</span>
      <span className="neutral" style={{ width: pct(neutral, 0) }} title={`neutral ${pct(neutral)}`}>{pct(neutral, 0)}</span>
      <span className="neg" style={{ width: pct(bearish, 0) }} title={`bearish ${pct(bearish)}`}>{pct(bearish, 0)}</span>
    </div>
  );
}

export function GateList({ gates }: { gates: Gate[] }) {
  return (
    <ul className="gates">
      {gates.map((g) => (
        <li key={g.name} className={g.passed ? "pass" : "fail"}>
          <strong>{g.passed ? "PASS" : "FAIL"}</strong> {g.name}
          {!g.passed && g.effect ? <em> → {g.effect}</em> : null}
          <div className="muted">{g.detail}</div>
        </li>
      ))}
    </ul>
  );
}

export function LimitChecks({ checks }: { checks: LimitCheck[] }) {
  return (
    <table>
      <thead><tr><th>Check</th><th>Result</th><th>Value</th><th>Limit</th><th>Detail</th></tr></thead>
      <tbody>
        {checks.map((c) => (
          <tr key={c.name} className={c.passed ? "pass" : "fail"}>
            <td>{c.name}</td><td>{c.passed ? "PASS" : "FAIL"}</td><td>{num(c.value, 4)}</td>
            <td>{num(c.limit, 4)}</td><td>{c.detail}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function ScoreTable({ components }: { components: ScoreComponent[] }) {
  return (
    <table>
      <thead><tr><th>Agent</th><th>Value</th><th>Weight</th><th>Contribution</th><th>Fact</th><th>Output id</th></tr></thead>
      <tbody>
        {components.map((c) => (
          <tr key={c.agent}>
            <td>{c.agent}</td><td>{signed(c.value)}</td><td>{num(c.weight, 2)}</td>
            <td className={c.contribution > 0 ? "pos" : c.contribution < 0 ? "neg" : ""}>{signed(c.contribution, 4)}</td>
            <td>{c.fact}</td><td className="mono">{c.output_id ?? "missing"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function Reasoning({ lines }: { lines: string[] }) {
  return <ol className="reasoning">{lines.map((l, i) => <li key={i}>{l}</li>)}</ol>;
}
