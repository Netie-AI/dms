#!/bin/bash
# @NETIE_PREFIX@/bin/start-crew.sh. Crew binds loopback only; nginx puts it on the
# network at port 8443, so sign-in is on and the proxy on this machine is trusted.
set -euo pipefail
cd @NETIE_PREFIX@/cortex
export CREW_SIGNIN=1 CREW_TRUSTED_PROXY=127.0.0.1
export CREW_DATA_DIR=/var/lib/netie/crew CREW_PORT=8020
export CREW_ENGINE_URL=http://127.0.0.1:8010
export OPENVAULT_BASE_URL=http://127.0.0.1:5080
exec .venv/bin/python -m CortexOS.crew --port 8020
