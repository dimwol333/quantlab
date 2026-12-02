#!/bin/sh
# Lint, type-check and test. Run inside the `test` compose service (`make test`).
set -e
cd /app
echo "== ruff check"; ruff check .
echo "== ruff format --check"; ruff format --check .
echo "== mypy"; mypy
echo "== pytest"; pytest --cov=app --cov-report=term-missing "$@"
