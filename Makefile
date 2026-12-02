.PHONY: up down build logs test test-backend test-frontend e2e lint fmt migrate bootstrap shell ingest calendars finbert

COMPOSE ?= docker compose
# Stamped on every agent run and backtest (falls back to 'unknown' outside a git checkout).
export GIT_COMMIT ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo unknown)

up:            ## start the full stack (db, redis, migrate, api, worker, beat, frontend on :3000)
	$(COMPOSE) up -d --build
	$(COMPOSE) ps

down:
	$(COMPOSE) down

build:
	$(COMPOSE) build

logs:
	$(COMPOSE) logs -f --tail=100 api worker beat

test: test-backend test-frontend e2e  ## everything: backend + frontend unit tests + browser E2E

test-backend:  ## ruff + mypy + pytest with coverage (needs db + redis; starts them)
	$(COMPOSE) --profile test run --rm test

test-frontend: ## tsc + Vitest with coverage thresholds
	$(COMPOSE) --profile test run --rm --build frontend-test

e2e:           ## Playwright against an isolated stack on the synthetic quantlab_e2e database
	$(COMPOSE) --profile e2e build e2e-seed frontend-e2e e2e
	$(COMPOSE) --profile e2e run --rm e2e; status=$$?; \
	  $(COMPOSE) --profile e2e stop api-e2e worker-e2e frontend-e2e >/dev/null 2>&1; \
	  $(COMPOSE) --profile e2e rm -f e2e-seed api-e2e worker-e2e frontend-e2e >/dev/null 2>&1; \
	  exit $$status

lint:
	$(COMPOSE) --profile test run --rm --no-deps test sh -c "ruff check . && ruff format --check . && mypy"

fmt:
	$(COMPOSE) --profile test run --rm --no-deps test sh -c "ruff check --fix . && ruff format ."

migrate:
	$(COMPOSE) run --rm migrate

shell:
	$(COMPOSE) exec api bash

# make ingest SYMBOL=EUR_USD TF=1h
ingest:
	$(COMPOSE) exec api python -m app.cli ingest $(SYMBOL) $(TF)

calendars:
	$(COMPOSE) exec api python -m app.cli calendars

finbert:       ## export FinBERT (ProsusAI/finbert) to ONNX in ./models/finbert (needs internet)
	$(COMPOSE) --profile models run --rm finbert-export
