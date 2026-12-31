#!/bin/bash
# Start the mock company's databases on a test host, inside the network of an existing
# container, on loopback only: up.sh <network container> <data dir> [cpuset]
# Throwaway: the login is made here, kept in <data dir>/login (mode 600) and dies with it.
set -euo pipefail
NET=$1; DIR=$2; CPUS=${3:-0-3}; HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$DIR"; umask 077; [ -s "$DIR/login" ] || head -c 18 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$DIR/login"
PW=$(cat "$DIR/login")
docker rm -f mock-erp mock-crm >/dev/null 2>&1 || true
docker run -d --name mock-erp --network "container:$NET" --cpuset-cpus "$CPUS" --memory 5g --shm-size 1g --label netie.updater=off \
  -e POSTGRES_PASSWORD="$PW" -v "$HERE:/sql:ro" postgres:16 -c port=15432 -c listen_addresses=127.0.0.1 -c shared_buffers=1GB -c work_mem=64MB -c max_wal_size=8GB -c synchronous_commit=off >/dev/null
docker run -d --name mock-crm --network "container:$NET" --cpuset-cpus "$CPUS" --memory 2g --label netie.updater=off \
  -e MARIADB_ROOT_PASSWORD="$PW" -v "$HERE:/sql:ro" mariadb:11 --port=13306 --bind-address=127.0.0.1 --innodb-buffer-pool-size=1G >/dev/null
for _ in $(seq 90); do docker exec mock-erp pg_isready -q -h 127.0.0.1 -p 15432 && break; sleep 2; done
for _ in $(seq 90); do docker exec mock-crm sh -c 'mariadb -h127.0.0.1 -P13306 -uroot -p"$MARIADB_ROOT_PASSWORD" -e "select 1"' >/dev/null 2>&1 && break; sleep 2; done
psql() { docker exec -i mock-erp psql -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 15432 -U postgres "$@"; }
export PGPASSWORD=$PW
docker exec -e PGPASSWORD="$PW" mock-erp sh -c 'P="psql -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 15432 -U postgres"; $P -c "CREATE DATABASE erp" -c "CREATE DATABASE legacy" && $P -d erp -f /sql/erp_postgres.sql && $P -d legacy -f /sql/legacy_postgres.sql'
docker exec -e PGPASSWORD="$PW" -e PW="$PW" mock-erp sh -c 'P="psql -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 15432 -U postgres"; $P -c "CREATE ROLE reader LOGIN PASSWORD '"'"'$PW'"'"'"; for d in erp legacy; do $P -d $d -c "GRANT pg_read_all_data TO reader"; done; $P -d erp -Atc "select relname||'"' '"'||n_live_tup from pg_stat_user_tables order by n_live_tup desc"'
docker exec mock-crm sh -c 'M="mariadb -h127.0.0.1 -P13306 -uroot -p$MARIADB_ROOT_PASSWORD"; $M < /sql/crm_mariadb.sql && $M -e "CREATE USER reader@'"'%'"' IDENTIFIED BY '"'"'$MARIADB_ROOT_PASSWORD'"'"'; GRANT SELECT ON crm.* TO reader@'"'%'"'" && $M -Ne "select table_name,table_rows from information_schema.tables where table_schema='"'crm'"'"'
echo UP
