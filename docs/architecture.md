# Architecture

QuantLab is a **research and decision-support** platform. It never places orders
and never connects to a broker for execution. OANDA is used for market data only.

## System overview (target, all phases)

```mermaid
flowchart LR
    subgraph Sources["External data (pluggable adapters)"]
        YF[yfinance<br/>stocks OHLCV]
        OA[OANDA v20<br/>FX OHLCV]
        AV[Alpha Vantage<br/>FX daily fallback]
        FH[Finnhub<br/>calendars, news]
        FR[FRED<br/>macro, release dates]
        SEC[SEC EDGAR<br/>XBRL facts]
        RSS[RSS feeds]
    end

    subgraph Backend["Modular monolith (FastAPI + Celery)"]
        REG[Provider registry]
        A1[Agent 1<br/>Market data]
        A2[Agent 2<br/>Technical]
        A3[Agent 3<br/>Fundamental]
        A4[Agent 4<br/>News & sentiment]
        A5[Agent 5<br/>Strategy & backtest]
        A6[Agent 6<br/>Forecast]
        A7[Agent 7<br/>Risk]
        A8[Agent 8<br/>Master decision]
        ORC[Orchestrator<br/>Celery chains]
        API[REST API /api/v1]
    end

    subgraph Storage
        PG[(PostgreSQL 16<br/>+ TimescaleDB)]
        RD[(Redis<br/>broker + cache)]
    end

    UI[React + TS UI<br/>nginx :3000]

    Sources --> REG --> A1
    A1 --> PG
    ORC --> A2 & A3 & A4 --> PG
    ORC --> A5 --> A6 --> A7 --> A8 --> PG
    API --> PG
    API -- enqueue job --> RD --> ORC
    UI --> API
```

Agents never call each other. The orchestrator passes **stored output IDs**
(rows in `agent_runs`) between steps; each agent reads what it needs from the DB.

## What exists after Phase 1

```mermaid
flowchart LR
    Client -->|JWT| API[FastAPI api]
    API -->|create job row| PG[(Postgres + Timescale)]
    API -->|run_job job_id| RD[(Redis)]
    Beat[Celery beat] -->|schedule_job| RD
    RD --> Worker[Celery worker]
    Worker --> Runner[job_runner]
    Runner --> MDS[MarketDataService]
    Runner --> CS[CalendarService]
    MDS --> Reg[ProviderRegistry]
    CS --> Reg
    Reg --> YF[yfinance] & OA[OANDA] & AV[Alpha Vantage] & FH[Finnhub] & FR[FRED]
    MDS --> A1[MarketDataAgent<br/>pure: validate, dedupe,<br/>drop incomplete, find gaps]
    MDS -->|ohlcv, gaps, corporate_actions, agent_runs| PG
    CS -->|economic_events, earnings_events, agent_runs| PG
```

Containers (`docker compose up`): `db`, `redis`, `migrate` (one-shot: Alembic
upgrade + seed admin and universe), `api`, `worker`, `beat`. `test` runs only
under the `test` profile.

## Ingestion sequence (Phase 1)

```mermaid
sequenceDiagram
    participant U as User / Beat
    participant API
    participant DB as Postgres
    participant Q as Redis (Celery)
    participant W as Worker
    participant P as Provider adapter
    participant A as MarketDataAgent

    U->>API: POST /market-data/backfill
    API->>DB: INSERT jobs (PENDING)
    API->>Q: run_job(job_id)
    API-->>U: 202 {job_id}
    Q->>W: run_job
    W->>DB: jobs.status = RUNNING
    W->>DB: series state (first/last ts, source)
    W->>P: fetch_ohlcv(symbol, tf, window)
    P-->>W: raw bars + corporate actions
    W->>DB: stored ts in window
    W->>A: process(input, snapshot)
    A-->>W: accepted bars, rejected, gaps, output
    W->>DB: upsert ohlcv, corporate_actions, data_gaps
    W->>DB: INSERT agent_runs (input/output + hashes)
    W->>DB: jobs.status = SUCCEEDED/FAILED, result
    U->>API: GET /jobs/{job_id}
    API-->>U: status + result
```

## Target pipeline per symbol (Phase 5)

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant A1 as Market data
    participant A2 as Technical
    participant A3 as Fundamental
    participant A4 as News
    participant A5 as Strategy
    participant A6 as Forecast
    participant A7 as Risk
    participant A8 as Master
    O->>A1: ingest
    A1-->>O: run_id
    par
        O->>A2: run(market_run_id)
        O->>A3: run(as_of)
        O->>A4: run(as_of)
    end
    A2-->>O: run_id
    A3-->>O: run_id
    A4-->>O: run_id
    O->>A5: run(technical_run_id)
    A5-->>O: run_id
    O->>A6: run(market_run_id, technical_run_id)
    A6-->>O: run_id
    O->>A7: run(strategy_run_id, technical_run_id)
    A7-->>O: run_id
    O->>A8: run(all run_ids)
    A8-->>O: recommendation_id
```

## Folder structure

```
quantlab/
├── docker-compose.yml        # db, redis, migrate, api, worker, beat, frontend; test + e2e profiles
├── Makefile                  # up / down / test / test-backend / test-frontend / e2e / lint / fmt / ingest
├── .env.example              # every setting; provider keys optional
├── README.md  ASSUMPTIONS.md  DATA_SOURCES.md
├── config/                   # behavioural config (YAML, validated, extra keys rejected)
│   ├── market_data.yaml      # timeframes, lookbacks, beat crons
│   ├── providers.yaml        # provider order per capability, HTTP retry policy
│   ├── symbols.yaml          # research universe
│   └── economic_calendar.yaml# FRED release → impact/time mapping
├── docker/
│   ├── certs/                # optional extra CA certs for corporate proxies (empty)
│   └── postgres/init/        # creates quantlab_test DB
├── docs/                     # architecture, ERD, phases, scoring
├── frontend/                 # React 18 + TS + Vite + TanStack Query + react-plotly.js
│   ├── Dockerfile            # stages: deps, test (Vitest), build, web (nginx), e2e (Playwright)
│   ├── docker/default.conf.template  # nginx: SPA + /api proxy to ${API_UPSTREAM}
│   ├── src/api/              # typed client (JWT), response types, query hooks
│   ├── src/components/       # Layout, lazy Plotly chart, shared UI (gates, limits, scores)
│   ├── src/lib/              # formatting, chart figure builders (candles + indicators + S/R)
│   ├── src/pages/            # the eight pages + login; *.test.tsx (Vitest + Testing Library)
│   └── e2e/                  # Playwright specs
└── backend/
    ├── Dockerfile  pyproject.toml  requirements*.txt  alembic.ini
    ├── alembic/versions/     # 0001 initial schema + ohlcv hypertable
    ├── scripts/test.sh       # ruff + mypy + pytest --cov
    ├── scripts/e2e_seed.py   # synthetic quantlab_e2e database for `make e2e`
    ├── app/
    │   ├── main.py           # FastAPI factory, /health
    │   ├── cli.py            # bootstrap / ingest / calendars / gap-scan
    │   ├── core/             # config, db, security, enums, market calendar (mypy strict)
    │   ├── agents/           # agent base + market_data/ (mypy strict)
    │   ├── providers/        # DataProvider interface, registry, http, adapters/
    │   ├── models/           # SQLAlchemy ORM
    │   ├── services/         # ingestion, calendars, jobs, users, symbols, audit
    │   ├── api/              # deps, schemas, v1 routers
    │   └── workers/          # Celery app, beat schedule, tasks
    └── tests/
        ├── fakes.py          # in-memory providers + bar builders
        ├── unit/             # pure logic, adapters via respx
        └── integration/      # real TimescaleDB, API, jobs, CLI, migrations
```
