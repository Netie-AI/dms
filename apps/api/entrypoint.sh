#!/bin/sh
# Appliance boot: migrate then exec the CMD (uvicorn). already-at-head is success.
set -eu
if [ -n "${DATABASE_URL:-}" ]; then
  python -c "from dms_api.migrate import run_migrations; import os; run_migrations(os.environ['DATABASE_URL'])"
fi
# dms#904: the file Cortex answers from is named, or the gap is said out loud.
python "$(dirname "$0")/../../scripts/ops/preflight_engine_lake.py" --container
exec "$@"
