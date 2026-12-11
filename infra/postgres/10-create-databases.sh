#!/usr/bin/env bash
# Create the per-service databases and non-superuser owner roles.
set -Eeuo pipefail

: "${LAKEKEEPER_DB_PASSWORD:?LAKEKEEPER_DB_PASSWORD must be set}"
: "${DAGSTER_DB_PASSWORD:?DAGSTER_DB_PASSWORD must be set}"
: "${MARQUEZ_DB_PASSWORD:?MARQUEZ_DB_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname postgres \
  -v lk_pw="$LAKEKEEPER_DB_PASSWORD" \
  -v dg_pw="$DAGSTER_DB_PASSWORD" \
  -v mq_pw="$MARQUEZ_DB_PASSWORD" <<'EOSQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', r.rolname, r.rolpw)
  FROM (VALUES
    ('lakekeeper', :'lk_pw'),
    ('dagster', :'dg_pw'),
    ('marquez', :'mq_pw')
  ) AS r(rolname, rolpw)
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r.rolname)
\gexec

SELECT format('ALTER ROLE %I PASSWORD %L', r.rolname, r.rolpw)
  FROM (VALUES
    ('lakekeeper', :'lk_pw'),
    ('dagster', :'dg_pw'),
    ('marquez', :'mq_pw')
  ) AS r(rolname, rolpw)
\gexec

SELECT format('CREATE DATABASE %I OWNER %I', d.dbname, d.rolname)
  FROM (VALUES
    ('catalog_db', 'lakekeeper'),
    ('dagster_db', 'dagster'),
    ('marquez_db', 'marquez')
  ) AS d(dbname, rolname)
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = d.dbname)
\gexec

REVOKE ALL ON DATABASE catalog_db FROM PUBLIC;
REVOKE ALL ON DATABASE dagster_db FROM PUBLIC;
REVOKE ALL ON DATABASE marquez_db FROM PUBLIC;
EOSQL

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname catalog_db <<'EOSQL'
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS btree_gin;
CREATE EXTENSION IF NOT EXISTS btree_gist;
EOSQL
