#!/bin/sh
# Appliance boot: migrate then exec the CMD (uvicorn). already-at-head is success.
set -eu
# The appliance never runs open: no sign-in, no start.
if [ "${DMS_REQUIRE_SIGNIN:-0}" = "1" ]; then
  if [ "${DMS_SSO:-0}" != "1" ] || ! grep -q '^user ' "${DMS_SSO_BOOTSTRAP_FILE:-/nonexistent}" 2>/dev/null; then
    echo "entrypoint: refusing to start open. DMS_USERS_FILE must name a file with a 'user' line (docs/DEPLOY.md)." >&2
    exit 1
  fi
fi
if [ -n "${DATABASE_URL:-}" ]; then
  python -c "from dms_api.migrate import run_migrations; import os; run_migrations(os.environ['DATABASE_URL'])"
fi
# dms#904: the file Cortex answers from is named, or the gap is said out loud.
python "$(dirname "$0")/../../scripts/ops/preflight_engine_lake.py" --container
exec "$@"
