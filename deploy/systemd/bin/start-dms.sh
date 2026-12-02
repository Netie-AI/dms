#!/bin/bash
# @NETIE_PREFIX@/bin/start-dms.sh. DMS binds loopback only. The database URL is built
# here from db.env, so the password is on no command line and in no settings file.
set -euo pipefail
cd @NETIE_PREFIX@/dms
set -a; . /etc/netie/db.env; . /etc/netie/dms.env; set +a
export DATABASE_URL="postgresql://dms:${DMS_DB_PASSWORD}@127.0.0.1:5432/dms"
if [ -s /etc/netie/dms_cortex_api_key ]; then
  CORTEX_API_KEY="$(cat /etc/netie/dms_cortex_api_key)"; export CORTEX_API_KEY
fi
export PYTHONPATH=$PWD/apps/api:$PWD/packages/core:$PWD/packages/cortex_client:$PWD/packages/executor:$PWD/packages/ledger
# A real steward, or no start: insight confirm, replay and revoke refuse the shipped default.
.venv/bin/python scripts/ops/preflight_steward.py
# The serving file Cortex runs on, named, or no start: every certified door rechecks
# there and abstains (engine_lake_not_named) on a file it cannot name (F-TBD-123).
.venv/bin/python scripts/ops/preflight_engine_lake.py
.venv/bin/python -c "from dms_api.migrate import run_migrations; import os; run_migrations(os.environ['DATABASE_URL'])"
exec .venv/bin/python -m uvicorn dms_api.app:app --host 127.0.0.1 --port 8090
