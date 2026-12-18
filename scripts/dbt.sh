#!/bin/sh
# Run dbt with the database settings from .env.  Usage: scripts/dbt.sh build   (or run, test, debug ...)
set -e
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a          # export every variable in .env for dbt's env_var()
cd dbt
exec ../.venv/bin/dbt "$@" --profiles-dir .
