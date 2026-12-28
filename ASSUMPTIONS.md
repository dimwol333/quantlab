# Assumptions and decisions

Where the brief was ambiguous, the simplest sound option was chosen and recorded here.

## Process

- **A-01 Phases.** The brief's phase list was cut off. The six phases in
  `docs/phases.md` were defined instead. Agent 7 (risk) comes before Agent 5
  (backtesting) because backtest sizing uses Agent 7's rules.
- **A-02 Versions.** "SQLAlchemy 2.0" is pinned to the latest 2.0.x (2.0.58),
  not 2.1. pandas 3.1 / numpy 2.5 were chosen because vectorbt 1.2.2 (needed
  in Phase 4, Python 3.12 compatible) requires pandas ≥ 3.0.3 and numpy ≥ 2.4.6.
- **A-03 No frontend before Phase 6.** Following "leave later work out entirely".

## Time and bars

- **A-10 Bar timestamp = bar open time, UTC.**
- **A-11 Stock sessions** follow the NYSE calendar (`exchange_calendars`, XNYS),
  including holidays and early closes. 1h bars start at the session open
  (09:30 ET), so they fall on :30 in UTC. The last bar of a session is
  truncated at the close. 4h bars start at the open and at open+4h. Daily bars
  are stamped with the session open.
- **A-12 Stock 4h bars** are aggregated from 1h bars, because yfinance has no
  4h interval. A 4h bar is emitted only if all of its 1h bars exist, so missing
  data becomes a gap and never a thinner bar.
- **A-13 FX week** runs Sunday 17:00 to Friday 17:00 New York time. FX holidays
  are not modelled: bars missing around Christmas or New Year are recorded as gaps.
- **A-14 FX alignment** depends on the source. OANDA uses `dailyAlignment=17`
  (New York): 4h bars start at 17/21/01/05/09/13 NY and daily bars at 17:00 NY.
  Alpha Vantage daily bars are stamped 00:00 UTC on the reported date.
- **A-15 One source per series.** A (symbol, timeframe) series keeps the source
  that built it. If that source is unavailable, ingestion fails with a clear
  error instead of mixing sources with different alignment. To switch, delete
  the series and backfill again.
- **A-16 Only completed bars are stored.** A bar is dropped, with a warning,
  if the provider flags it incomplete or if its end time is after `as_of`.
- **A-17 Bars off the trading calendar are rejected**, not stored. Examples:
  pre-market bars, weekend FX bars, and timestamps outside the requested window.
- **A-18 Gaps** are checked only between the first and last stored bar of the
  window; history before the first bar is "not loaded", not a gap. A gap is
  marked resolved when a later ingest fills it. Nothing is forward-filled.
- **A-19 Incremental updates** fetch again from `last_ts − 3 bars`
  (configurable), so late provider corrections replace stored values (upsert).

## Prices

- **A-20 Raw and adjusted prices share one row.** `open..close` hold raw prices.
  `adj_open..adj_close` hold split- and dividend-adjusted prices for stocks and
  are NULL for FX. This keeps the required unique key `(symbol, timeframe, ts)`.
  `GET /ohlcv?adjusted=true` returns the adjusted columns with `adjusted=true`.
- **A-21 Yahoo prices** with `auto_adjust=False` are split-adjusted. Raw prices
  are rebuilt by multiplying by later split ratios. Adjusted prices use the
  CRSP/Yahoo method: multiply by `1 − dividend / previous close` for each later
  dividend. Volume is stored raw (split-unadjusted).
- **A-22 Adjustment refresh.** When an incremental update finds a new split or
  dividend, the whole stored series is fetched again, because adjusted prices
  before the action change.
- **A-23 Precision.** Prices are `NUMERIC(24,10)`. Stock raw prices from Yahoo
  floats are rounded to 6 dp and adjusted prices to 10 dp. The API serialises
  decimals as strings.
- **A-24 FX volume** is tick volume (`volume_type=TICK`). Alpha Vantage gives no
  volume, so it is NULL.

## Calendars

- **A-30 Economic calendar.** Finnhub is tried first. Its economic calendar is
  reported to be premium-only, and a 401/403 makes the adapter step aside. The
  fallback is FRED release dates for a configured list of US releases, with
  time of day (08:30 ET) and impact taken from `config/economic_calendar.yaml`.
  The first provider that succeeds wins; providers are not merged.
- **A-31 Not covered without Finnhub premium:** non-US releases and central-bank
  meetings (FOMC, ECB, BoJ). This matters for the Phase 5 event gate on FX.
- **A-32 Earnings time of day** is approximate: BMO 08:00 ET, AMC 16:30 ET,
  DMH 12:00 ET, unknown 00:00 ET. `published_at` deliberately errs late; an
  unknown hour is treated as end of day, which keeps point-in-time use safe.
- **A-33 Universe-wide agent runs** (calendar ingestion) use `symbol = "ALL"`.

## Audit, jobs, security

- **A-40 Market-data agent runs** store the input, a fingerprint of the
  provider batch (sha256 and count) and the full output. They do not store the
  raw batch itself; the accepted bars are in `ohlcv`.
- **A-41 Job state lives in the `jobs` table** (source of truth). Celery is only
  the transport. A batch job (`ohlcv_update_all`) is FAILED only if every unit
  failed; partial failures are listed in `result.errors`.
- **A-42 Beat-triggered work creates job rows** (`created_by = "beat"`), so all
  work is auditable the same way.
- **A-43 Auth.** HS256 JWT access tokens and bcrypt password hashes. A single
  admin is seeded from `ADMIN_USERNAME`/`ADMIN_PASSWORD` on every `migrate` run,
  and the password is reset if it changed. Read endpoints need any
  authenticated user; adding symbols needs an admin.
- **A-44 Dev defaults.** Compose ships dev-only fallback secrets so
  `docker compose up` works without a `.env`. With `APP_ENV=production` the
  app refuses them: the JWT secret must be at least 32 bytes and the admin
  password at least 16.
- **A-45 Git commit hash** comes from the `GIT_COMMIT` env/build arg (default
  `unknown`) and is stamped on every agent run.

## Phase 2 — Technical and fundamental analysis

- **A-50 TA-Lib conventions.** Indicators follow TA-Lib: EMA seeded with an SMA;
  Wilder smoothing for RSI, ATR and ADX; TA-Lib's n−1 seed for DI sums; the MACD
  fast EMA aligned to the slow one; Bollinger Bands with population std. The
  tests compare against TA-Lib output stored in
  `tests/fixtures/indicator_reference.json`, generated offline by
  `generate_indicator_reference.py`. TA-Lib is not a runtime dependency.
- **A-51 VWAP (stocks only).** Intraday VWAP is anchored to the NYSE session;
  daily bars use a rolling 20-bar VWAP. VWAP uses the same prices as the rest
  of the analysis (adjusted for stocks) with raw volume.
- **A-52 Technical runs** use the last 600 completed bars at `as_of`; a bar is
  used only after its close time. Fewer than 220 bars fails the run
  (`InsufficientDataError`, recorded as FAILED, HTTP 422).
- **A-53 Swings are confirmed** only once 3 bars after them exist, so the most
  recent 3 bars never form a swing. This avoids lookahead.
- **A-54 Indicator storage.** Per-bar indicator values are stored as JSON
  floats in `indicators`, keyed by `params_hash` (a hash of the indicator
  parameters). They are derived statistics, not prices or money. Price levels
  in agent outputs (S/R, VWAP, swings) are Decimals rounded to instrument
  precision: JPY pairs 3 dp, other FX 5, stocks 2 (4 below $1).
- **A-55 Analysis runs are synchronous** (`POST /analysis/technical|fundamental`)
  because they only read stored data. Data collection (SEC, FRED) runs as jobs.
- **A-56 SEC publication time.** Company facts give only the filing date, so
  `published_at` = 23:59:59 New York on that date. This is conservative: data
  can appear later than it really was, never earlier.
- **A-57 Annual data only.** Fundamentals use 10-K and 10-K/A facts with a
  ~1-year duration, keyed by period end. For each period the value from the
  latest filing at `as_of` wins, so restatements count only from when they
  were filed. A higher-priority concept (config order) wins when several report
  the same period.
- **A-58 Split-safe EPS growth.** EPS growth takes both years from the same
  10-K, which already restates them for any split. Historical P/E pairs the raw
  close on fiscal year end with the EPS as filed for that year.
- **A-59 Debt** = LongTermDebt (or LongTermDebtNoncurrent) + LongTermDebtCurrent
  (or DebtCurrent). Leases and commercial paper are not included. EBITDA =
  operating income + D&A. Shares for EV come from
  `dei:EntityCommonStockSharesOutstanding`.
- **A-60 Macro point-in-time.** Revised series (CPI, GDP, unemployment) use
  ALFRED vintages: `published_at` = vintage start date, end of day New York.
  Market series (policy rates, yields) use the current vintage with
  `published_at` = observation date + a configured lag. If FRED refuses a
  vintage request, the adapter falls back to the lag rule and emits a warning.
- **A-61 Stale and missing macro series are excluded,** with a warning, never
  substituted. No free FRED source was found for non-US 2-year yields, so the
  yield-spread factors are unavailable except for pairs where both currencies
  have one configured (currently none). Several OECD-sourced FRED series are
  discontinued or lag badly; the `max_age_days` check catches this.
- **A-62 Policy-rate series.** GBP, JPY and AUD use OECD "central bank rate"
  series (monthly, lagged), so their stance updates late. USD and EUR use daily
  official series (DFEDTARU, ECBDFR).

## Phase 3 — News and sentiment

- **A-70 FinBERT runs on ONNX Runtime.** ProsusAI/finbert is exported once with
  `make finbert` (PyTorch and transformers in a separate one-off container)
  into `./models/finbert`. The worker runs it with `onnxruntime` and
  `tokenizers`, single-threaded on CPU for reproducible scores. This keeps
  PyTorch (gigabytes) out of the application image. The model version is a
  hash of `model.onnx` and is stored with every score.
- **A-71 Without the model** articles are still ingested and deduplicated, but
  no sentiment is computed; `GET /news/model` and the job results say why.
  Scoring runs later (`POST /news/score`, or the next ingest). Agent 4 then
  reads the most recent stored model version and adds a warning.
- **A-72 Text is the feed excerpt.** RSS descriptions and Finnhub summaries are
  stored; full article pages are not scraped (copyright and terms). FinBERT
  scores "title. excerpt". Items without a publication time are skipped,
  because point-in-time use needs one.
- **A-73 LLM summariser and "temperature 0".** The optional summariser calls
  Claude (`claude-opus-5-5`, effort `low`) through the official `anthropic`
  SDK. Current Claude models reject sampling parameters, so `temperature=0`
  cannot be sent. Determinism comes instead from a JSON schema on the output,
  validation (it must cite only provided article ids), and storing the summary
  once: replays read the stored text. Server-side refusal fallbacks are
  enabled (`fallbacks: "default"`). Any rejection falls back to the extractive
  summary with a warning. The extractive summary (title plus leading
  sentences) is the default and needs no key.
- **A-74 Agent runs stay deterministic.** LLM and FinBERT calls happen only in
  the item-scoring step, whose outputs are stored. The per-asset aggregation
  (Agent 4) reads stored rows only, so it reproduces exactly.
- **A-75 Deduplication.** An article is a duplicate when it has the same
  normalised content hash as a canonical article (any time), or a word
  3-shingle Jaccard similarity of at least 0.85 with a canonical article
  published within 48h. The earliest stored article stays canonical.
  Duplicates are kept, linked via `duplicate_of`, but excluded from scoring
  and aggregation. The same URL is never stored twice.
- **A-76 FX direction.** An article that mentions both currencies of a pair (or
  the pair itself) has an ambiguous direction for the pair and is excluded
  from that pair's aggregate (counted in `ambiguous_excluded`).
- **A-77 Entity matching is rule-based** (tickers, company core names, currency
  keywords in `config/news.yaml`). It misses indirect mentions (products,
  executives) and can over-match common words used as company names.

## Phase 4 — Risk and strategy research

- **A-80 Own backtest engine; vectorbt for verification.** Next-bar-open fills,
  intrabar stops with gap handling, Agent 7 risk-based sizing on equity at
  signal time, and FX swap need exact control, so the engine is a small
  bar-by-bar loop. vectorbt 1.2.2 (pinned, Python 3.12 compatible) is a
  test-only dependency: a test replays the engine's trades in vectorbt and
  requires identical per-trade P&L. This keeps numba, scipy, plotly and
  matplotlib out of the runtime image.
- **A-81 Fills and costs.** A signal on bar t's close fills at bar t+1's open.
  Each side pays half the spread plus slippage (stocks in bps, FX in pips),
  stop exits included. A stop is checked from the entry bar on and fills at
  `min(open, stop)` for longs (gap) and `max(open, stop)` for shorts.
  Commission is max(minimum, per unit × units) per side. A reversal is an exit
  and an entry at the same open. An open position at the end of the window
  closes at the last close (`END`).
- **A-82 FX swap** accrues per New York 17:00 rollover held, as calendar days:
  a Friday-to-Monday hold accrues 3. This replaces the market's
  Wednesday-triple convention with the same weekly total. Rates are annual
  fractions of notional in `config/backtest.yaml`.
- **A-83 Account currency and conversion.** Backtests run in USD. A JPY-quoted
  pair converts P&L with 1/USD_JPY (its own close, or for crosses the latest
  completed USD_JPY daily close). Before the first conversion bar the earliest
  rate is used. Symbols without a conversion series are refused.
- **A-84 Stocks are backtested on split/dividend-adjusted prices** (so splits
  don't create false signals); FX on raw prices.
- **A-85 Holdout and walk-forward.** The last 20% of bars are never used for
  optimisation. Walk-forward runs only inside the in-sample part:
  k = 5 rolling windows, 75% train and 25% test, test windows contiguous.
  Indicators may warm up on earlier bars, but trades only open and close
  inside each window.
- **A-86 Parameter sensitivity** shifts one parameter at a time by ±20%,
  rounding integers and moving them at least one step. Invalid combinations
  (for example fast ≥ slow) are skipped. A failure is recorded as the
  `parameter_stability` check. The heatmap uses the first two multi-valued
  grid parameters.
- **A-87 Monte Carlo** works on per-trade returns (net P&L / equity at entry)
  of the full-period run with the selected parameters, with a fixed seed. The
  drawdown limit uses the reshuffle distribution; bootstrap results are
  reported alongside.
- **A-88 Trial count for the DSR** is the number of valid grid combinations in
  the final in-sample optimisation. Walk-forward re-optimisations are not
  counted again, because they search the same grid.
- **A-89 Strategy versions.** Each strategy class has a semantic `version` and a
  hash of its source code. A `strategy_versions` row is created whenever either
  changes. Backtests store that row, the parameters, grid, configuration, data
  range and `GIT_COMMIT` (`make` passes `git rev-parse --short HEAD`).
- **A-90 Portfolios and positions are paper records** used for risk limits. The
  platform has no order or broker code. Closing a position books realised P&L
  at the latest FX rate and updates equity and peak equity.
- **A-91 Open-position risk** is the distance from the current price to the stop
  on the loss side (0 once the stop is in profit). Currency exposure excludes
  the account currency. Correlations use daily close-to-close returns over the
  last 60 common days and need at least 40.

## Phase 5 — Forecasting, master decision, pipeline

- **A-100 Neutral band.** "Neutral = move within ±k × ATR" uses ATR(14) at the
  origin as a fraction of price, over the whole horizon (k = 1.0 by default),
  not scaled by √horizon.
- **A-101 Calibration definition.** `calibrated` means at least 30
  out-of-sample origins and an expected calibration error ≤ 0.10 on the pooled
  bullish and bearish one-vs-rest predictions. Forecast confidence is Brier
  skill against climatology, halved when not calibrated.
- **A-102 Model selection** follows the spec literally: a model whose OOS
  Brier is worse than the baseline's is dropped. With fewer evaluation origins
  than the calibration minimum, only the baseline is used.
- **A-103 Strategy signal state.** The validated parameters run through the
  backtest engine, with stops active, up to `as_of`. FRESH = entry signalled on
  the last close; ACTIVE = an open position (age in bars since its signal);
  NONE = flat. Only signals up to `max_signal_age_bars` (3) are actionable. A
  FRESH signal recommends a MARKET entry; an ACTIVE one a LIMIT at the
  reference price, to avoid chasing.
- **A-104 Validated backtests are used point-in-time:** only backtests whose
  data ended by `as_of` (`data_end <= as_of`) count, so a historical decision
  never uses research that saw later data.
- **A-105 Component values** use each agent's documented bias and confidence
  (sign × confidence) rather than raw scores, so every agent contributes on the
  same [−1, 1] scale. A missing output contributes 0 (weights are not
  renormalised, which is conservative) and is listed in warnings.
- **A-106 Event gate.** HIGH-impact economic events for the pair's currencies
  (stocks: USD) and the stock's earnings in [as_of − 2h, as_of + 24h], counting
  only calendar rows retrieved by `as_of`. Blocking by an event alone gives
  WATCHLIST.
- **A-107 Freshness gate.** The last completed bar must have closed within
  `stale_data_hours` (1d: 96h, to cover weekends), and each agent output must be
  younger than its `max_output_age_hours`; a 90-day limit for fundamentals
  reflects quarterly filings.
- **A-108 Pipeline risk sizing.** The risk step sizes the strategy signal's
  direction, using the signal's stop distance and the nearest technical
  resistance (long) or support (short) as the structure target. Without a
  portfolio it uses `default_equity` in USD. With no actionable signal, risk is
  skipped and the risk gate fails (HOLD).
- **A-109 Pipeline failure handling.** Every step except the decision records
  its error and lets the pipeline continue, so the decision can explain a HOLD
  (stale data, missing outputs). A failure in the decision step fails the job.
  The Celery canvas is chain(start, market data, chord(technical | fundamental
  | news, merge), signal, forecast, risk, decision, finish) with an error
  callback. The same steps run inline for the CLI and tests.
- **A-110 Replay.** `GET /recommendations/{id}/replay` re-runs Agent 8 on the
  stored decision input and checks that the stored agent outputs (re-read by
  id) are unchanged. `reproducible` is true only if both match.

## Phase 6: frontend and end-to-end tests

- **A-111 React 18.3.1**, as specified, with TanStack Query 5, React Router 7 and
  Vite 8; every dependency is pinned exactly in `package.json` and `package-lock.json`.
- **A-112 Plotly is lazy-loaded.** `plotly.js-dist-min` (~4.6 MB) loads in its own
  chunk the first time a chart is shown, so the login page and tables load fast.
  Unit tests replace the chart with a stub that records trace types; Playwright
  checks the real SVG.
- **A-113 JWT in `sessionStorage`.** The token lives for the browser tab only and
  is dropped on any 401. No refresh tokens; log in again after `JWT_EXPIRE_MINUTES`.
- **A-114 Same-origin API.** nginx serves the SPA and proxies `/api` and `/health`
  to the API (`API_UPSTREAM`), so no CORS configuration is needed. The Vite dev
  server proxies the same paths to `VITE_API_PROXY` (default `http://localhost:8000`).
- **A-115 Decimals stay strings** in the client and are converted to numbers only
  for drawing charts and formatting; trailing zeros are trimmed for display.
- **A-116 Candlestick chart contents.** Last 300 bars (adjusted for stocks), SMA
  20/50/200 and Bollinger bands from the stored indicator series, and the latest
  Agent 2 support (green) and resistance (red) levels as dashed horizontal lines,
  wider for stronger levels.
- **A-117 Forecasts are run on demand** from the analysis page (the API stores
  every run); there is no "latest forecast" view.
- **A-118 Jobs are polled** once a second until they succeed or fail (backtests
  and pipeline runs). No websockets.
- **A-119 E2E data is synthetic and isolated.** Live providers are not reachable
  from CI-like environments and real data would make tests non-deterministic, so
  `make e2e` seeds a separate `quantlab_e2e` database (the seed refuses any name
  not ending in `_e2e`) with seeded random-walk bars, example.com news and one
  test event, all with source `synthetic-e2e`. Every agent output the tests check
  is produced by the real agents via the API and worker. News is not scored in
  E2E because the FinBERT model is not shipped in the repository.
- **A-120 `make test` runs all three suites**: backend (lint, types, pytest),
  frontend (tsc, Vitest with thresholds of 80% lines / 75% functions / 70%
  branches) and Playwright E2E.
- **A-121 Frontend image Node version** is 22.23.5: jsdom 31 requires Node
  >= 22.22, and npm in the 22.12 image crashed during `npm ci`.

## After Phase 6

- **A-122 Larger default universe.** 51 large-cap US stocks covering all 11 GICS
  sectors plus 17 FX pairs (7 majors, 10 crosses). ETFs and indices are left out
  because the fundamental agent reads company filings.
- **A-123 `ingest-all`** syncs the universe, then ingests each symbol in turn
  (sequentially, to stay inside free-tier rate limits). A failing symbol is
  reported and skipped; the exit code is 1 if any failed.
- **A-124 Yahoo Finance as the keyless FX source.** OANDA's REST API is only
  available on some account types and regions (not on MetaTrader-only accounts),
  so `yfinance_fx` sits between OANDA and Alpha Vantage in the FX provider order.
  It serves daily bars only (`EUR_USD` -> `EURUSD=X`), stamped 00:00 UTC of the
  London date (UTC00 alignment), without volume. Existing series keep their source.
- **A-125 Gold and silver** are listed as FX-style pairs (`XAU_USD`, `XAG_USD`),
  as OANDA names them; one unit is one troy ounce. `config/risk.yaml` `metals`
  overrides pip size (0.01 / 0.001), lot size (100 / 5,000 oz), sizing step (1 oz)
  and backtest spread/slippage (30 + 10 pips, i.e. about $0.40 per ounce round trip
  for gold), because FX defaults (micro lots, 0.0001 pips) would round positions to
  zero and understate costs. Without OANDA, Yahoo's front-month COMEX futures
  (`GC=F`, `SI=F`) stand in for spot; levels sit slightly above spot. The
  fundamental agent has no macro series for XAU/XAG, so it reports a warning and
  scores only the USD side.
- **A-126 Setups on every recommendation.** Without an actionable validated signal,
  the pipeline sizes a setup in the direction of the technical bias (entry at the last
  close, ATR stop, strongest structure level beyond entry as target) and Agent 8
  attaches it as `setup` with `validated: false`. It is shown for study; the gates
  still decide the action, so it never turns into LONG/SHORT by itself. A neutral
  technical bias gives no setup. Replay compares only fields a stored recommendation
  has, so older recommendations (without `setup`) still replay as reproducible.
- **A-127 Three more strategies** (trend pullback, MACD trend, Bollinger reversion)
  with small grids (8 to 16 combinations): a bigger grid would make the deflated
  Sharpe check harsher, not easier. The validation thresholds are unchanged.
- **A-128 Market scan** is one job that runs the backtests one after another (about
  a second each), writing progress to the job. The leaderboard ranks the latest
  backtest per symbol and strategy (scan or manual): validated first, then checks
  passed, then holdout Sharpe. A symbol without usable data is reported once and
  skipped. Celery's Redis visibility timeout is 12 h so a long scan is not delivered
  twice.
- **A-129 Take-profit targets in the backtest engine.** Strategies may set a target
  distance per entry. Targets are checked intrabar after the stop; if one bar
  touches both, the stop is assumed (OHLC bars do not say which came first). Like
  stops, the distance is applied from the actual fill (next open).
- **A-130 Liquidity sweeps, translated from a discretionary video into rules.**
  `liquidity_sweep`: the trading range is the highest confirmed swing high and the
  lowest confirmed swing low (pivots confirmed `swing` bars later, so no look-ahead)
  of the last `range_period` bars; those are the external buyside/sellside
  liquidity. A sweep is a bar whose wick goes beyond an *intact* boundary (no close
  beyond it inside the window) and closes back inside, in a range at least
  `min_range_atr` ATRs tall. Trade the reversal at the next open; stop beyond the
  wick plus `atr_buffer` ATRs; target the opposite boundary (`target_frac` 1) or the
  midpoint/equilibrium (0.5); skip it if target < `min_rr` (1.5) x stop.
  `session_sweep`: the same with the previous New York trading day's high/low as
  the external liquidity (the video's session highs/lows).
  Approximations: the "higher-timeframe range" is a longer lookback on the same
  bars; Asia/London session levels are replaced by the previous New York day
  (stocks have no Asia session, and intraday FX needs OANDA).
  Not modelled: the 50% Fibonacci / break-of-structure validity test, internal
  liquidity, fair value gaps and inverse FVGs, inducement and "shift in delivery".
- **A-131 Live sweep setups** (`GET /setups/sweeps`, Liquidity Setups page) run a
  sweep strategy on the latest 400 raw (unadjusted, broker-comparable) bars per
  symbol, using the parameters of that symbol's latest backtest of the strategy
  (defaults if never tested), and report the most recent sweep in the last N bars
  with absolute entry (next open), stop, target, R:R, status (pending, active,
  target hit, stopped) and the backtest status, so an untested or rejected setup
  is labelled as such.

## Forex focus

- **A-132 Forex and metals only.** The universe is 17 FX pairs plus XAU_USD and
  XAG_USD. Stock support stays in the code (and its tests) but no stock is in the
  universe; `bootstrap` and the universe sync mark symbols missing from the list
  inactive instead of deleting their data. The Stock Analysis page and the
  stocks/FX selectors were removed from the UI.
- **A-133 Session sweeps.** `asia_sweep`: the Asia range is the high/low of 1h bars
  opening 19:00-02:00 New York time; sweeps are traded 02:00-11:00 (London and the
  New York morning). `london_sweep`: range 02:00-07:00, traded 07:00-11:00. Hours are
  New York wall-clock, so daylight saving is handled, and they are parameters (the
  Strategy Lab grid can change them). A range is used only within 20 hours of
  completing. Everything else (intact levels, stop, target, minimum R:R) is as in
  A-130. These need 1h bars, i.e. imported history or OANDA.
- **A-134 CSV import (HistData).** 1-minute files (HistData Generic ASCII or
  MetaTrader format, detected per file) are converted to UTC (HistData's clock: see
  A-145; `--utc-offset` sets a fixed one for other sources) and aggregated onto the FX calendar
  (`expected_bar_starts`, New York 17:00 alignment). Bars the data does not cover
  from start to end are dropped (the first bar joined midway, the last unfinished
  bar); weekend minutes are ignored and counted; bars whose high/low contradict
  their open/close are dropped. Prices are bid prices; volume is stored as NULL.
  Imported bars have source `histdata` and are never mixed with another source
  (`--replace` deletes the other source's bars first). The symbol comes from the
  file name (`DAT_ASCII_XAUUSD_M1_2023.csv` -> XAU_USD) unless `--symbol` is given.
- **A-135 Setups flag a shrunken R:R.** The minimum R:R is checked at the sweep
  close; when the next open gaps toward the target, the setup reports
  `rr_below_min` and the page marks it.
- **A-136 Trend-aligned sweeps.** The video's higher-timeframe alignment, made
  testable: the trend is the sign of (daily close - EMA(50) of daily closes) on the
  last FX trading day completed before the bar (days end 17:00 New York), so no
  bar sees its own day. With the filter on, only sellside sweeps (longs) are
  taken in an uptrend and buyside sweeps (shorts) in a downtrend; exits are
  unchanged. It ships as separate `*_trend` strategies with the same grid as the
  plain ones and a fixed 50-day period chosen before looking at results, so the
  comparison does not add optimisation trials. Without 50 days of history there
  is no trend and no trade.
- **A-137 One Candle model (`one_candle_4h`).** From a video on trading one
  predictable 4h candle (forex: the 9:00 New York candle). Rules fixed before any
  result: bias = the 05:00 4h candle's close versus the body of the 01:00 candle
  (above = bullish, below = bearish, inside = no trade); manipulation = the 9:00
  candle first trades against the bias beyond its open by >= `min_manip_atr` 1h
  ATRs; entry = the first 1h close back across the open, while an hour of the
  candle remains; stop beyond the manipulation extreme (+0.1 ATR); target = open
  +/- `target_mult` x the manipulation leg; positions still open are closed at
  the candle's close. Runs on 1h bars only (QuantLab has no 15m/5m/1m bars).
  Not modelled: higher-timeframe key levels (FVG, order and breaker blocks), the
  "Type 2" swing setups, and lower-timeframe confirmations (CISD, SMT, IFVG).

## Lower timeframes and the ICT toolkit

- **A-138 ICT definitions** (`app/agents/strategy/ict.py`), all causal: each
  structure records the bar at which it becomes known and, where relevant, the bar
  at which it is broken.
  * FVG: candles k-2..k; bullish if high[k-2] < low[k] (gap high[k-2]..low[k]),
    bearish if low[k-2] > high[k]; known at the close of k; gaps smaller than a
    minimum size in ATRs are ignored. Inverse FVG: an FVG that a candle body
    closes through flips polarity at that bar.
  * Swing high/low: highest high (lowest low) of j-n..j+n, known at j+n.
  * Break of structure: a close beyond the latest unbroken confirmed swing.
  * Order block: at a bullish BOS, the last down-close candle since the latest
    confirmed swing low (its high-low range); bearish mirrors it. Breaker: an
    order block that a body closes through flips polarity.
  * Equal highs/lows: two confirmed swings within a tolerance (ATRs) and at most
    120 bars apart; a liquidity pool at their extreme.
  * CISD: a close above the open of the first candle of the latest run of
    down-close candles (bullish), or below the open of the first up-close candle
    of the latest up run (bearish).
  * SMT divergence: the primary market takes out its lowest low (highest high) of
    the previous N bars while the companion market does not.
  * Higher-timeframe candles are built from the LTF bars on the FX calendar and a
    bar may only see HTF candles that have closed.
- **A-139 Full one-candle model** (`one_candle_ict`, `one_candle_ict_smt`) on 5m or
  15m bars: key levels are FVGs, inverse FVGs, order blocks and breakers on 4h and
  daily candles. Type 1 bias: the 01:00 or 05:00 4h candle traded into a key level
  of the bias's polarity known before 01:00 and still unbroken, and the 05:00
  candle closed beyond the 01:00 body. Type 2: between 01:00 and 09:00 a confirmed
  1h swing low (high) inside a bullish (bearish) key level, or a 1h candle swept
  equal lows (highs) formed in the previous 120 hours and not swept since, closing
  back inside. "either": Type 1 and Type 2 must not disagree. In the 09:00 candle,
  after a manipulation leg of >= 0.25 1h ATR against the bias, the first trigger
  (CISD after the extreme, or an inverse FVG of an LTF gap formed in the candle)
  enters at the next open while an hour remains; the SMT variant also needs SMT
  divergence against the companion (`smt_companions` in backtest.yaml: gold with
  silver, EUR/USD with GBP/USD) on some bar since the candle opened. Stop beyond
  the manipulation extreme + 0.1 1h ATR; target the open +/- 1x or 2x the leg; time
  exit at the candle close. All rules were fixed before testing on gold.
- **A-140 5m and 15m bars** exist only for imported history (no live provider).
  Long equity curves are stored thinned to about 20,000 points (metrics use the
  full curve). The live signal of a validated strategy on minute bars uses the
  last ~120 days of bars.
- **A-141 Structural parameters** (session and candle hours, SMT lookback) are not
  shifted by the +/-20% sensitivity check: shifting 09:00 to 11:00 tests a
  different strategy, not robustness. Earlier asia/london/one-candle results were
  computed before this change; their stability check was stricter than intended
  (the other failed checks and the holdout results are unaffected).
- **A-142 4h candle range sweep (`candle_range_4h`).** Your rule, as specified:
  candle 1 sets the range; candle 2's wick goes beyond candle 1's low (high) and
  candle 2 closes back inside candle 1's range (sweeping both sides: no setup);
  enter at candle 3's open against the sweep; stop 0.1 x 4h ATR beyond candle 2's
  wick; target 2R; only the stop or the target ends a trade (opposite setups
  neither close nor reverse it: `reverse_on_opposite = False` in the engine).
  4h candles use the New York 17:00 alignment and are built from whatever bars
  the strategy runs on, so on 15m or 5m bars the order of stop and target hits
  inside a 4h candle is known instead of assumed (stop first).
- **A-143 Trade journal.** R multiple = (exit - entry) / |entry - stop| for a LONG
  (sign flipped for a SHORT), from prices, never from P/L, so costs are not in R
  (enter `pnl` for money results). The stop recorded is the initial stop. Sessions
  are by New York entry time: Asia 19:00-02:00, London 02:00-07:00, New York
  07:00-12:00, NY afternoon 12:00-17:00, otherwise Rollover. Verdict thresholds:
  fewer than 30 closed trades is too few to judge; a positive average R with a
  t-statistic below 2 is not yet distinguishable from luck; t >= 2 with fewer than
  100 trades is "promising"; t >= 2 with 100+ trades is evidence of an edge (it
  still says nothing about the future). Risk rules: more than 1% of the stated
  balance at risk, and any trade entered after two losing trades closed earlier the
  same New York day. Journal trades are shared by all users of one QuantLab install.
- **A-144 News filter.** `config/news_calendar.yaml` lists the scheduled US jobs report
  and CPI (dates: ALFRED releases 50 and 10; 08:30 New York) and Fed rate decisions
  (federalreserve.gov; times before 2016 read from each meeting's minutes), 2009-2026.
  Revision-only dates and unscheduled Fed moves are left out. They count for every FX
  pair, also crosses without the dollar (GBP_JPY moves on US CPI too). A trade is "near news" when
  a release falls within 60 minutes, or one bar if longer, before or after its entry (so
  the signal bar and the entry bar both count). Every backtest reports results near and
  away from news; "avoid news" skips those *entries*. A trade already open is held
  through a release, and a skipped opposite signal does not close it. Only scheduled times
  are used, so nothing is known early. Other releases (PPI, GDP, retail sales, ECB, BoE)
  are not included, and spreads are not widened around releases, so real near-news
  results are likely worse than shown.
- **A-145 HistData's clock.** HistData documents its files as EST without daylight
  saving. They are not: measured on EURUSD, GBPJPY, USDCHF and XAUUSD (2009 to March
  2025), the 08:30 New York jobs-report and CPI spikes and the weekly open and close
  sit an hour late all summer under that reading. The files move one hour with US
  daylight saving until 2018 and with European daylight saving from 2019. With that
  rule the week runs Sunday 17:00 to Friday 17:00 New York in every season (gold
  opens at 18:00). Bars imported before this fix are an hour late in summer, which
  shifts sessions, 4h/daily candles and news windows: import the files again (the
  import clears the stretches it covers first). Intraday results from before are void.
- **A-146 Previous-day break and retest (`prev_day_break_retest`).** Your rule: two
  30m candles in a row close beyond yesterday's high (low); enter when price returns
  to that level. Yesterday is 17:00 to 17:00 New York; both closes and the retest must
  fall in the same day; only the first break and first retest per side and day count.
  Entry on the touch or after the retest candle closes beyond the level again; stop
  at the middle of yesterday's range, 2 ATRs, a quarter of the range or beyond the
  breakout candles. The target is fixed at 1:2, both distances measured from the
  actual entry price (version 1.1.0). No time exit. Use "Avoid news" with it for the CPI/FOMC/NFP rule.
  Tested minute by minute on EURUSD, GBPJPY and USDCHF, January 2009 to March 2025,
  entries within 60 minutes of CPI/FOMC/NFP skipped, spreads 0.8/2.2/1.3 pips plus 0.2
  slippage on market exits, 480 entry/window/stop/target/holding combinations: pooled, none was
  profitable in 2009-2018. Without costs the average is about zero. Highest win rate:
  64% (stop mid-range, target 0.5R), where 67% is needed to break even. GBPJPY, retest
  candle close, stop mid-range, target 2R: -0.08R in 2009-2018 but +0.19R in 2019-2025
  (404 trades, 41% wins, 34.5% needed). That was picked with hindsight, so it was a
  candidate for a demo test, not evidence of an edge. It failed on later data (A-147).
  With the 1:2 target alone (version 1.1.0), QuantLab on 15m bars rejects all three
  pairs; win rate on the final 20% of the data: EURUSD 28.8%, USDCHF 32.1%, GBPJPY
  42.4%. The setting that did best before that period was used for each.
- **A-147 Red-folder news (`config/red_news.csv`).** On 5m, 15m and 1h FX bars the news
  filter uses every event Forex Factory marks high impact, for every currency; on 4h and
  1d bars only the main US releases (A-144), because with about three red events a day a
  window of a whole bar around each would remove nearly every entry. Source to 7 April
  2025: the Forex Factory history published at Hugging Face (Ehsanrs2/
  Forex_Factory_Calendar, MIT). Its times needed repair. Events that share a time with
  another event are stamped midnight there (31% of red events): they were matched to the
  times listed that day by the event's usual local release time, central bank decisions
  to their published times. Checked against the official dates: 519 of 519 jobs, CPI and
  Fed releases agree. When known times of scheduled data were hidden, about 95% of those
  matched in the event's own currency came back within 5 minutes. 128 events (mostly speeches) could
  not be placed and are left out. Summer times from 2023 were an hour off and are
  corrected. High impact is Forex Factory's label as stored in 2025. From October 2026:
  high-impact releases from Forexuro (https://forexuro.com, CC BY 4.0) and TradingLookup
  (CC BY 4.0), without lesser red events. April 2025 to October 2026: US releases only;
  the backtest page says so.
  Result for `prev_day_break_retest` (1:2, stop mid-range, minute-by-minute simulation):
  27% of entries were near red news. Near-news entries did not do reliably worse (-0.19R
  against -0.15R, t = -1.2). Excluding them all, EURUSD and USDCHF still lose in both
  2009-2018 and 2019-2025. GBPJPY (retest candle close) stays at +0.17R in 2019 to March
  2025, but on data not used to pick it, April 2025 to August 2026 (GBPUSD x USDJPY,
  which reproduces the earlier result), it lost: 97 trades, 28% wins, -0.20R. It is no
  longer a demo candidate.
- **A-148 Previous-day break, final check on all three pairs.** Two 30m closes beyond
  yesterday's high/low, retest candle closes beyond it again, stop at the middle of
  yesterday's range, target 1:2, all listed red news skipped (60 minutes each side), one
  trade at a time per pair, no time exit. Minute data: HistData to 21 March 2025, then
  OANDA (Hugging Face, bunqi) to 11 December 2026; the two sources agree where they
  overlap. 2,104 trades: 31.8% wins, 33.5% needed, -0.053R +/- 0.06 per trade, -111R.
  EURUSD -0.105R, USDCHF -0.037R, GBPJPY -0.013R. In the newest data (252 trades, news
  list limited to US releases until October 2026) GBPJPY fell to 24.7% wins and USDCHF
  rose to 44.7% (76 trades) after losing in both earlier periods: the pair that looks
  good keeps changing, which is what luck looks like.
  Same rules and data with a 1:1.5 target: 2,271 trades, 37.9% wins, 40.2% needed,
  -0.058R +/- 0.05 per trade, -132R (EURUSD -78R, USDCHF -37R, GBPJPY -18R). The nearer
  target wins more often but not often enough; all three pairs together lose in each of
  the three periods. The strategy in the app keeps its 1:2 target.
- **A-149 Previous-day break, touch entry with a candle-sized stop.** Two 30m closes in a
  row beyond yesterday's high/low, entry the moment price touches the level again, stop
  1.5 x the range (wick to wick) of the first of the two candles, target 1:1.5, all listed
  red news skipped (60 minutes each side). Same data as A-148, one trade at a time per
  pair, first setup per side and day. Retest on the very next candle: 2,222 trades, 37.9%
  wins, 40.4% needed, -0.063R +/- 0.05, -140R (EURUSD -48R, USDCHF -80R, GBPJPY -12R).
  Retest on any later candle that day: 4,940 trades, 37.0% wins, 40.5% needed, -0.087R
  +/- 0.03, -432R; all three pairs lose in all three periods. Sizing the stop from the
  candle body is worse (-0.13R). Without the news filter: -0.061R and -0.088R, no real
  difference. A second, separately written simulation gives the same 2021-March 2025
  trades. Not added to the app.
  Last ten years only (11 December 2016 to 11 December 2026): next candle 1,355 trades,
  38.0% wins, 40.5% needed, -0.063R +/- 0.07, -85R (EURUSD -29R, USDCHF -37R, GBPJPY
  -19R); any later candle 2,997 trades, 37.1% wins, -0.085R +/- 0.04, -256R. The A-148
  rules over the same years: -84R at 1:2 and -79R at 1:1.5.
  Without Monday entries (Sunday 17:00 to Monday 17:00 New York), same ten years: next
  candle 1,073 trades, 39.8% wins, 40.6% needed, -0.020R +/- 0.07, -21R (EURUSD -2R,
  GBPJPY -4R, USDCHF -15R); any later candle 2,423 trades, 38.1% wins, -0.061R +/- 0.05,
  -147R. Mondays were the worst weekday in both versions (-0.21R and -0.15R per trade; in
  2009-2016 about -0.08R and -0.11R). The rest of the week is still not profitable.
  Last five years (11 December 2021 to 11 December 2026), no Mondays: next candle 544
  trades, 39.3% wins, 40.6% needed, -0.032R +/- 0.10, -18R; any later candle 1,233
  trades, 39.3% wins, -0.033R +/- 0.07, -41R. EURUSD with any later candle made +18R (386
  trades, +0.046R +/- 0.13), all of it in 2026, after -40R in the five years before: not
  evidence of an edge.
  Same rules on gold (XAUUSD, OANDA minute data, spread 0.30 dollars, no Mondays, setups
  with a stop under twice the spread left out). Ten years to 11 December 2026: next
  candle 347 trades, 37.5% wins, 40.4% needed, -0.075R +/- 0.13, -26R; any later candle
  762 trades, 36.7% wins, -0.092R +/- 0.09, -70R. Last five years: 184 trades, 40.2%
  wins, -0.3R, and 401 trades, 37.9% wins, -24R. With spreads of 0.15 or 0.50 dollars the
  ten-year totals stay negative (-21R to -36R and -46R to -92R).
- **A-150 Three simple strategies.** Rules fixed before testing, on EURUSD, GBPJPY,
  USDCHF and gold, ten years to 11 December 2026. No entries within an hour of listed red
  news (the daily strategies wait until it has passed); Mondays allowed. Spreads, slippage
  and swaps included (policy rate difference less 1% a year for the broker).
  1. Trend: daily close beyond the 55-day high/low, exit on a close beyond the opposite
     20-day extreme, stop 2 x ATR(20). 168 trades, -2.7R (-0.016R +/- 0.32). Gold +24.7R
     on 37 trades, of which one trade (September 2025 to March 2026) made 17.3R; the three
     pairs lose 27R. 2009-2016: +8.3R, gold +4.9R.
  2. Dip: with the 200-day average, RSI(2) under 10 (over 90 for sells), exit on a close
     across the 5-day average, stop 2 x ATR(20). 471 trades, 61.8% wins, 63.1% needed,
     -6.2R (-0.013R +/- 0.05). 2009-2016: -21.5R.
  3. London breakout: first break before noon of the midnight to 07:00 London range, stop
     on the other side, target 1:1.5, closed by 17:00. 8,236 trades, 42.6% wins, 45.1%
     needed, -385R (-0.047R +/- 0.02). 2009-2016: -206R.
  Nearby settings do not change the picture. A separately written version of the gold trend
  test gives the same 36 closed trades. None has a proven edge; trend following on gold is
  the only one worth a demo test. Not added to the app.
- **A-151 Previous-day break after ONE 30m close, full grid.** One 30m close beyond
  yesterday's high/low, then a retest. 150 combinations: retest on the next candle or any
  later one that day; entry at the touch, 25% of the breakout candle deeper, or after the
  retest candle closes back beyond; stop 1, 1.5 or 2 x the breakout candle, its far side,
  or the middle of yesterday's range; target 1:0.5 to 1:3. All listed red news skipped,
  spread, slippage and swap included, one trade at a time per pair, Mondays allowed. Ten
  years to 11 December 2026, EURUSD, GBPJPY and USDCHF together: 2 of 150 are above zero
  (at most +2.4R over 837 trades), none is positive in both halves. Highest win rate:
  retest close, middle of yesterday, 1:0.5: 65.5% wins, 67.0% needed, -25R. Best choice
  on average: retest close and the widest stop. Gold: 0 of 150 above zero. GBPJPY has 23
  of 150 above zero (best +47.5R at 1:2, 39.1% wins), but the same setting lost in
  2009-2016 (-13.5R) and since April 2025 (-8.8R). Leaving Mondays out helps a little and
  gives no reliable profit. The rebuilt simulation counts a target touched exactly, which
  the A-149 one could miss by rounding (4R in 1,355 trades, including one trade open when
  the price source changes).
- **A-152 Previous-day break with a 4h close.** Two 30m closes in a row beyond yesterday's
  high/low, then the first 4h candle (New York 17:00 grid) that ends no earlier and also
  closes beyond the level; entry at the open of the next 4h candle, no retest. Signals
  from the last 4h candle of the day are left out (the level expires; including them does
  not change the picture). Red news, costs, swaps and one trade per pair as in A-151. Ten
  years to 11 December 2026, EURUSD, GBPJPY and USDCHF together, stop 1.5 x the first 30m
  candle, target 1:1.5: 2,879 trades, 38.9% wins, 40.6% needed, -0.044R +/- 0.04, -126R
  (EURUSD +5R, GBPJPY -60R, USDCHF -71R; gold -23R). Of 20 stop and target pairs one is
  above zero (+0.6R). Gold with the stop at the middle of yesterday's range made +44R at
  1:2, all of it from buys, after -47R in 2009-2016. GBPJPY with that stop at 1:3 made
  +31R (and +64R in 2009-2016) but lost 32R in 2025-2026. No reliable edge.
- **A-153 A-152 with a retest after the 4h close.** After the 4h close beyond the level,
  entry when price touches the level again later that day. 11 December 2021 to 11 December
  2026 only, 49 stop and target pairs, costs and news as in A-151. EURUSD, GBPJPY and
  USDCHF together, stop 1.5 x the first 30m candle, target 1:1.5: 1,049 trades, 39.6%
  wins, 40.6% needed, -28.5R. Best pair: stop on the other side of yesterday's range,
  target 1:3: 261 trades, 28.0% wins, 25.3% needed, +27.6R (+0.106R +/- 0.22), of which
  +3R in the last two years; luck alone gives a best of 49 this good 71% of the time (week
  bootstrap). Variations: retest during the next 4h candle only, or entry after the retest
  candle closes back beyond the level. The strongest of the 20 grids tried is gold with
  the retest close, stop at the middle of yesterday's range, target 1:4: 127 trades, 30.7%
  wins, 20.3% needed, +65.5R, positive in each year 2022-2026; 7% by luck within its own
  grid, so one such result among 20 grids is expected. Unproven until checked on data
  before December 2021.
- **A-154 Price action without indicators.** Six setups fixed beforehand (inside day break,
  strong close, failed break of the previous day, trend pullback on daily swings, weekly
  break, 4h engulfing with the daily trend), two stops and targets 1:1, 1:2, 1:3 each,
  EURUSD, GBPJPY, USDCHF and gold, 11 December 2021 to 11 December 2026, costs, swaps and
  red news as before. Chosen on the first three years: strong close, i.e. the day closes
  above the previous day's high in the top quarter of its own range (mirrored for sells),
  entry two hours after the daily close or once red news has passed, stop at the middle of
  that day, target 1:3. First three years +72.5R, last two +7.9R, together 1,101 trades,
  27.2% wins, 25.4% needed, +80.4R (+0.073R +/- 0.11). Gold makes 75R of it, the three
  pairs 6R, and 2026 lost 20R. The runner-up (failed break, 1:1) lost 23R in the last two
  years. Luck alone gives a best of 36 at least this good 83% of the time. A demo
  candidate, not a proven edge. Not added to the app.
  Strong close with a 1:1.5 target, same five years: 1,484 trades, 40.4% wins, 40.3%
  needed, +0.9R. Gold +53.0R (379 trades, 45.9% wins, +0.14R +/- 0.13; first three years
  +36.7R, last two +16.3R), the three pairs -52.1R (EURUSD -55.2R).
