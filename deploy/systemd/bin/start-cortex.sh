#!/bin/bash
# @NETIE_PREFIX@/bin/start-cortex.sh. Cortex binds loopback only.
# /etc/netie/cortex.env (mode 600, owner netie) names the serving file (DMS_WAREHOUSE_DB).
set -euo pipefail
cd @NETIE_PREFIX@/cortex
set -a; . /etc/netie/cortex.env; set +a
export CORTEX_PROFILE=core PACK=dms DMS_REFUSE_DEMO_KEYS=1
export OPENVAULT_BASE_URL=http://127.0.0.1:5080
# The one OpenVault listener also answers key verify (POST /api/apikeys/verify).
export CORTEX_OV_VERIFY_URL="${CORTEX_OV_VERIFY_URL:-http://127.0.0.1:5080}"
export CORTEX_OV_SERVICE_TOKEN_FILE=/etc/netie/cortex_ov_service_token
exec .venv/bin/python -m uvicorn CortexOS.api.main:app --host 127.0.0.1 --port 8010
