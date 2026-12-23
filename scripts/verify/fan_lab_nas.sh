#!/bin/sh
# Six-company set. Creates bird-next-lab-pg and bird-next-lab-api only.
#   sh fan_lab_nas.sh up | run <step...>
set -eu
SRC=/mnt/cache/netie-apps/build/bird-500-r2
DATA=/mnt/cache/netie-apps/bird-next/lab
GUARD=/mnt/cache/netie-apps/nas-claude-lane/logs
up() {
  docker rm -f bird-next-lab-api bird-next-lab-pg >/dev/null 2>&1 || true
  mkdir -p "$DATA/pg" "$DATA/work" "$DATA/lake"
  cp /mnt/cache/netie-apps/onto-lab/work/vault.py "$DATA/work/vault.py"
  cp "$SRC/scripts/verify/fan_lab_boot.sh" "$DATA/work/boot.sh"
  if [ ! -f "$DATA/secrets.env" ]; then
    pw=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')
    (umask 077; printf '%s\n' "POSTGRES_PASSWORD=$pw" \
      "DATABASE_URL=postgresql://postgres:$pw@127.0.0.1:5573/dms" \
      "LAB_DATABASE_URL=postgresql://postgres:$pw@127.0.0.1:5573/postgres" > "$DATA/secrets.env")
  fi
  docker run -d --name bird-next-lab-pg --network container:netie-core --memory 1g \
    --env-file "$DATA/secrets.env" -e POSTGRES_DB=dms -v "$DATA/pg:/var/lib/postgresql/data" \
    postgres:16 -c port=5573 -c listen_addresses=127.0.0.1 >/dev/null
  i=0
  until docker exec bird-next-lab-pg pg_isready -q -h 127.0.0.1 -p 5573; do
    i=$((i+1)); [ "$i" -lt 90 ] || { echo "pg did not start"; exit 1; }; sleep 2
  done
  docker run -d --name bird-next-lab-api --network container:netie-core --memory 3g --cpus 1.5 \
    --cpuset-cpus 4-11 --user 0:0 --env-file "$DATA/secrets.env" -v "$SRC:/src:ro" \
    -v "$DATA/work:/work" -v "$DATA/lake:/lake" -v "$GUARD:/guard:ro" \
    --entrypoint sh client-sim:rehearsal /work/boot.sh >/dev/null
  i=0
  until docker exec bird-next-lab-api python -c "import urllib.request as u;[u.urlopen('http://127.0.0.1:%d/health'%p,timeout=3) for p in (8340,8343)]" 2>/dev/null; do
    i=$((i+1)); [ "$i" -lt 90 ] || { echo "DMS did not start"; docker logs --tail 30 bird-next-lab-api; exit 1; }
    sleep 2
  done
  echo up
}
run() {
  docker exec -w /src bird-next-lab-api sh -c '. /work/env.sh && exec python scripts/verify/onto_lab_live.py "$@"' lab "$@"
}
cmd=$1; shift
"$cmd" "$@"
