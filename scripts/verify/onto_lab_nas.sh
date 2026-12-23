#!/bin/sh
# ONTO-LAB on the NAS. Creates onto-lab-pg and onto-lab-api and nothing else,
# inside the netie-core network namespace (ports 5563, 8330-8333). Made-up data,
# no key: the OpenVault stand-in and auth-off Cortex are loopback only.
#   sh onto_lab_nas.sh up | down | run <step...>
# BOOT=onto_lab_exam_boot.sh boots the two checkouts in _before and _after instead.
set -eu
SRC=$(cd "$(dirname "$0")/../.." && pwd)
DATA=/mnt/cache/netie-apps/onto-lab
GUARD=/mnt/cache/netie-apps/nas-claude-lane/logs

down() { docker rm -f onto-lab-api onto-lab-pg >/dev/null 2>&1 || true; }

up() {
  down
  mkdir -p "$DATA/pg" "$DATA/work" "$DATA/lake"
  if [ ! -f "$DATA/secrets.env" ]; then
    pw=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')
    (umask 077; printf '%s\n' "POSTGRES_PASSWORD=$pw" \
      "DATABASE_URL=postgresql://postgres:$pw@127.0.0.1:5563/dms" \
      "LAB_DATABASE_URL=postgresql://postgres:$pw@127.0.0.1:5563/postgres" > "$DATA/secrets.env")
  fi
  docker run -d --name onto-lab-pg --network container:netie-core --memory 1g --cpuset-cpus 4-11 --cpu-shares 256 \
    --env-file "$DATA/secrets.env" -e POSTGRES_DB=dms -v "$DATA/pg:/var/lib/postgresql/data" \
    postgres:16 -c port=5563 -c listen_addresses=127.0.0.1 >/dev/null
  i=0
  until docker exec onto-lab-pg pg_isready -q -h 127.0.0.1 -p 5563; do
    i=$((i+1)); [ "$i" -lt 90 ] || { echo "pg did not start"; exit 1; }; sleep 2
  done
  docker run -d --name onto-lab-api --network container:netie-core --memory 4g --cpuset-cpus 4-11 --cpu-shares 256 --user 0:0 \
    --env-file "$DATA/secrets.env" -v "$SRC:/src:ro" -v "$DATA/work:/work" -v "$DATA/lake:/lake" \
    -v "$GUARD:/guard:ro" --entrypoint sh client-sim:rehearsal "/src/scripts/verify/${BOOT:-onto_lab_boot.sh}" >/dev/null
  i=0
  until docker exec onto-lab-api python -c "import urllib.request as u;[u.urlopen('http://127.0.0.1:%d/health'%p,timeout=3) for p in (8330,8333)]" 2>/dev/null; do
    i=$((i+1)); [ "$i" -lt 90 ] || { echo "DMS did not start"; docker logs --tail 30 onto-lab-api; exit 1; }
    sleep 2
  done
  echo up
}

run() {
  docker exec -w /src onto-lab-api sh -c '. /work/env.sh && exec python scripts/verify/onto_lab_live.py "$@"' lab "$@"
}

cmd=$1; shift
"$cmd" "$@"
