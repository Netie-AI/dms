#!/bin/bash
# @NETIE_PREFIX@/bin/start-dms.sh. DMS binds loopback only. The database URL is built
# here from db.env, so the password is on no command line and in no settings file.
set -euo pipefail
cd @NETIE_PREFIX@/dms
set -a; . /etc/netie/db.env; . /etc/netie/dms.env; set +a
export DATABASE_URL="postgresql://dms:${DMS_DB_PASSWORD}@127.0.0.1:5432/dms"
# DMS-MEM-01: learned SQL is durable on the Space warehouse. Product code is
# still the digit 1. Studio start turns both flags on unless the operator set
# them. Cortex must set CORTEX_VERIFIED_QUERY_PATH to a file; an unset path is
# process memory and is lost on restart.
: "${DMS_LEARNED_MEMORY:=1}"
: "${DMS_VQ_RAG:=1}"
export DMS_LEARNED_MEMORY DMS_VQ_RAG
if [ -s /etc/netie/dms_cortex_api_key ]; then
  CORTEX_API_KEY="$(cat /etc/netie/dms_cortex_api_key)"; export CORTEX_API_KEY
fi
export PYTHONPATH=$PWD/apps/api:$PWD/packages/core:$PWD/packages/cortex_client:$PWD/packages/executor:$PWD/packages/ledger
# A real steward, or no start: insight confirm, replay and revoke refuse the shipped default.
.venv/bin/python scripts/ops/preflight_steward.py
# One serving file for both services, named, or no start (F-TBD-123): dms.env's
# CORTEX_WAREHOUSE_DB (absolute) and DMS_ASK_ENGINE_LAKE=1, and the same file as
# cortex.env's DMS_WAREHOUSE_DB as start-cortex.sh sources it: the file Cortex executes on.
.venv/bin/python scripts/ops/preflight_engine_lake.py --cortex-env /etc/netie/cortex.env
.venv/bin/python -c "from dms_api.migrate import run_migrations; import os; run_migrations(os.environ['DATABASE_URL'])"
exec .venv/bin/python -m uvicorn dms_api.app:app --host 127.0.0.1 --port 8090
