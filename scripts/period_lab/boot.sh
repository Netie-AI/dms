#!/bin/sh
# period-lab-api: private Cortex, OpenVault stand-in, DMS before (8343) and after (8340).
set -eu
TENANT=7e9a0c11-5d1e-4c55-9b1a-7e9a0c115d22
paths() { r=$1; echo $r/apps/api:$r/packages/core:$r/packages/cortex_client:$r/packages/executor:$r/packages/ledger:$r/packages/ao_vendor:$r/packages/create_docs; }
cat > /work/env.sh <<ENV
export DMS_TENANT_ID=$TENANT
export OPENVAULT_URL=http://127.0.0.1:8342
export OPENVAULT_API_KEY=ov_lab_standin
export CORTEX_URL=http://127.0.0.1:8341
export CORTEX_API_KEY=ov_lab_standin
export DMS_DEMO_FALLBACK=0
export DMS_ASK_MODE=live
export DMS_PLAIN_FIRST_CALL_S=150
export DMS_SERVING_DEADLINE_S=150
export DMS_DEADLINE_ADAPTIVE=1
export LAB_OUT=/work/out
export LAB_USAGE_FILE=
ENV
( cd /cortex && PACK=dms CORTEX_PROFILE=core CORTEX_DEV_MODE=1 DMS_AUTH_DISABLED=1 \
    PYTHONPATH=/cortex:/cortex/packages/cortex_contract:/cortex-site \
    python -m uvicorn CortexOS.api.main:app --host 127.0.0.1 --port 8341 > /work/cortex.log 2>&1 & )
( python /work/vault.py --port 8342 --upstream http://127.0.0.1:8120 > /work/vault.log 2>&1 & )
. /work/env.sh
cd /after
i=0
until PYTHONPATH=$(paths /after) python -c "from dms_api.migrate import run_migrations; import os; run_migrations(os.environ['DATABASE_URL'])" > /work/migrate.log 2>&1; do
  i=$((i+1)); [ "$i" -lt 20 ] || { cat /work/migrate.log; exit 1; }; sleep 3
done
PYTHONPATH=$(paths /after) DMS_TENANT_PROVISION=1 python scripts/ops/provision_tenant.py --tenant-id $TENANT --name period-lab > /work/provision.log 2>&1
( cd /before && PYTHONPATH=$(paths /before) DMS_WAREHOUSE_DB=/lake/before.duckdb python -m uvicorn dms_api.app:app --host 127.0.0.1 --port 8343 >> /work/dms-before.log 2>&1 & )
PYTHONPATH=$(paths /after) DMS_WAREHOUSE_DB=/lake/after.duckdb exec python -m uvicorn dms_api.app:app --host 127.0.0.1 --port 8340 >> /work/dms-after.log 2>&1
