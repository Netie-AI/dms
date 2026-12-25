#!/usr/bin/env bash
# Ask the rehearsal copy the last three questions that were answered live, and print
# the outcome of each with a fingerprint of its rows. No question or figure is printed.
set -euo pipefail
R=${R:-/mnt/cache/netie-apps/rehearse-dms}
SU=$(docker exec rehearse-dms-pg printenv POSTGRES_USER)
DB=$(sed -n 's#^DATABASE_URL=.*@[^/]*/\([^?"]*\).*#\1#p' "$R/secrets/dms.env")
if [ ! -s "$R/questions.json" ]; then
  umask 077
  docker exec -i rehearse-dms-pg psql -U "$SU" -d "$DB" -AtX >"$R/questions.json" <<'SQL'
select json_agg(q) from (
  select question, space_id from (
    select distinct on (question) question, space_id, asked_at from dms.ask_audit
    where abstain_reason is null and row_count > 0 and space_id is not null
    order by question, asked_at desc
  ) d order by asked_at desc limit 3
) q
SQL
fi
docker exec -i rehearse-dms-api sh -c 'cat >/tmp/q.json' <"$R/questions.json"
docker exec -i rehearse-dms-api python - <<'PY'
import hashlib, json, time, urllib.error, urllib.request
for n, q in enumerate(json.load(open("/tmp/q.json")) or [], 1):
    body = json.dumps({"question": q["question"], "space_id": q["space_id"]}).encode()
    req = urllib.request.Request("http://127.0.0.1:18080/v1/chat/ask", body,
                                 {"Content-Type": "application/json"})
    t = time.time()
    try:
        e = json.load(urllib.request.urlopen(req, timeout=170))
    except urllib.error.HTTPError as err:
        print(f"Q{n}: HTTP {err.code} {err.read()[:120]!r}")
        continue
    rows = e.get("rows") or []
    cells = sorted(json.dumps(sorted(str(v) for v in (r.values() if isinstance(r, dict) else r)))
                   for r in rows)
    mark = hashlib.sha256("".join(cells).encode()).hexdigest()[:10]
    print(f"Q{n}: badge={e.get('badge')} abstained={e.get('abstained')} rows={len(rows)} "
          f"figures={mark} {time.time() - t:.0f}s {str(e.get('abstain_reason') or '')[:60]}")
PY
