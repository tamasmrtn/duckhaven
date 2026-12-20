#!/bin/bash
# Patroni runs this once on the freshly-bootstrapped primary ($1 is a psql
# connection string to it). It creates the same roles/databases the bundled
# single-node postgres-init creates: the `duckhaven` login role + database, and
# the dedicated `polaris` database. They then replicate to the standbys
# automatically. Idempotent so a re-bootstrap is harmless.
#
# Spilo strips the container environment before it starts Patroni, so
# DUCKHAVEN_DB_PASSWORD is not visible here. Compose mounts it as a file instead.
set -e

password=$(<"${DUCKHAVEN_DB_PASSWORD_FILE:-/run/duckhaven-db-password}")

# psql does not expand :'pw' inside a $$ body, so the DO block reads the value
# from a session setting. A bare CREATE ROLE would reach the server log with the
# password in it under log_statement=ddl; a DO block does not.
psql -v ON_ERROR_STOP=1 -v "pw=$password" "$1" <<-'SQL'
  SELECT set_config('duckhaven.password', :'pw', false) \gset
  DO $$
  BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'duckhaven') THEN
      EXECUTE format('CREATE ROLE duckhaven LOGIN PASSWORD %L',
                     current_setting('duckhaven.password'));
    END IF;
  END
  $$;
  RESET duckhaven.password;
  SELECT 'CREATE DATABASE duckhaven OWNER duckhaven'
   WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'duckhaven')\gexec
  SELECT 'CREATE DATABASE polaris OWNER duckhaven'
   WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'polaris')\gexec
SQL
