#!/bin/sh
# Client rehearsal (FDE): a mock sale of DMS to the made-up "Teguh Distribution".
# Run on a Docker host that has a checkout of this repo and a CLI shim on a
# loopback port inside the network namespace named by REHEARSAL_NET.
#
#   sh scripts/fde/rehearsal.sh            # everything, then leave it running
#   sh scripts/fde/rehearsal.sh up         # containers only
#   sh scripts/fde/rehearsal.sh step demo  # one step again (see rehearsal.py)
#   sh scripts/fde/rehearsal.sh down       # remove the client-sim containers
#
# It creates client-sim-pg, client-sim-erp and client-sim-api and nothing else.
# Every listener is loopback. Passwords are generated into a mode-600 file.
# Stand-ins (not a customer install): a private Cortex with auth off and a small
# OpenVault stand-in that forwards to the CLI shim. See rehearsal_boot.sh.
set -eu

SRC=$(cd "$(dirname "$0")/../.." && pwd)
DATA=${REHEARSAL_DATA:-/mnt/cache/netie-apps/client-sim}
NET=${REHEARSAL_NET:-container:netie-core}
SHIM=${REHEARSAL_SHIM:-http://127.0.0.1:8094}
CORTEX_IMAGE=${REHEARSAL_CORTEX_IMAGE:-cortex-next:74acc15}
CORTEX_SRC=${REHEARSAL_CORTEX_SRC:-/mnt/cache/netie-apps/build/cortex-next}
GUARD=${REHEARSAL_USAGE_FILE:-/mnt/cache/netie-apps/nas-claude-lane/logs/usage.txt}
IMAGE=client-sim:rehearsal
cmd=${1:-all}
# Where the rig may run on a shared host, e.g. "--cpuset-cpus 4-11 --cpu-shares 256".
LIMITS=${REHEARSAL_LIMITS:-}

now() { date +%s; }
log_time() { echo "$1 $(( $(now) - $2 ))" >> "$DATA/timings.txt"; }

down() { docker rm -f client-sim-api client-sim-pg client-sim-erp >/dev/null 2>&1 || true; }

secrets() {
  mkdir -p "$DATA"
  [ -f "$DATA/secrets.env" ] && return 0
  umask 077
  rnd() { od -An -N18 -tx1 /dev/urandom | tr -d ' \n'; }
  pg=$(rnd); root=$(rnd); ro=$(rnd)
  {
    echo "POSTGRES_USER=dms"
    echo "POSTGRES_DB=dms"
    echo "POSTGRES_PASSWORD=$pg"
    echo "MARIADB_ROOT_PASSWORD=$root"
    echo "MARIADB_DATABASE=teguh_erp"
    echo "FDE_SOURCE_PASSWORD=$ro"
    echo "DATABASE_URL=postgresql://dms:$pg@127.0.0.1:5543/dms"
  } > "$DATA/secrets.env"
}

build() {
  # The API image is the one docs/DEPLOY.md ships, built the way it says: the
  # cortex-contract wheel in deploy/wheelhouse, then apps/api/Dockerfile. The
  # private Cortex is copied on top with its own site-packages, so DMS only ever
  # sees what the shipped Dockerfile installed.
  t=$(now)
  if ! ls "$SRC"/deploy/wheelhouse/cortex_contract-*.whl >/dev/null 2>&1; then
    docker run --rm --name client-sim-studio -v "$SRC/deploy/wheelhouse:/out" \
      -v "$CORTEX_SRC/packages/cortex_contract:/in:ro" python:3.11-slim sh -c \
      'cp -r /in /tmp/c && pip install -q build && python -m build -q --wheel --outdir /out /tmp/c >/dev/null'
  fi
  log_time build_wheel "$t"
  t=$(now)
  docker build -q -t client-sim-dms:rehearsal -f "$SRC/apps/api/Dockerfile" "$SRC" >/dev/null
  log_time build_api_image "$t"
  ctx="$DATA/image"
  mkdir -p "$ctx"
  cat > "$ctx/Dockerfile" <<DOCKER
FROM $CORTEX_IMAGE AS cortex
FROM client-sim-dms:rehearsal
COPY --from=cortex /app /cortex
COPY --from=cortex /usr/local/lib/python3.11/site-packages /cortex-site
DOCKER
  t=$(now)
  docker build -q -t "$IMAGE" "$ctx" >/dev/null
  log_time add_private_cortex "$t"
}

start_erp() {
  mkdir -p "$DATA/erp"
  docker run -d --name client-sim-erp --cpus 1 $LIMITS --network "$NET" --env-file "$DATA/secrets.env" \
    -v "$DATA/erp:/var/lib/mysql" mariadb:11 --port=5544 --bind-address=127.0.0.1 >/dev/null
}

up() {
  down
  secrets
  build
  t=$(now)
  mkdir -p "$DATA/pg" "$DATA/erp" "$DATA/work" "$DATA/lake"
  docker run -d --name client-sim-pg --cpus 1 $LIMITS --network "$NET" --env-file "$DATA/secrets.env" \
    -v "$DATA/pg:/var/lib/postgresql/data" postgres:16 \
    -c port=5543 -c listen_addresses=127.0.0.1 >/dev/null
  start_erp
  i=0
  tries=1
  until docker exec client-sim-pg pg_isready -q -h 127.0.0.1 -p 5543 &&
        docker exec client-sim-erp sh -c 'mariadb -h127.0.0.1 -P5544 -uroot -p"$MARIADB_ROOT_PASSWORD" -e "select 1"' >/dev/null 2>&1; do
    i=$((i+1)); [ "$i" -lt 180 ] || { echo "databases did not start"; exit 1; }
    # The MariaDB image gives its first start 30 seconds, which a busy host misses.
    # A half-made data directory is skipped on the next start, so set it aside.
    if [ "$(docker inspect -f '{{.State.Running}}' client-sim-erp)" = false ]; then
      [ "$tries" -lt 4 ] || { echo "MariaDB did not start"; docker logs --tail 20 client-sim-erp; exit 1; }
      docker rm client-sim-erp >/dev/null
      mkdir -p "$DATA/previous"
      mv "$DATA/erp" "$DATA/previous/erp-failed-$(date +%s)"
      tries=$((tries+1))
      sleep 60
      start_erp
    fi
    sleep 2
  done
  log_time databases_up "$t"
  t=$(now)
  docker run -d --name client-sim-api --cpus 3 $LIMITS --network "$NET" --env-file "$DATA/secrets.env" \
    -e REHEARSAL_SHIM="$SHIM" -e REHEARSAL_FLAGS="${REHEARSAL_FLAGS:-}" -e REHEARSAL_USAGE_STOP="${REHEARSAL_USAGE_STOP:-0.97}" -v "$SRC:/src:ro" --user 0:0 -v "$DATA/work:/work" -v "$DATA/lake:/lake" \
    -v "$(dirname "$GUARD"):/guard:ro" --entrypoint sh "$IMAGE" /src/scripts/fde/rehearsal_boot.sh >/dev/null
  i=0
  until docker exec client-sim-api python -c "import urllib.request as u;u.urlopen('http://127.0.0.1:8190/health',timeout=3)" 2>/dev/null; do
    i=$((i+1)); [ "$i" -lt 60 ] || { echo "DMS did not start"; docker logs --tail 40 client-sim-api; exit 1; }
    sleep 2
  done
  log_time dms_up "$t"
}

step() {
  docker exec -w /src client-sim-api sh -c '. /work/env.sh && exec python scripts/fde/rehearsal.py "$@"' rehearsal "$@"
}

restart_check() {
  step ask_one before_restart
  t=$(now)
  docker restart client-sim-api >/dev/null
  i=0
  until docker exec client-sim-api python -c "import urllib.request as u;u.urlopen('http://127.0.0.1:8190/health',timeout=3)" 2>/dev/null; do
    i=$((i+1)); [ "$i" -lt 60 ] || break; sleep 2
  done
  log_time dms_restart "$t"
  step ask_one after_restart
}

case "$cmd" in
  up) up ;;
  down) down ;;
  step) shift; step "$@" ;;
  restart) restart_check ;;
  all)
    # From zero: an earlier run's databases, lake and results are set aside, not deleted.
    down
    old="$DATA/previous/$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$old"
    for d in pg erp lake work timings.txt; do
      [ ! -e "$DATA/$d" ] || mv "$DATA/$d" "$old/"
    done
    up
    for s in seed provision connect excel ontology steward score; do step "$s"; done
    step demo
    restart_check
    step lane_down
    step erp_change
    step others
    step report
    echo "timings (seconds):"; cat "$DATA/timings.txt"
    ;;
  *) echo "usage: rehearsal.sh [all|up|down|restart|step <name>]"; exit 2 ;;
esac
