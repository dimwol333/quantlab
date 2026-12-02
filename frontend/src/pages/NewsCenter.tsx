import { useState } from "react";

import { useNews } from "../api/hooks";
import { Badge, Card, Empty, ErrorBox, Loading } from "../components/ui";
import { dateTime, num } from "../lib/format";

export default function NewsCenter() {
  const [symbol, setSymbol] = useState("");
  const [impact, setImpact] = useState("");
  const [offset, setOffset] = useState(0);
  const news = useNews({ symbol: symbol || undefined, impact: impact || undefined, offset });

  return (
    <div>
      <h1>News Center</h1>
      <div className="toolbar">
        <label>Symbol<input value={symbol} onChange={(e) => { setSymbol(e.target.value.toUpperCase()); setOffset(0); }} placeholder="e.g. XAU_USD" /></label>
        <label>Impact
          <select value={impact} onChange={(e) => { setImpact(e.target.value); setOffset(0); }} aria-label="impact">
            <option value="">all</option><option>HIGH</option><option>MEDIUM</option><option>LOW</option>
          </select>
        </label>
      </div>
      <Card title={`Articles${news.data ? ` (${news.data.total})` : ""}`}>
        {news.isLoading ? <Loading /> : news.error ? <ErrorBox error={news.error} /> : !news.data?.items.length ? (
          <Empty>No articles match.</Empty>
        ) : (
          <ul className="articles">
            {news.data.items.map((a) => (
              <li key={a.id} data-testid="article">
                <div className="article-title">
                  {a.sentiment ? <Badge value={a.sentiment.impact_level} /> : null}{" "}
                  <a href={a.sources[0]?.url} target="_blank" rel="noopener noreferrer">{a.title}</a>
                </div>
                <div className="muted">
                  {a.sources.map((s) => (
                    <span key={s.url}>{s.publisher} · {dateTime(s.published_at)} · <a href={s.url} target="_blank" rel="noopener noreferrer">source</a></span>
                  ))}
                </div>
                {a.sentiment ? (
                  <div>
                    <span className={a.sentiment.sentiment_score > 0 ? "pos" : a.sentiment.sentiment_score < 0 ? "neg" : ""}>
                      {a.sentiment.label} {num(a.sentiment.sentiment_score, 2)}
                    </span>{" "}
                    · assets {a.sentiment.affected_assets.join(", ") || "—"} · {a.sentiment.summary}
                    <span className="muted"> ({a.sentiment.summary_method}; cites article {a.sentiment.summary_sources.join(", ")})</span>
                  </div>
                ) : <div className="muted">Not scored yet (sentiment model unavailable or pending).</div>}
              </li>
            ))}
          </ul>
        )}
        {news.data && news.data.total > 25 ? (
          <div className="pager">
            <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 25))}>Previous</button>
            <button disabled={offset + 25 >= news.data.total} onClick={() => setOffset(offset + 25)}>Next</button>
          </div>
        ) : null}
      </Card>
    </div>
  );
}
