#!/bin/sh
# The team simulation on one Docker host: team-dms-* containers in a namespace
# with no network at all; only a unix socket reaches the CLI shim on 8094.
#   sh team.sh up | company | run <args> | chaos | monitor | down
set -eu
SRC=$(cd "$(dirname "$0")/../../.." && pwd)
DATA=${TEAM_DATA:-/mnt/cache/netie-apps/team-dms/data}
BASE=${TEAM_BASE_SRC:-/mnt/cache/netie-apps/build/client-sim}
LIMITS="--cpuset-cpus 4-11 --cpu-shares 256"
NET=container:team-dms-net
IMAGE=team-dms:run
ALL="team-dms-api team-dms-runner team-dms-vault team-dms-cortex team-dms-pg team-dms-erp team-dms-bridge team-dms-net"

build() {
  cp -n "$BASE"/deploy/wheelhouse/cortex_contract-*.whl "$SRC/deploy/wheelhouse/"
  docker build -q -t team-dms:api -f "$SRC/apps/api/Dockerfile" "$SRC" >/dev/null
  mkdir -p "$DATA/image"
  printf 'FROM cortex-next:74acc15 AS cortex\nFROM team-dms:api\nCOPY --from=cortex /app /cortex\nCOPY --from=cortex /usr/local/lib/python3.11/site-packages /cortex-site\n' > "$DATA/image/Dockerfile"
  docker build -q -t $IMAGE "$DATA/image" >/dev/null
}

operator_token() {
  # The deployment's service bearer, the same secret DMS sends OpenVault.
  grep -q '^DMS_OV_SERVICE_TOKEN=' "$DATA/secrets.env" ||
    sed -n 's/^OPENVAULT_API_KEY=/DMS_OV_SERVICE_TOKEN=/p' "$DATA/secrets.env" >> "$DATA/secrets.env"
}

secrets() {
  [ -f "$DATA/secrets.env" ] && return 0
  ( umask 077
    rnd() { od -An -N18 -tx1 /dev/urandom | tr -d ' \n'; }
    pg=$(rnd); key=ov_$(rnd)
    printf 'POSTGRES_USER=dms\nPOSTGRES_DB=dms\nPOSTGRES_PASSWORD=%s\nMARIADB_ROOT_PASSWORD=%s\nSOURCE_PASSWORD=%s\n' "$pg" "$(rnd)" "$(rnd)"
    printf 'DATABASE_URL=postgresql://dms:%s@127.0.0.1:5546/dms\nOPENVAULT_API_KEY=%s\nCORTEX_API_KEY=%s\n' "$pg" "$key" "$key"
  ) > "$DATA/secrets.env"
}

envfile() {
  {
    printf 'PYTHONPATH=/src/apps/api:/src/packages/core:/src/packages/cortex_client:/src/packages/executor:/src/packages/ledger:/src/packages/ao_vendor:/src/packages/create_docs:/src/scripts/fde/team\n'
    printf '%s\n' DMS_TENANT_ID=5a1b0c22-7d3e-4c66-8b2a-6f8c1d227e3b DMS_ACTOR_USER_ID=11111111-1111-4111-8111-111111111111 \
      OPENVAULT_URL=http://127.0.0.1:8195 CORTEX_URL=http://127.0.0.1:8191 DMS_WAREHOUSE_DB=/lake/dms.duckdb CORTEX_WAREHOUSE_DB=/lake/dms.duckdb \
      DMS_ASK_MODE=live DMS_DEMO_FALLBACK=0 DMS_SSO=1 DMS_SSO_BOOTSTRAP_FILE=/work/sso_users.txt DMS_HARNESS_SEC=1 DMS_CONNECT_AUTH=1 \
      DMS_BUDGET_CALLS_PER_DAY=100000 DMS_RESULT_STORE=/results DMS_ASK_ENGINE_LAKE=1 DMS_ONTO_PG=1 DMS_CONNECT_API=1 DMS_CONNECT_V2=1 \
      DMS_AO_COMPILE=1 DMS_AO_RESPONSE_FORMAT=1 DMS_AO_COMPILE_RESILIENT=1 DMS_VQ_RAG=1 DMS_SQL_SOURCE_BIND=1 DMS_ONTO_REVIEW_UI=1 \
      DMS_ONTO_LINK_PROPOSE=1 DMS_ONTO_PROPOSE_AI=1 DMS_ONTO_PROPOSE_HINTS=1 DMS_PLAIN_FIRST_CALL_S=90 DMS_SERVING_DEADLINE_S=120
  } > "$DATA/run.env"
}

run_in() { name=$1; shift; docker run -d --name "$name" $LIMITS --network $NET --env-file "$DATA/secrets.env" --env-file "$DATA/run.env" \
  --user 0:0 -v "$SRC:/src:ro" -v "$DATA/work:/work" -v "$DATA/lake:/lake" -v "$DATA/sock:/sock" -v "$DATA/results:/results" \
  -v /mnt/cache/netie-apps/nas-claude-lane/logs:/guard:ro "$@"; }

health() { docker exec team-dms-runner python -c "import urllib.request as u;u.urlopen('http://127.0.0.1:$1/health',timeout=3)" 2>/dev/null; }
wait_for() { i=0; until health "$1"; do i=$((i+1)); [ $i -lt 90 ] || { echo "port $1 did not start"; return 1; }; sleep 2; done; }

start_api() {
  run_in team-dms-api --cpus 4 "$@" --entrypoint sh $IMAGE -c \
    'cd /src && until python -c "import os;from dms_api.migrate import run_migrations as m;m(os.environ[\"DATABASE_URL\"])" >>/work/migrate.log 2>&1; do sleep 2; done; exec python -m uvicorn dms_api.app:app --host 127.0.0.1 --port 8190 >>/work/dms.log 2>&1' >/dev/null
}

down() { docker rm -f $ALL >/dev/null 2>&1 || true; }

start_erp() {
  docker run -d --name team-dms-erp --cpus 3 $LIMITS --network $NET --env-file "$DATA/secrets.env" \
    -v "$DATA/erp:/var/lib/mysql" mariadb:11 --port=5544 --bind-address=127.0.0.1 --character-set-server=utf8mb4 >/dev/null
}

core() {
  docker run -d --name team-dms-net $LIMITS --network none registry.k8s.io/pause:3.10 >/dev/null
  docker run -d --name team-dms-bridge $LIMITS --network container:netie-core -v "$SRC:/src:ro" -v "$DATA/sock:/sock" \
    python:3.12-slim python /src/scripts/fde/team/bridge.py /sock/shim.sock "$(cat "$DATA/shim.port" 2>/dev/null || echo 8094)" >/dev/null
  docker run -d --name team-dms-pg --cpus 2 $LIMITS --network $NET --env-file "$DATA/secrets.env" \
    -v "$DATA/pg:/var/lib/postgresql/data" postgres:16 -c port=5546 -c listen_addresses=127.0.0.1 >/dev/null
  start_erp
  i=0; tries=1
  until docker exec team-dms-pg pg_isready -q -h 127.0.0.1 -p 5546 &&
        docker exec team-dms-erp sh -c 'mariadb -h127.0.0.1 -P5544 -uroot -p"$MARIADB_ROOT_PASSWORD" -e "select 1"' >/dev/null 2>&1; do
    i=$((i+1)); [ $i -lt 180 ] || { echo "databases did not start"; exit 1; }
    # MariaDB gives its first start 30 seconds, which a busy host misses.
    if [ "$(docker inspect -f '{{.State.Running}}' team-dms-erp)" = false ]; then
      [ $tries -lt 4 ] || { echo "MariaDB did not start"; exit 1; }
      docker rm team-dms-erp >/dev/null; mv "$DATA/erp" "$DATA/erp-failed-$(date +%s)"; mkdir -p "$DATA/erp"
      tries=$((tries+1)); sleep 45; start_erp
    fi
    sleep 3
  done
  run_in team-dms-runner --cpus 4 --entrypoint sleep $IMAGE infinity >/dev/null
  run_in team-dms-vault --entrypoint python $IMAGE /src/scripts/fde/team/vault.py >/dev/null
  run_in team-dms-cortex --cpus 3 --entrypoint sh $IMAGE -c \
    'cd /cortex && PACK=dms CORTEX_PROFILE=core CORTEX_DEV_MODE=1 DMS_AUTH_DISABLED=1 PYTHONPATH=/cortex:/cortex/packages/cortex_contract:/cortex-site exec python -m uvicorn CortexOS.api.main:app --host 127.0.0.1 --port 8191 >>/work/cortex.log 2>&1' >/dev/null
  wait_for 8191
}

up() {
  down
  if [ -e "$DATA/pg" ]; then
    old="$DATA/previous-$(date +%H%M%S)"; mkdir -p "$old"
    for d in pg erp lake work results sock; do [ ! -e "$DATA/$d" ] || mv "$DATA/$d" "$old/"; done
  fi
  mkdir -p "$DATA/work" "$DATA/lake" "$DATA/sock" "$DATA/results" "$DATA/pg" "$DATA/erp"
  secrets; operator_token; envfile; build
  core
  finish
}

# The containers again over the data already there: same company, same truth.
again() {
  down
  [ -d "$DATA/pg" ] || { echo "no data to start again on"; exit 1; }
  rm -f "$DATA/work/ctl/lane" "$DATA"/work/inflight/* "$DATA/sock/shim.sock"
  envfile
  # The code is mounted from the tree; the image only carries the libraries.
  docker image inspect $IMAGE >/dev/null 2>&1 || build
  core
  start_api; wait_for 8190
  echo UP
}

finish() {
  docker exec -w /src team-dms-runner python scripts/fde/team/setup.py users
  start_api
  wait_for 8190
  provision
  echo UP
}

provision() {
  docker exec -w /src -e DMS_TENANT_PROVISION=1 team-dms-runner python scripts/ops/provision_tenant.py \
    --tenant-id 5a1b0c22-7d3e-4c66-8b2a-6f8c1d227e3b --name "Rimbun Group"
}

run() { docker exec -e TEAM_INFLIGHT="${TEAM_INFLIGHT:-12}" -w /src team-dms-runner python -u scripts/fde/team/"$1" $(shift; echo "$@"); }

sample() {
  echo "$(date +%s) api $(docker stats --no-stream --format '{{.MemUsage}} cpu {{.CPUPerc}}' team-dms-api 2>/dev/null)" \
    "cortex $(docker stats --no-stream --format '{{.MemUsage}}' team-dms-cortex 2>/dev/null)" \
    "fd $(docker exec team-dms-api sh -c 'ls /proc/1/fd | wc -l' 2>/dev/null)" \
    "pgconn $(docker exec team-dms-pg psql -h 127.0.0.1 -p 5546 -U dms -d dms -Atc 'select count(*) from pg_stat_activity' 2>/dev/null)" \
    "results $(du -sk "$DATA/results" | cut -f1)KB $(find "$DATA/results" -type f | wc -l)files lake $(du -sk "$DATA/lake" | cut -f1)KB" >> "$DATA/work/monitor.log"
}
monitor() { while docker ps -q -f name=team-dms-runner | grep -q .; do sample; sleep 60; done; }

mark() { printf '{"action":"%s","step":"%s","at":%s}\n' "$1" "$2" "$(date +%s)" >> "$DATA/work/actions.jsonl"; echo "$1 $2 $(date +%H:%M:%S)"; }

# step <name> <break command> <outage seconds> <repair command>; the team keeps working.
step() {
  mark break "$1"; sh -c "$2" >/dev/null; sleep "$3"; sh -c "$4" >/dev/null; mark repair "$1"
  sleep 150; mark end "$1"; run run.py check "$1" || echo "check failed for $1"
}

chaos() {
  run run.py hold || true
  step api_restart "docker restart team-dms-api" 0 "true"
  step postgres_down_60s "docker stop team-dms-pg" 60 "docker start team-dms-pg"
  step engine_down_60s "docker stop team-dms-cortex" 60 "docker start team-dms-cortex"
  step shim_down_120s "docker stop netie-dms-shim-bench" 120 "docker start netie-dms-shim-bench"
  step shim_slow_60s "echo slow 60 > $DATA/work/ctl/lane" 90 "rm -f $DATA/work/ctl/lane"
  step queue_full_90s "echo full > $DATA/work/ctl/lane" 90 "rm -f $DATA/work/ctl/lane"
  step api_kill9 "docker kill -s KILL team-dms-api" 10 "docker start team-dms-api"
  run run.py files || true
}

# A result store on an 8 MB tmpfs, filled up. Never a NAS share.
disk() {
  docker rm -f team-dms-api >/dev/null
  start_api --tmpfs /smallresults:size=8m -e DMS_RESULT_STORE=/smallresults
  wait_for 8190
  run run.py big_list volume_free
  docker exec team-dms-api sh -c 'dd if=/dev/zero of=/smallresults/filler bs=1M count=16 2>/dev/null; df -k /smallresults | tail -1' || true
  run run.py big_list volume_full
  docker rm -f team-dms-api >/dev/null; start_api; wait_for 8190
}

case "${1:-}" in
  chaos) chaos ;;
  rest)
    # The steps after a chaos run that was cut off.
    step shim_down_120s "docker stop netie-dms-shim-bench" 120 "docker start netie-dms-shim-bench"
    step shim_slow_60s "echo slow 60 > $DATA/work/ctl/lane" 60 "rm -f $DATA/work/ctl/lane"
    step queue_full_60s "echo full > $DATA/work/ctl/lane" 60 "rm -f $DATA/work/ctl/lane"
    step api_kill9 "docker kill -s KILL team-dms-api" 10 "docker start team-dms-api"
    run run.py files || true ;;
  disk) disk ;;
  finish) finish ;;
  provision) provision ;;
  pace) date +%s > "$DATA/../after.start"; export TEAM_INFLIGHT=4; run run.py steady 1800 5 ;;
  up) up ;;
  again) again ;;
  down) down ;;
  run) shift; run "$@" ;;
  token) operator_token ;;
  api) docker rm -f team-dms-api >/dev/null; start_api; wait_for 8190 ;;
  monitor) monitor ;;
  *) echo "usage: team.sh up|run <script> <args>|api|monitor|down"; exit 2 ;;
esac
