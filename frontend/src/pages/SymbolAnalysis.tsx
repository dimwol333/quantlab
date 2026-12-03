// Forex Analysis and Stock Analysis share this page (asset_class filter).
import { useEffect, useState } from "react";

import {
  useBars,
  useIndicators,
  useLatestFundamental,
  useLatestSentiment,
  useLatestTechnical,
  useRunAnalysis,
  useSymbols,
} from "../api/hooks";
import type { AssetClass, ForecastOutput, FundamentalOutput, NewsSentimentOutput, TechnicalOutput, Timeframe } from "../api/types";
import { Chart } from "../components/Plot";
import { Badge, Card, Empty, ErrorBox, Loading, ProbabilityBar, Reasoning } from "../components/ui";
import { candleFigure } from "../lib/charts";
import { dateTime, num, pct, price } from "../lib/format";

function Technical({ symbol, timeframe }: { symbol: string; timeframe: Timeframe }) {
  const latest = useLatestTechnical(symbol, timeframe);
  const run = useRunAnalysis<TechnicalOutput>("technical");
  const out = latest.data?.output;
  return (
    <Card title="Technical (Agent 2)" actions={
      <button onClick={() => run.mutate({ symbol, timeframe })} disabled={run.isPending}>Run technical</button>}>
      {run.error ? <ErrorBox error={run.error} /> : null}
      {latest.isLoading ? <Loading /> : !out ? <Empty>No technical analysis stored yet.</Empty> : (
        <>
          <p><Badge value={out.technical_bias} /> confidence {pct(out.confidence)} · trend {out.trend} ·
            volatility {out.volatility_regime} · structure {out.market_structure.label} · as of {dateTime(out.as_of)}</p>
          <p>Support: {out.support_levels.map((l) => price(l.price)).join(", ") || "—"} · Resistance:{" "}
            {out.resistance_levels.map((l) => price(l.price)).join(", ") || "—"}</p>
          <Reasoning lines={out.reasoning} />
        </>
      )}
    </Card>
  );
}

function Fundamental({ symbol }: { symbol: string }) {
  const latest = useLatestFundamental(symbol);
  const run = useRunAnalysis<FundamentalOutput>("fundamental");
  const out = latest.data?.output;
  return (
    <Card title="Fundamental (Agent 3)" actions={
      <button onClick={() => run.mutate({ symbol })} disabled={run.isPending}>Run fundamental</button>}>
      {run.error ? <ErrorBox error={run.error} /> : null}
      {latest.isLoading ? <Loading /> : !out ? <Empty>No fundamental analysis stored yet.</Empty> : (
        <>
          <p><Badge value={out.fundamental_bias} /> confidence {pct(out.confidence_score)} · as of {dateTime(out.as_of)}</p>
          <ul className="plain">
            {[...out.bullish_factors.map((f) => ({ f, k: "pos" })), ...out.bearish_factors.map((f) => ({ f, k: "neg" }))]
              .map(({ f, k }) => <li key={`${k}-${f.metric}`} className={k}>{f.detail} <span className="muted">({f.source})</span></li>)}
          </ul>
          {out.warnings.length ? <p className="muted">{out.warnings.join(" · ")}</p> : null}
        </>
      )}
    </Card>
  );
}

function Sentiment({ symbol }: { symbol: string }) {
  const latest = useLatestSentiment(symbol);
  const run = useRunAnalysis<NewsSentimentOutput>("sentiment");
  const out = latest.data?.output;
  return (
    <Card title="News sentiment (Agent 4)" actions={
      <button onClick={() => run.mutate({ symbol })} disabled={run.isPending}>Run sentiment</button>}>
      {latest.isLoading ? <Loading /> : !out ? <Empty>No sentiment run stored yet.</Empty> : (
        <>
          <p><Badge value={out.sentiment_bias} /> score {num(out.sentiment_score, 3)} · confidence {pct(out.confidence)} ·
            {" "}{out.article_count} article(s)</p>
          <ul className="plain">
            {out.items.map((i) => (
              <li key={i.article_id}>
                <a href={i.sources[0]?.url} target="_blank" rel="noopener noreferrer">{i.title}</a>{" "}
                <span className="muted">{i.sources[0]?.publisher} · {num(i.sentiment_score, 2)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}

function Forecast({ symbol, timeframe }: { symbol: string; timeframe: Timeframe }) {
  const run = useRunAnalysis<ForecastOutput>("forecast");
  const out = run.data?.output;
  return (
    <Card title="Forecast (Agent 6)" actions={
      <button onClick={() => run.mutate({ symbol, timeframe })} disabled={run.isPending}>
        {run.isPending ? "Forecasting…" : "Run forecast"}</button>}>
      {run.error ? <ErrorBox error={run.error} /> : null}
      {!out ? <Empty>Probabilities over the next bars, never certainties. Run a forecast to see them.</Empty> : (
        <>
          <ProbabilityBar bullish={out.bullish_probability} neutral={out.neutral_probability} bearish={out.bearish_probability} />
          <p>Range after {out.horizon} bars (p10 / p50 / p90): {price(out.expected_range.p10)} / {price(out.expected_range.p50)} /{" "}
            {price(out.expected_range.p90)} · confidence {pct(out.confidence)} · calibrated {String(out.calibrated)} ·
            Brier {num(out.brier_score, 4)} vs reference {num(out.brier_reference, 4)}</p>
          <ul className="plain">{out.statements.map((s, i) => <li key={i}>{s}</li>)}</ul>
          <p className="muted">Models: {out.models.map((m) => `${m.name} ${m.kept ? "kept" : "dropped"}`).join(", ")}</p>
        </>
      )}
    </Card>
  );
}

export default function SymbolAnalysis({ assetClass, title }: { assetClass: AssetClass; title: string }) {
  const symbols = useSymbols(assetClass);
  const [symbol, setSymbol] = useState<string>();
  const [timeframe, setTimeframe] = useState<Timeframe>("1d");
  useEffect(() => {
    if (!symbol && symbols.data?.items.length) setSymbol(symbols.data.items[0]?.ticker);
  }, [symbol, symbols.data]);
  const bars = useBars(symbol, timeframe);
  const first = bars.data?.items[0]?.ts;
  const indicators = useIndicators(symbol, timeframe, first);
  const tech = useLatestTechnical(symbol, timeframe);

  return (
    <div>
      <h1>{title}</h1>
      <div className="toolbar">
        <label>Symbol
          <select value={symbol ?? ""} onChange={(e) => setSymbol(e.target.value)} aria-label="symbol">
            {symbols.data?.items.map((s) => <option key={s.ticker} value={s.ticker}>{s.ticker}</option>)}
          </select>
        </label>
        <label>Timeframe
          <select value={timeframe} onChange={(e) => setTimeframe(e.target.value as Timeframe)} aria-label="timeframe">
            <option value="5m">5m</option><option value="15m">15m</option><option value="1h">1h</option><option value="4h">4h</option><option value="1d">1d</option>
          </select>
        </label>
      </div>
      {symbols.error ? <ErrorBox error={symbols.error} /> : null}
      {!symbol ? <Empty>No {assetClass} symbols in the universe.</Empty> : (
        <>
          <Card title={`${symbol} ${timeframe} — candles, SMA 20/50/200, Bollinger, support/resistance`}>
            {bars.isLoading ? <Loading /> : bars.error ? <ErrorBox error={bars.error} /> : bars.data?.items.length ? (
              <Chart testId="candles" figure={candleFigure(bars.data.items, indicators.data?.items ?? [],
                tech.data?.output.support_levels ?? [], tech.data?.output.resistance_levels ?? [])} />
            ) : <Empty>No bars stored for {symbol} {timeframe}.</Empty>}
          </Card>
          <div className="grid2">
            <Technical symbol={symbol} timeframe={timeframe} />
            <Forecast symbol={symbol} timeframe={timeframe} />
            <Fundamental symbol={symbol} />
            <Sentiment symbol={symbol} />
          </div>
        </>
      )}
    </div>
  );
}
