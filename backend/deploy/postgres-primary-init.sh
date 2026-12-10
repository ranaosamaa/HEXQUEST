#!/bin/sh
# Runs once, when the primary's data directory is first created (docker-entrypoint-initdb.d).
# Creates the replication role and a physical replication slot for the hot standby, and lets the
# standby connect for streaming replication.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD '${REPLICATION_PASSWORD:-replicator}';
SELECT pg_create_physical_replication_slot('hexquest_standby');
SQL
echo "host replication replicator all scram-sha-256" >> "$PGDATA/pg_hba.conf"
