#!/bin/sh
# Starts, inside client-sim-api: a private Cortex, the OpenVault stand-in, DMS.
# Rehearsal only. A customer runs a sealed OpenVault and a keyed Cortex; the
# auth-off Cortex here is loopback, holds only made-up data and no key.
set -eu
DMS=/src/apps/api:/src/packages/core:/src/packages/cortex_client:/src/packages/executor:/src/packages/ledger:/src/packages/ao_vendor:/src/packages/create_docs
cat > /work/env.sh <<ENV
export PYTHONPATH=$DMS:/src/tests/fde_scenarios:/src/scripts/fde
export DMS_TENANT_ID=7e9a0c11-5d1e-4c55-9b1a-7e9a0c115d1e
export OPENVAULT_URL=http://127.0.0.1:8195
export OPENVAULT_API_KEY=ov_rehearsal_standin
export CORTEX_URL=http://127.0.0.1:8191
export CORTEX_API_KEY=ov_rehearsal_standin
export DMS_WAREHOUSE_DB=/lake/dms.duckdb
export CORTEX_WAREHOUSE_DB=/lake/dms.duckdb
export DMS_CONNECT_API=1
export DMS_CONNECT_V2=1
export DMS_AO_COMPILE=1
export DMS_AO_RESPONSE_FORMAT=1
export DMS_AO_COMPILE_RESILIENT=1
export DMS_VQ_RAG=1
export DMS_SQL_SOURCE_BIND=1
export DMS_ONTO_PG=1
export DMS_ONTO_REVIEW_UI=1
export DMS_ONTO_LINK_PROPOSE=1
export DMS_ONTO_PROPOSE_AI=1
export DMS_ONTO_PROPOSE_HINTS=1
export DMS_DEMO_FALLBACK=0
export DMS_ASK_MODE=live
export DMS_PLAIN_FIRST_CALL_S=90
export DMS_SERVING_DEADLINE_S=120
ENV
# Extra product flags for one engagement, as "NAME=1 NAME2=1".
for flag in ${REHEARSAL_FLAGS:-}; do echo "export $flag" >> /work/env.sh; done
( cd /cortex && PACK=dms CORTEX_PROFILE=core CORTEX_DEV_MODE=1 DMS_AUTH_DISABLED=1 \
    PYTHONPATH=/cortex:/cortex/packages/cortex_contract:/cortex-site \
    python -m uvicorn CortexOS.api.main:app --host 127.0.0.1 --port 8191 > /work/cortex.log 2>&1 & )
( python /src/scripts/fde/rehearsal_vault.py --port 8195 --upstream "$REHEARSAL_SHIM" > /work/vault.log 2>&1 & )
. /work/env.sh
cd /src
i=0
until python -c "from dms_api.migrate import run_migrations; import os; run_migrations(os.environ['DATABASE_URL'])" > /work/migrate.log 2>&1; do
  i=$((i+1)); [ "$i" -lt 15 ] || { cat /work/migrate.log; exit 1; }; sleep 2
done
exec python -m uvicorn dms_api.app:app --host 127.0.0.1 --port 8190 >> /work/dms.log 2>&1
