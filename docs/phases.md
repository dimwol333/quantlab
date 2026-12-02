# Build phases

The original brief referenced "the 6 phases at the end" but the list was not
included (the message was cut off after the frontend charts line). This is the
plan used instead (see ASSUMPTIONS.md A-01). Each phase starts with
`docker compose up` and must pass `make test`.

| # | Phase | Scope |
|---|-------|-------|
| 1 | Foundation + Agent 1 (Market data) | Compose stack, config, Alembic + TimescaleDB, JWT auth, jobs, agent_runs audit, DataProvider interface + yfinance / OANDA / Alpha Vantage FX / Finnhub / FRED adapters, OHLCV validation, gaps, corporate actions, economic + earnings calendars, Celery Beat, `/auth`, `/market-data`, `/jobs` |
| 2 | Agents 2 + 3 (Technical, Fundamental) | Indicators vs reference values, trend/structure/S-R/regimes; SEC EDGAR + FRED macro point-in-time stores; `/analysis` |
| 3 | Agent 4 (News & sentiment) | RSS + Finnhub news, dedupe, local FinBERT, optional LLM summariser behind an interface, recency-decayed aggregates; `/news` |
| 4 | Agents 7 + 5 (Risk, Strategy research) | Position sizing and limits (needed by backtests), strategy interface, 3 reference strategies, realistic fills/costs, holdout, walk-forward, Monte Carlo, regimes, sensitivity, DSR, rejection rules; `/risk`, `/strategies`, `/backtests` |
| 5 | Agents 6 + 8 + orchestration | Forecast ensemble with Brier/reliability, master decision gates + weighted score, Celery pipeline; `/forecasts`, `/recommendations` |
| 6 | Frontend + E2E | React/TS/Vite pages, candlestick charts with indicators and S/R, Playwright E2E |
