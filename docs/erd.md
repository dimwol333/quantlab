# Entity-relationship diagram

All tables after Phase 5: every table in the specification, plus `corporate_actions`,
`data_gaps`, `jobs` and `agent_runs`. Each phase added its tables in its own Alembic migration
(`backend/alembic/versions/0001`–`0005`).

```mermaid
erDiagram
    symbols ||--o{ ohlcv : has
    symbols ||--o{ corporate_actions : has
    symbols ||--o{ data_gaps : has
    symbols ||--o{ earnings_events : "reports (nullable link)"
    jobs ||--o{ agent_runs : produced
    symbols ||--o{ indicators : has
    symbols ||--o{ fundamentals : has
    news_articles ||--o{ news_sentiment : scored
    news_articles ||--o| news_articles : "duplicate_of"
    agent_runs ||--o{ news_sentiment : produced
    strategies ||--o{ strategy_versions : has
    strategy_versions ||--o{ backtests : tested
    symbols ||--o{ backtests : on
    backtests ||--o{ backtest_metrics : has
    backtests ||--o{ trade_logs : has
    backtests ||--o{ equity_curves : has
    portfolios ||--o{ positions : holds
    symbols ||--o{ positions : in
    portfolios ||--o{ risk_snapshots : assessed
    symbols ||--o{ forecasts : has
    symbols ||--o{ signals : has
    backtests ||--o{ signals : from
    symbols ||--o{ recommendations : has
    agent_runs ||--o{ recommendations : produced

    forecasts {
        bigint id PK
        int symbol_id FK
        varchar timeframe
        timestamptz as_of
        int horizon
        float bullish_probability
        float bearish_probability
        float neutral_probability
        numeric range_p10
        numeric range_p50
        numeric range_p90
        float confidence
        bool calibrated
        float brier_score
        jsonb output
        uuid agent_run_id FK
    }
    signals {
        bigint id PK
        int symbol_id FK
        varchar timeframe
        uuid backtest_id FK
        timestamptz as_of
        varchar direction "LONG | SHORT | NONE"
        varchar state "FRESH | ACTIVE | NONE"
        int age_bars
        timestamptz signal_bar_ts
        float stop_distance
        uuid agent_run_id FK
    }
    recommendations {
        uuid id PK
        int symbol_id FK
        varchar timeframe
        timestamptz as_of
        varchar action "LONG | SHORT | WATCHLIST | HOLD"
        numeric entry_price
        varchar entry_type
        numeric stop_loss
        jsonb take_profit
        bigint position_size
        float confidence_score
        float score
        jsonb score_breakdown
        jsonb gates
        jsonb reasoning
        jsonb agent_output_ids
        text disclaimer
        jsonb output
        uuid agent_run_id FK
        uuid job_id FK
    }

    strategies {
        int id PK
        varchar name UK
        text description
    }
    strategy_versions {
        int id PK
        int strategy_id FK
        varchar version
        varchar code_hash
        jsonb params_schema
        jsonb default_grid
    }
    backtests {
        uuid id PK
        int strategy_version_id FK
        int symbol_id FK
        varchar timeframe
        varchar status "VALIDATED | REJECTED"
        jsonb params
        jsonb grid
        jsonb config
        timestamptz data_start
        timestamptz data_end
        timestamptz holdout_start
        jsonb reasons
        jsonb summary "full Agent 5 output"
        varchar git_commit
        uuid agent_run_id FK
        uuid job_id FK
    }
    backtest_metrics {
        uuid backtest_id PK,FK
        varchar segment PK "IN_SAMPLE | OUT_OF_SAMPLE | FULL"
        varchar name PK
        float value
    }
    trade_logs {
        uuid backtest_id PK,FK
        int seq PK
        varchar segment
        varchar direction
        timestamptz entry_ts
        timestamptz exit_ts
        bigint units
        numeric entry_price
        numeric exit_price
        numeric stop_price
        numeric gross_pnl
        numeric costs
        numeric net_pnl
        float r_multiple
        varchar exit_reason "SIGNAL | STOP | END"
    }
    equity_curves {
        uuid backtest_id PK,FK
        timestamptz ts PK
        numeric equity
        float drawdown
    }
    portfolios {
        int id PK
        varchar name UK
        varchar account_currency
        numeric initial_equity
        numeric equity
        numeric peak_equity
    }
    positions {
        bigint id PK
        int portfolio_id FK
        int symbol_id FK
        varchar direction
        bigint units
        numeric entry_price
        numeric stop_price
        bool is_open
        numeric exit_price
        numeric realized_pnl
    }
    risk_snapshots {
        bigint id PK
        int portfolio_id FK
        int symbol_id FK
        timestamptz as_of
        varchar direction
        bool approved
        jsonb output
        uuid agent_run_id FK
    }

    news_articles {
        bigint id PK
        varchar source
        varchar external_id
        varchar url UK
        varchar title
        varchar publisher
        varchar category
        timestamptz published_at
        text text "excerpt"
        varchar content_hash
        jsonb related_tickers
        bigint duplicate_of FK
        float duplicate_similarity
        timestamptz retrieved_at
    }
    news_sentiment {
        bigint id PK
        bigint article_id FK
        varchar model_version "finbert-onnx-<hash>"
        float sentiment_score
        varchar label
        float prob_positive
        float prob_negative
        float prob_neutral
        varchar impact_level
        jsonb affected_assets "GIN index"
        jsonb currencies
        float confidence
        text summary
        varchar summary_method
        jsonb summary_source_ids
        uuid agent_run_id FK
        timestamptz computed_at
    }

    indicators {
        int symbol_id PK,FK
        varchar timeframe PK
        timestamptz ts PK "hypertable dimension"
        varchar params_hash PK "hash of indicator parameters"
        bool adjusted
        jsonb values "sma_20, rsi_14, macd, atr_14, adx_14, bb_*, vwap ..."
        timestamptz computed_at
    }
    fundamentals {
        bigint id PK
        int symbol_id FK
        varchar concept "us-gaap:Revenues"
        varchar unit
        date period_start "NULL for instant facts"
        date period_end "period described"
        int fiscal_year
        varchar fiscal_period
        varchar form "10-K, 10-Q, 10-K/A"
        numeric value
        varchar accession
        timestamptz published_at "filing date, end of day NY"
        varchar source
        timestamptz retrieved_at
    }
    macro_series {
        bigint id PK
        varchar source
        varchar series_id "FRED id"
        date observation_date "period described"
        numeric value
        timestamptz published_at "vintage start / date + lag"
        timestamptz vintage_end
        timestamptz retrieved_at
    }

    symbols {
        int id PK
        varchar ticker UK "AAPL | EUR_USD"
        varchar asset_class "STOCK | FX"
        varchar name
        varchar exchange
        varchar currency
        varchar base_currency "FX only"
        varchar quote_currency "FX only"
        varchar sector "stocks"
        varchar cik "SEC CIK, stocks"
        bool is_active
        timestamptz created_at
    }
    ohlcv {
        int symbol_id PK,FK
        varchar timeframe PK "1h | 4h | 1d"
        timestamptz ts PK "bar open, UTC; hypertable dimension"
        numeric open "raw"
        numeric high
        numeric low
        numeric close
        numeric adj_open "split+dividend adjusted; NULL for FX"
        numeric adj_high
        numeric adj_low
        numeric adj_close
        bigint volume
        varchar volume_type "REAL | TICK"
        varchar source
        timestamptz ingested_at
    }
    corporate_actions {
        bigint id PK
        int symbol_id FK
        timestamptz ex_date
        varchar action_type "SPLIT | DIVIDEND"
        numeric value
        varchar source
        timestamptz retrieved_at
    }
    data_gaps {
        bigint id PK
        int symbol_id FK
        varchar timeframe
        timestamptz gap_start "first missing bar"
        timestamptz gap_end "last missing bar"
        int missing_bars
        varchar source
        timestamptz detected_at
        timestamptz resolved_at "NULL = open"
    }
    economic_events {
        bigint id PK
        varchar source
        varchar external_id
        varchar event_name
        varchar country
        varchar currency
        varchar impact "LOW | MEDIUM | HIGH"
        timestamptz scheduled_at
        numeric actual
        numeric forecast
        numeric previous
        varchar unit
        timestamptz published_at "when actual became public"
        timestamptz retrieved_at
    }
    earnings_events {
        bigint id PK
        varchar source
        varchar ticker
        int symbol_id FK
        date report_date
        varchar hour "BMO | AMC | DMH | UNKNOWN"
        timestamptz scheduled_at
        int fiscal_year
        int fiscal_quarter
        numeric eps_estimate
        numeric eps_actual
        numeric revenue_estimate
        numeric revenue_actual
        timestamptz published_at
        timestamptz retrieved_at
    }
    jobs {
        uuid id PK
        varchar job_type
        varchar status "PENDING | RUNNING | SUCCEEDED | FAILED"
        jsonb params
        jsonb result
        text error
        varchar created_by
        varchar celery_task_id
        timestamptz created_at
        timestamptz started_at
        timestamptz finished_at
    }
    agent_runs {
        uuid id PK
        varchar agent_name
        varchar agent_version
        varchar schema_version
        varchar symbol
        varchar timeframe
        timestamptz as_of
        varchar status "SUCCESS | PARTIAL | FAILED"
        jsonb input_payload
        varchar input_hash "sha256"
        jsonb output_payload
        varchar output_hash "sha256"
        jsonb warnings
        text error
        varchar git_commit
        uuid job_id FK
        timestamptz started_at
        timestamptz finished_at
    }
    users {
        int id PK
        varchar username UK
        varchar password_hash "bcrypt"
        bool is_admin
        bool is_active
        timestamptz created_at
    }
```

Unique keys: `ohlcv (symbol_id, timeframe, ts)` (primary key, also the
`(symbol, timeframe, ts)` index), `corporate_actions (symbol_id, ex_date,
action_type)`, `data_gaps (symbol_id, timeframe, gap_start)`, `economic_events
(source, external_id)`, `earnings_events (source, ticker, report_date)`,
`fundamentals (symbol_id, concept, unit, period_start, period_end, accession)`
(NULLS NOT DISTINCT), `macro_series (source, series_id, observation_date,
published_at)`, `indicators (symbol_id, timeframe, ts, params_hash)`.
