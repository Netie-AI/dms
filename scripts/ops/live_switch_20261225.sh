#!/usr/bin/env bash
# Switch the NAS DMS API to a new image: back up, switch, check, roll back by itself.
#   live_switch_20261225.sh NEW_IMAGE           switch
#   live_switch_20261225.sh --rollback DIR      go back using the backup in DIR
# Only the DMS API container changes. Cortex, OpenVault, Studio and Postgres stay.
# Never prints a setting's value. Every name below can be overridden for a rehearsal.
set -euo pipefail

COMPOSE=${COMPOSE:-/mnt/cache/appdata/stacks/netie-dms/docker-compose.yml}
SERVICE=${SERVICE:-dms-api}
CONTAINER=${CONTAINER:-netie-dms-api}
PGC=${PGC:-netie-pg18}
NET=${NET:-container:netie-core}
ENVFILE=${ENVFILE:-/mnt/cache/netie-apps/svc/secrets/dms.env}
SVC=${SVC:-/mnt/cache/netie-apps/svc/dms}
LAKE=${LAKE:-/mnt/user/netie-data/dms-lake}
PORT=${PORT:-8080}
BACKUP_ROOT=${BACKUP_ROOT:-/mnt/cache/netie-apps/backups}
OLD_HEAD=${OLD_HEAD:-0019_onto_things}
FAIL_CHECK=${FAIL_CHECK:-0} # 1 = pretend a check failed, to rehearse the rollback
# FAIL_DOWNGRADE=1 rehearses the other way back: the dms schema from the dump.

say() { printf '%s %s\n' "$(date +%H:%M:%S)" "$*"; }
die() { say "STOP: $*"; exit 1; }
DB=$(sed -n 's#^DATABASE_URL=.*@[^/]*/\([^?"'\'']*\).*#\1#p' "$ENVFILE" | head -1)
[ -n "$DB" ] || die "no database name in DATABASE_URL"
PGSU=$(docker exec "$PGC" printenv POSTGRES_USER 2>/dev/null || echo postgres)
psql_() { docker exec -i "$PGC" psql -U "$PGSU" -d "$DB" -AtX -v ON_ERROR_STOP=1 "$@"; }
dc() { docker compose -f "$COMPOSE" "$@"; }

counts() { # one "table|rows" line for every table in schema dms
  psql_ <<'SQL'
SELECT format('SELECT %L, count(*) FROM %I.%I', tablename, schemaname, tablename)
FROM pg_tables WHERE schemaname = 'dms' AND tablename <> 'alembic_version' ORDER BY tablename
\gexec
SQL
}
version() { psql_ -c "SELECT version_num FROM dms.alembic_version"; }

api() { # api PYTHON : runs inside the API container with get(path) defined
  docker exec -i "$CONTAINER" python -c "
import json, urllib.request
def get(p): return json.load(urllib.request.urlopen('http://127.0.0.1:$PORT' + p, timeout=30))
$1"
}
health() { api "print(get('/health').get('status'))" 2>/dev/null; }
spaces() { api "print('\n'.join(sorted(s['id'] + ' ' + str(s.get('source_count')) for s in get('/v1/spaces')['spaces'])))"; }

wait_up() {
  for _ in $(seq 1 80); do
    [ -n "$(health)" ] && return 0
    [ "$(docker inspect -f '{{.RestartCount}}' "$CONTAINER" 2>/dev/null || echo 0)" -gt 2 ] && return 1
    sleep 3
  done
  return 1
}

same() { # same LABEL FILE COMMAND
  local now
  now=$($3)
  [ "$now" = "$(cat "$2")" ] || { say "CHECK FAILED: $1 differ"; diff <(printf '%s\n' "$now") "$2" | head -10; return 1; }
  say "check ok: $1 equal ($(grep -c . "$2"))"
}

checks() { # checks DIR : compare the running API with what DIR recorded before
  wait_up || { say "CHECK FAILED: the API did not come up"; return 1; }
  [ "$(health)" = "$(cat "$1/health")" ] || { say "CHECK FAILED: health is $(health), was $(cat "$1/health")"; return 1; }
  say "check ok: health $(health)"
  same "table row counts" "$1/counts" counts_known || return 1
  same "Spaces and their source counts" "$1/spaces" spaces || return 1
}
counts_known() { counts | awk -F'|' 'NR==FNR{k[$1];next} $1 in k' "$B/counts" -; }

rollback() { # rollback DIR
  B=$1
  local new
  new=$(cat "$B/new_image")
  say "ROLLBACK: stopping the new API"
  dc stop "$SERVICE" >/dev/null 2>&1 || true
  if [ "$(version)" != "$OLD_HEAD" ]; then
    say "ROLLBACK: database back to $OLD_HEAD (drops only what the new release added)"
    if [ "${FAIL_DOWNGRADE:-0}" = 1 ] || ! docker run --rm --network "$NET" --env-file "$ENVFILE" -w /app --entrypoint python "$new" -c \
      "from alembic import command; from alembic.config import Config; command.downgrade(Config('alembic.ini'), '$OLD_HEAD')" \
      >"$B/downgrade.log" 2>&1; then
      say "ROLLBACK: downgrade failed, restoring the dms schema from the dump"
      docker exec -i "$PGC" pg_restore -U "$PGSU" -d "$DB" -n dms --clean --if-exists --single-transaction <"$B/dms.dump"
      psql_ -c "DROP TABLE IF EXISTS dms.sso_sessions" >/dev/null
    fi
  fi
  cp "$B/docker-compose.yml" "$COMPOSE"
  dc up -d --no-deps "$SERVICE" >/dev/null 2>&1
  if checks "$B"; then
    say "ROLLBACK done: the old API is serving. Backup kept in $B"
  else
    say "ROLLBACK NEEDS A PERSON. Backup in $B (dms.dump, svc.tar, lake.tar, docker-compose.yml)"
    return 1
  fi
}

if [ "${1:-}" = "--rollback" ]; then
  rollback "${2:?backup folder}"
  exit
fi

NEW=${1:?usage: live_switch_20261225.sh NEW_IMAGE}
say "preflight"
docker image inspect "$NEW" >/dev/null 2>&1 || die "image $NEW is not on this machine"
OLD=$(docker inspect -f '{{.Config.Image}}' "$CONTAINER")
grep -q "image: $OLD\$" "$COMPOSE" || die "the compose file does not name the running image"
[ "$OLD" != "$NEW" ] || die "already on $NEW"
[ "$(version)" = "$OLD_HEAD" ] || die "database is at $(version), this script starts from $OLD_HEAD"
[ -n "$(health)" ] || die "the API is not answering now; fix that first"

B="$BACKUP_ROOT/live-switch-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$B" && chmod 700 "$B"
echo "$NEW" >"$B/new_image"
cp "$COMPOSE" "$B/docker-compose.yml"
health >"$B/health"
spaces >"$B/spaces"

STOPPED=0
on_exit() {
  local rc=$?
  trap - EXIT
  if [ "$rc" -ne 0 ] && [ "$STOPPED" = 1 ]; then
    say "something failed (exit $rc): rolling back"
    rollback "$B" || true
  fi
  exit "$rc"
}
trap on_exit EXIT
trap 'exit 1' INT TERM HUP

say "stopping the API, then backup (writes stop here)"
STOPPED=1
T0=$(date +%s)
dc stop "$SERVICE" >/dev/null 2>&1
counts >"$B/counts"
docker exec "$PGC" pg_dump -U "$PGSU" -Fc "$DB" >"$B/dms.dump"
docker exec -i "$PGC" pg_restore -l <"$B/dms.dump" >/dev/null || die "the dump does not read back"
tar -C "$SVC" -cf "$B/svc.tar" .
tar -C "$LAKE" -cf "$B/lake.tar" .
chmod 600 "$B"/*
say "backup in $B ($(du -sh --apparent-size "$B" | cut -f1))"

say "switching $OLD -> $NEW"
sed -i "s#image: $OLD\$#image: $NEW#" "$COMPOSE"
dc up -d --no-deps "$SERVICE" >/dev/null 2>&1
checks "$B" || exit 1
say "API was down about $(($(date +%s) - T0)) s"
[ "$(version)" != "$OLD_HEAD" ] || die "migrations did not run"
say "check ok: database at $(version)"
[ "$FAIL_CHECK" = 0 ] || die "rehearsal: a failed check"
STOPPED=0
say "SWITCHED to $NEW. To go back: $0 --rollback $B"
