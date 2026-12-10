#!/bin/sh
# Hot standby: on first start, clone the primary with pg_basebackup (-R writes standby.signal and the
# connection settings), then run PostgreSQL in read-only hot-standby mode, streaming the primary's WAL.
set -e
DATA=/var/lib/postgresql/data
chown -R postgres:postgres "$DATA"
chmod 700 "$DATA"
if [ ! -s "$DATA/PG_VERSION" ]; then
  echo "standby: cloning the primary..."
  until su-exec postgres env PGPASSWORD="${REPLICATION_PASSWORD:-replicator}" \
        pg_basebackup -h postgres -U replicator -D "$DATA" -R -X stream -S hexquest_standby; do
    echo "standby: primary not ready, retrying"; rm -rf "$DATA"/*; sleep 2
  done
fi
exec su-exec postgres postgres -c hot_standby=on -c hot_standby_feedback=on
