#!/bin/sh
# Inside onto-lab-api: a private Cortex, the OpenVault stand-in, and two DMS
# processes that differ only by DMS_ONTO_EVIDENCE (8330 on, 8333 off).
set -eu
DMS=/src/apps/api:/src/packages/core:/src/packages/cortex_client:/src/packages/executor:/src/packages/ledger:/src/packages/ao_vendor:/src/packages/create_docs
TENANT=7e9a0c11-5d1e-4c55-9b1a-7e9a0c115d22
cat > /work/env.sh <<ENV
export PYTHONPATH=$DMS:/src/tests/fde_scenarios:/src/tests/onto_lab
export DMS_TENANT_ID=$TENANT
export OPENVAULT_URL=http://127.0.0.1:8332
export OPENVAULT_API_KEY=ov_lab_standin
export CORTEX_URL=http://127.0.0.1:8331
export CORTEX_API_KEY=ov_lab_standin
export DMS_WAREHOUSE_DB=/lake/on.duckdb
export DMS_DEMO_FALLBACK=0
export DMS_ASK_MODE=live
export DMS_PLAIN_FIRST_CALL_S=120
export DMS_SERVING_DEADLINE_S=120
export DMS_DEADLINE_ADAPTIVE=1
export DMS_ONTO_PROPOSE_AI=1
export DMS_ONTO_PROPOSE_HINTS=1
export LAB_LANE=http://127.0.0.1:8120/v1
export LAB_OUT=/work/out
export LAB_USAGE_FILE=/guard/usage.txt
ENV
( cd /cortex && PACK=dms CORTEX_PROFILE=core CORTEX_DEV_MODE=1 DMS_AUTH_DISABLED=1 \
    PYTHONPATH=/cortex:/cortex/packages/cortex_contract:/cortex-site \
    python -m uvicorn CortexOS.api.main:app --host 127.0.0.1 --port 8331 > /work/cortex.log 2>&1 & )
( python /work/vault.py --port 8332 --upstream http://127.0.0.1:8120 > /work/vault.log 2>&1 & )
. /work/env.sh
cd /src
i=0
until python -c "from dms_api.migrate import run_migrations; import os; run_migrations(os.environ['DATABASE_URL'])" > /work/migrate.log 2>&1; do
  i=$((i+1)); [ "$i" -lt 15 ] || { cat /work/migrate.log; exit 1; }; sleep 2
done
DMS_TENANT_PROVISION=1 python scripts/ops/provision_tenant.py --tenant-id $TENANT --name onto-lab > /work/provision.log 2>&1
( DMS_ONTO_EVIDENCE=0 DMS_WAREHOUSE_DB=/lake/off.duckdb python -m uvicorn dms_api.app:app --host 127.0.0.1 --port 8333 >> /work/dms-off.log 2>&1 & )
DMS_ONTO_EVIDENCE=1 exec python -m uvicorn dms_api.app:app --host 127.0.0.1 --port 8330 >> /work/dms-on.log 2>&1
