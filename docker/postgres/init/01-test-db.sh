#!/bin/sh
# Creates the test database used by `make test`, with TimescaleDB enabled.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -c "CREATE DATABASE quantlab_test;"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname quantlab_test -c "CREATE EXTENSION IF NOT EXISTS timescaledb;"
