#!/bin/bash
# @NETIE_PREFIX@/bin/start-cortex.sh. Cortex binds loopback only.
# /etc/netie/cortex.env (mode 600, owner netie) must set CORTEX_OV_VERIFY_URL to the
# loopback OpenVault listener that answers POST /api/apikeys/verify (never port 5000).
set -euo pipefail
cd @NETIE_PREFIX@/cortex
set -a; . /etc/netie/cortex.env; set +a
: "${CORTEX_OV_VERIFY_URL:?set CORTEX_OV_VERIFY_URL in /etc/netie/cortex.env}"
# The serving file, named once for both services (F-TBD-123): Cortex reads
# DMS_WAREHOUSE_DB; dms.env names the same path as CORTEX_WAREHOUSE_DB.
: "${DMS_WAREHOUSE_DB:?set DMS_WAREHOUSE_DB in /etc/netie/cortex.env to the serving file dms.env names as CORTEX_WAREHOUSE_DB}"
export CORTEX_PROFILE=core PACK=dms DMS_REFUSE_DEMO_KEYS=1
export OPENVAULT_BASE_URL=http://127.0.0.1:5000
export CORTEX_OV_SERVICE_TOKEN_FILE=/etc/netie/cortex_ov_service_token
exec .venv/bin/python -m uvicorn CortexOS.api.main:app --host 127.0.0.1 --port 8010
