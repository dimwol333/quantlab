import { useMemo } from "react";
import { Link } from "react-router-dom";

import { useEconomicEvents, useProviders, useRecommendations, useSeries } from "../api/hooks";
import { Badge, Card, Empty, ErrorBox, Loading } from "../components/ui";
import { dateTime, pct } from "../lib/format";

export default function MarketOverview() {
  const series = useSeries();
  const providers = useProviders();
  const { start, end } = useMemo(() => {
    const now = new Date();
    return { start: now.toISOString(), end: new Date(now.getTime() + 7 * 86_400_000).toISOString() };
  }, []);
  const events = useEconomicEvents(start, end);
  const recs = useRecommendations({});

  return (
    <div>
      <h1>Market Overview</h1>
      <div className="grid2">
        <Card title="Latest recommendations">
          {recs.isLoading ? <Loading /> : recs.error ? <ErrorBox error={recs.error} /> : recs.data?.items.length ? (
            <table>
              <thead><tr><th>Symbol</th><th>Action</th><th>Confidence</th><th>As of</th></tr></thead>
              <tbody>
                {recs.data.items.slice(0, 10).map((r) => (
                  <tr key={r.id}>
                    <td>{r.symbol}</td>
                    <td><Link to={`/recommendations/${r.id}`}><Badge value={r.action} /></Link></td>
                    <td>{pct(r.confidence_score)}</td><td>{dateTime(r.as_of)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Empty>No recommendations yet. Run the pipeline from the Recommendations page.</Empty>}
        </Card>
        <Card title="High-impact events (next 7 days)">
          {events.isLoading ? <Loading /> : events.error ? <ErrorBox error={events.error} /> : events.data?.items.length ? (
            <ul className="plain">
              {events.data.items.map((e, i) => (
                <li key={i}><strong>{dateTime(e.scheduled_at)}</strong> {e.currency ?? e.country} — {e.event_name}</li>
              ))}
            </ul>
          ) : <Empty>No high-impact events scheduled.</Empty>}
        </Card>
      </div>
      <Card title="Stored market data">
        {series.isLoading ? <Loading /> : series.error ? <ErrorBox error={series.error} /> : series.data?.length ? (
          <table>
            <thead><tr><th>Symbol</th><th>Class</th><th>TF</th><th>Bars</th><th>From</th><th>Last bar</th><th>Open gaps</th><th>Source</th></tr></thead>
            <tbody>
              {series.data.map((s) => (
                <tr key={`${s.symbol}-${s.timeframe}`}>
                  <td>{s.symbol}</td><td>{s.asset_class}</td><td>{s.timeframe}</td><td>{s.bar_count}</td>
                  <td>{dateTime(s.first_ts)}</td><td>{dateTime(s.last_ts)}</td>
                  <td className={s.open_gaps ? "neg" : ""}>{s.open_gaps}</td><td>{s.source}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <Empty>No bars stored yet. Backfill from the API or wait for the scheduler.</Empty>}
      </Card>
      <Card title="Data providers">
        {providers.isLoading ? <Loading /> : providers.error ? <ErrorBox error={providers.error} /> : (
          <table>
            <thead><tr><th>Provider</th><th>Capability</th><th>Status</th></tr></thead>
            <tbody>
              {providers.data?.map((p) => (
                <tr key={p.name}><td>{p.name}</td><td>{p.capability}</td>
                  <td className={p.enabled ? "pos" : "muted"}>{p.enabled ? "enabled" : p.reason}</td></tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
