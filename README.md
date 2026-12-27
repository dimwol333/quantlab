# QuantLab — research and decision support for FX and US stocks

> **This is a research tool, not a trading bot.** It never places orders and never
> connects to a broker for execution. Every output is research for a human to review.

Status: **all 6 phases built** (eight agents, per-symbol pipeline, web UI, E2E tests).
See `docs/phases.md`.

## Quick start

```bash
cp .env.example .env        # optional: compose has dev-only defaults
docker compose up -d --build
```

- Web app: http://localhost:3000 (React; nginx proxies `/api` to the API)
- API docs: http://localhost:8000/docs
- Health check: http://localhost:8000/health
- Log in with `admin` / `dev-only-change-me`, or the values in your `.env`.

```bash
make test           # everything below, in order
make test-backend   # ruff + ruff format --check + mypy + pytest with coverage (>= 85%)
make test-frontend  # tsc + Vitest with coverage thresholds
make e2e            # Playwright in Chromium against an isolated stack on SYNTHETIC data
make logs
make ingest SYMBOL=AAPL TF=1d
docker compose exec api python -m app.cli ingest-all                     # every symbol, daily bars
docker compose exec api python -m app.cli ingest-all --asset-class STOCK # stocks only (no key needed)
make calendars
```

To call the API directly, first get a token, then start a backfill job and poll it:

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/token \
  -d "username=admin&password=dev-only-change-me" | python3 -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
curl -s -X POST localhost:8000/api/v1/market-data/backfill -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"symbol":"EUR_USD","timeframe":"1h"}'
curl -s localhost:8000/api/v1/jobs/<job_id> -H "Authorization: Bearer $TOKEN"
```

Run the analysis agents (the series needs at least 220 daily bars):

```bash
curl -s -X POST localhost:8000/api/v1/analysis/technical -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"symbol":"EUR_USD","timeframe":"1d"}'
curl -s -X POST localhost:8000/api/v1/analysis/fundamentals/refresh -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"symbols":["AAPL"]}'
curl -s -X POST localhost:8000/api/v1/analysis/fundamental -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"symbol":"AAPL"}'
```

News sentiment needs the FinBERT model, exported once on a machine with internet access:

```bash
make finbert                      # writes ./models/finbert (model.onnx, tokenizer.json, config.json)
curl -s -X POST localhost:8000/api/v1/news/refresh -H "Authorization: Bearer $TOKEN"
curl -s -X POST localhost:8000/api/v1/news/sentiment -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"symbol":"AAPL"}'
```

Research a strategy (async job; poll `/api/v1/jobs/{id}`, then read `/api/v1/backtests`), and size a trade:

```bash
curl -s -X POST localhost:8000/api/v1/backtests -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"strategy":"ma_crossover_atr","symbol":"EUR_USD","timeframe":"1d"}'
curl -s -X POST localhost:8000/api/v1/risk/assess -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"symbol":"EUR_USD","direction":"LONG","equity":"100000","account_currency":"USD"}'
```

Run the full per-symbol pipeline (market data → technical, fundamental and news in parallel →
strategy signal → forecast → risk → decision) and read the recommendation:

```bash
curl -s -X POST localhost:8000/api/v1/recommendations/run -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"symbol":"EUR_USD","timeframe":"1d"}'
curl -s "localhost:8000/api/v1/recommendations?symbol=EUR_USD" -H "Authorization: Bearer $TOKEN"
curl -s localhost:8000/api/v1/recommendations/<id>/replay -H "Authorization: Bearer $TOKEN"
```

## Symbol universe (forex and metals)

`config/symbols.yaml` lists gold and silver (`XAU_USD`, `XAG_USD`) and 17 FX pairs
(majors and main crosses). Symbols removed from the list are marked inactive on the
next bootstrap; their stored data is kept. Daily bars come from Yahoo Finance (no
key; gold and silver from COMEX futures). Live intraday FX needs `OANDA_API_TOKEN`.

## Intraday history from HistData.com (free)

1. On histdata.com, download the **1-minute "Generic ASCII"** (or MetaTrader) files
   for the pairs you want, e.g. XAUUSD and EURUSD, one zip per year.
2. Put the zips in `data/histdata/` in this folder (no need to unzip).
3. Import (builds 1h and 4h bars on the FX calendar and corrects HistData's clock,
   which is an hour off its documentation in summer; A-145):

```bash
docker compose exec api python -m app.cli import-csv /data/histdata
```

For the 5m/15m strategies add `--timeframes 5m,15m,1h,4h` (5-minute history for
17 years of gold is about 1.3 million bars).

Add `--timeframes 1h,4h,1d --replace` to also replace the Yahoo daily series. A series
is never mixed with another source; re-importing the same files is safe. Imported
series are not updated automatically: import newer files to extend them.

## News filter

Every backtest splits its trades into those entered within an hour of high-impact
("red folder") news and the rest (all currencies on 5m, 15m and 1h bars; only US CPI,
Fed decisions and jobs reports on 4h and 1d): see the **news** table under
"Regimes" on the backtest page. Tick **Avoid news** in the Strategy Lab or Market Scan to
skip those entries; the live signal of a strategy validated that way skips them too.
Dates are in `config/news_calendar.yaml` and `config/red_news.csv`. The full list is
complete to 7 April 2025; from then to October 2026 it holds only CPI, FOMC and NFP, and
from October 2026 to March 2027 the main releases of each currency (A-147).

## Web app

Pages: Market Overview, Forex Analysis, Stock Analysis (candlesticks with SMA 20/50/200,
Bollinger bands and support/resistance lines; run technical, forecast, fundamental and
sentiment agents), News Center (every item links to its source), Strategy Lab (configure
a parameter grid and run a backtest job), Backtesting Dashboard (checks, IS/holdout
metrics, equity and drawdown, walk-forward, Monte Carlo, DSR, sensitivity heatmap,
regimes, trade log), Market Scan (backtest every strategy on every symbol for a
timeframe and rank the results), Liquidity Setups (recent liquidity sweeps on every
symbol with entry, stop, target and a chart of the range and the sweep), Portfolio Risk Monitor (paper portfolios, Agent 7
sizing and limits), Trade Journal (log your own demo and live trades and see whether
*you* have an edge) and Trade Recommendations (pipeline runs on 1d/4h/1h, score
breakdown, gates, full reasoning, replay).

**Trade Journal.** Record each trade you take: pair, demo or live, direction, setup
name, entry time and price, stop, optional target, exit, money at risk and account
balance, whether you followed your plan, notes. QuantLab works out each trade's R
multiple from the prices (so results compare across lot sizes) and shows win rate,
average R, the break-even win rate, profit factor, a t-statistic with a plain-language
verdict, the cumulative-R curve, max drawdown and losing streak, results by setup,
session (New York time), direction, weekday and plan discipline, and two risk-rule
checks: trades that risked more than 1% of the account, and trades taken after two
losses on the same day. Export everything as CSV. Nothing is sent to a broker.

Every recommendation shows a **trade setup** (entry, stop, take-profit levels, R:R,
size). It is marked *validated* only when a VALIDATED strategy's current signal backs
it; otherwise it follows the technical bias and is labelled *unvalidated, for study*.
The action (LONG/SHORT/WATCHLIST/HOLD) is still decided by the gates.

Strategies: `ma_crossover_atr`, `rsi_mean_reversion`, `donchian_breakout`,
`trend_pullback`, `macd_trend`, `bollinger_reversion`, `liquidity_sweep`,
`session_sweep`, `asia_sweep` and `london_sweep`, each also as a `_trend` version that
only takes sweeps with the 50-day trend (fade a sweep of the swing range,
the previous day, the Asia session or the London session; take-profit at the
opposite liquidity; see ASSUMPTIONS A-130 and A-133), and `one_candle_4h` (the 9:00
New York 4h candle's manipulation-then-distribution model on 1h bars; A-137), and
`one_candle_ict` / `one_candle_ict_smt`: the full version on 5m/15m bars with 4h/daily
FVG, order-block and breaker context, Type 1/Type 2 bias, CISD or inverse-FVG
entries and optional SMT against silver (A-138, A-139), and `candle_range_4h`
(2nd 4h candle sweeps the 1st candle's high/low and closes back inside; enter at the
3rd candle's open, stop beyond the wick, 2R target; A-142), and
`prev_day_break_retest` (two 30m closes beyond yesterday's high/low, enter on the
retest, 1:2 target; 5m or 15m bars; A-146). Nothing in the UI can place an order.

Frontend development with hot reload (API from `docker compose up`):

```bash
cd frontend && npm ci && npm run dev    # http://localhost:5173, proxies /api to :8000
```

`make e2e` creates a separate `quantlab_e2e` database, fills it with clearly labelled
synthetic bars, news and events (`backend/scripts/e2e_seed.py`, source `synthetic-e2e`),
starts its own API, worker (Redis db 1) and frontend, runs Playwright, then stops them.
Your `quantlab` database is never touched.

## Documentation

- `docs/architecture.md`: diagrams, the ingestion sequence, folder structure
- `docs/erd.md`: database ERD
- `ASSUMPTIONS.md`: every decision made where the brief was ambiguous
- `DATA_SOURCES.md`: providers, keys, free-tier terms, how to add a provider
- `docs/scoring.md`: confidence formulas, per agent

## Corporate proxies

If `docker compose build` fails with TLS errors behind an intercepting proxy, put
the proxy's CA certificate (`*.crt`) in `docker/certs/`. The image trusts it at
build time. The directory is git-ignored apart from `.gitkeep`.
