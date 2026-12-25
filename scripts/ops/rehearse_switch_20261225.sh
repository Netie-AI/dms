#!/usr/bin/env bash
# A copy of the live DMS beside it, as rehearse-dms-*, for live_switch_20261225.sh.
#   rehearse_switch_20261225.sh up | down
# Reads the live database and folders, changes nothing of theirs. The copy joins
# netie-core's network only to reach the model shim and OpenVault on loopback, and
# listens on 127.0.0.1:18080 (DMS), :18010 (Cortex), :15499 (Postgres).
set -euo pipefail
R=${R:-/mnt/cache/netie-apps/rehearse-dms}
LIVE=/mnt/cache/netie-apps/svc
STACKS=/mnt/cache/appdata/stacks
NET=container:netie-core

down() {
  [ -f "$R/compose.yml" ] && docker compose -f "$R/compose.yml" down -t 5 >/dev/null 2>&1 || true
  docker rm -f rehearse-dms-api rehearse-dms-cortex rehearse-dms-pg rehearse-dms-q >/dev/null 2>&1 || true
  rm -rf "$R"/{dms,cortex,lake,pg,secrets,backups,compose.yml,globals.sql}
}
if [ "${1:-}" = down ]; then down; echo "rehearse-dms-* removed"; exit; fi

umask 077
down
mkdir -p "$R"/{cortex,lake,pg,secrets,backups}
cp -a "$LIVE/dms" "$R/dms"
cp -a /mnt/user/netie-data/dms-lake/. "$R/lake/"
for d in data home tokens; do cp -a "$LIVE/cortex/$d" "$R/cortex/$d"; done
chown 1200:1200 "$R/lake" "$R/cortex"

# Same setting names; only where the databases are changes. No cache is shared.
for f in dms cortex; do
  sed -E -e 's#^((NETIE_)?DATABASE_URL=[^@]*@)[^/]*/#\1127.0.0.1:15499/#' \
    -e 's#^VALKEY_URL=.*#VALKEY_URL=#' "$LIVE/secrets/$f.env" >"$R/secrets/$f.env"
done
SU=$(docker exec netie-pg18 printenv POSTGRES_USER)
{
  printf 'POSTGRES_USER=%s\n' "$SU"
  printf 'POSTGRES_PASSWORD=%s\n' "$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  echo 'PGDATA=/var/lib/postgresql/data'
  echo 'PGPORT=15499'
} >"$R/secrets/pg.env"
chown 1200:1200 "$R/pg"

docker run -d --name rehearse-dms-pg --network "$NET" --user 1200:1200 --env-file "$R/secrets/pg.env" \
  -v "$R/pg:/var/lib/postgresql" "$(docker inspect -f '{{.Config.Image}}' netie-pg18)" \
  postgres -c listen_addresses=127.0.0.1 -c port=15499 >/dev/null
for _ in $(seq 1 60); do
  docker exec rehearse-dms-pg pg_isready -q -h 127.0.0.1 -U "$SU" -d postgres && break
  sleep 2
done
name() { sed -n "s#^$2=[^@]*@[^/]*/\([^?\"']*\).*#\1#p" "$1" | head -1; }
user() { sed -n "s#^$2=[^/]*//\([^:@]*\).*#\1#p" "$1" | head -1; }
into() { docker exec -i rehearse-dms-pg psql -U "$SU" -d postgres -q "$@"; }

U=$(user "$LIVE/secrets/dms.env" DATABASE_URL)
CU=$(user "$LIVE/secrets/cortex.env" NETIE_DATABASE_URL)
docker exec netie-pg18 pg_dumpall -U "$SU" --globals-only |
  awk -v a="$U" -v b="${CU:-$U}" '/^(CREATE|ALTER) ROLE|^GRANT/ {
    l = $0; gsub(/"/, "", l); split(l, w, /[ ;]+/); r = (w[1] == "GRANT") ? w[2] : w[3]
    if (r == a || r == b || r ~ /^dms_/) print }' >"$R/globals.sql"
into <"$R/globals.sql" >/dev/null 2>&1 || true
rm -f "$R/globals.sql"

done_=""
for pair in "dms.env DATABASE_URL" "cortex.env NETIE_DATABASE_URL"; do
  set -- $pair
  db=$(name "$LIVE/secrets/$1" "$2")
  [ -n "$db" ] || continue
  case " $done_ " in *" $db "*) continue ;; esac
  done_="$done_ $db"
  owner=$(docker exec netie-pg18 psql -U "$SU" -d postgres -AtXc \
    "select pg_get_userbyid(datdba) from pg_database where datname = '$db'")
  into -c "create role \"$owner\"" >/dev/null 2>&1 || true
  into -c "drop database if exists \"$db\"" >/dev/null 2>&1 || true
  into -c "create database \"$db\" owner \"$owner\"" >/dev/null
  docker exec netie-pg18 pg_dump -U "$SU" -Fc "$db" |
    docker exec -i rehearse-dms-pg pg_restore -U "$SU" -d "$db" --exit-on-error
  echo "database copied: $(docker exec rehearse-dms-pg psql -U "$SU" -d "$db" -AtXc \
    "select count(*) from pg_tables where schemaname not in ('pg_catalog','information_schema')") tables"
done

# The live compose files, renamed and repointed at the copies.
block() { awk -v s="  $2:" '$0 == s {f=1; print; next} f && /^([a-z]|  [a-z])/ {f=0} f' "$1"; }
{
  echo "name: rehearse-dms"
  sed -n '/^x-logging/,/^services:/p' "$STACKS/netie-dms/docker-compose.yml"
  block "$STACKS/netie-dms/docker-compose.yml" dms-api
  block "$STACKS/netie-cortex/docker-compose.yml" cortex |
    awk '/^    depends_on:/ {next} {print}'
} | sed -E \
  -e 's#container_name: netie-#container_name: rehearse-#' \
  -e 's#rehearse-cortex$#rehearse-dms-cortex#' \
  -e 's#network_mode: .*#network_mode: "container:netie-core"#' \
  -e "s#$LIVE/secrets/#$R/secrets/#g" -e "s#$LIVE/dms/#$R/dms/#g" \
  -e "s#$LIVE/cortex/#$R/cortex/#g" -e "s#/mnt/user/netie-data/dms-lake#$R/lake#g" \
  -e 's#8010#18010#g' -e 's#127.0.0.1:8080#127.0.0.1:18080#g' -e 's#^    restart: .*#    restart: "no"#' \
  -e 's#^    labels: .*#    labels: { netie.updater: "off" }#' \
  >"$R/compose.yml"
sed -i '/^  dms-api:/a\    command: ["uvicorn", "dms_api.app:app", "--host", "127.0.0.1", "--port", "18080"]' "$R/compose.yml"
if grep -nE "netie-apps/svc|netie-data|:8010|:8080" "$R/compose.yml"; then
  echo "STOP: the copy still points at the live install"
  exit 1
fi
docker compose -f "$R/compose.yml" up -d >/dev/null 2>&1
echo "rehearse-dms-* started on the live release"
