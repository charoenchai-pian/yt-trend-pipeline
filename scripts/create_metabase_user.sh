#!/bin/sh
# Create (or update) the read-only Postgres user that Metabase logs in with. Safe to rerun.
set -e
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
docker exec -i yt-postgres psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<SQL
\set user '$METABASE_DB_USER'
\set pw '$METABASE_DB_PASSWORD'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'user', :'pw')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'user') \gexec
SELECT format('ALTER ROLE %I PASSWORD %L', :'user', :'pw') \gexec
GRANT CONNECT ON DATABASE "$POSTGRES_DB" TO "$METABASE_DB_USER";
GRANT USAGE ON SCHEMA staging, marts TO "$METABASE_DB_USER";
GRANT SELECT ON ALL TABLES IN SCHEMA staging, marts TO "$METABASE_DB_USER";
-- dbt recreates tables on every build, so also grant on tables created later by the main user.
ALTER DEFAULT PRIVILEGES FOR ROLE "$POSTGRES_USER" IN SCHEMA staging, marts GRANT SELECT ON TABLES TO "$METABASE_DB_USER";
SQL
echo "Read-only user $METABASE_DB_USER is ready."
