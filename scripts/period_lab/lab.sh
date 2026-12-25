#!/bin/sh
# Creates period-lab-pg and period-lab-api only. up | run ARM STEP | down
set -eu
D=/mnt/cache/netie-apps/period-lab
up() {
  docker rm -f period-lab-api period-lab-pg >/dev/null 2>&1 || true
  mkdir -p "$D/pg" "$D/work" "$D/lake" "$D/before" "$D/after"
  cd /mnt/cache/netie-apps/build/dms
  timeout 60 git fetch -q origin main claude/answer-period
  git archive origin/main | tar -x -C "$D/before"
  git archive origin/claude/answer-period | tar -x -C "$D/after"
  cp /mnt/cache/netie-apps/onto-lab/work/vault.py "$D/work/vault.py"
  cp "$D/boot.sh" "$D/run.py" "$D/work/"
  if [ ! -f "$D/secrets.env" ]; then
    pw=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')
    (umask 077; printf '%s\n' "POSTGRES_PASSWORD=$pw" \
      "DATABASE_URL=postgresql://postgres:$pw@127.0.0.1:5573/dms" \
      "LAB_DATABASE_URL=postgresql://postgres:$pw@127.0.0.1:5573/postgres" > "$D/secrets.env")
  fi
  docker run -d --name period-lab-pg --network container:netie-core --memory 768m --cpus 0.5 \
    --env-file "$D/secrets.env" -e POSTGRES_DB=dms -v "$D/pg:/var/lib/postgresql/data" \
    postgres:16 -c port=5573 -c listen_addresses=127.0.0.1 >/dev/null
  i=0
  until docker exec period-lab-pg pg_isready -q -h 127.0.0.1 -p 5573; do
    i=$((i+1)); [ "$i" -lt 90 ] || { echo "pg did not start"; exit 1; }; sleep 2
  done
  docker run -d --name period-lab-api --network container:netie-core --memory 3g --cpus 1.5 \
    --cpuset-cpus 4-11 --user 0:0 --env-file "$D/secrets.env" -v "$D/before:/before:ro" \
    -v "$D/after:/after:ro" -v "$D/work:/work" -v "$D/lake:/lake" \
    --entrypoint sh client-sim:rehearsal /work/boot.sh >/dev/null
  i=0
  until docker exec period-lab-api python -c "import urllib.request as u;[u.urlopen('http://127.0.0.1:%d/health'%p,timeout=3) for p in (8340,8343)]" 2>/dev/null; do
    i=$((i+1)); [ "$i" -lt 120 ] || { echo "DMS did not start"; docker logs --tail 30 period-lab-api; exit 1; }
    sleep 3
  done
  echo up
}
run() { docker exec period-lab-api sh -c '. /work/env.sh; export PYTHONPATH=/after/tests/fde_scenarios:/after/tests/onto_lab; exec python /work/run.py "$@"' r "$@"; }
down() { docker rm -f period-lab-api period-lab-pg >/dev/null 2>&1; rm -rf "$D"; echo removed; }
cmd=$1; shift
"$cmd" "$@"
