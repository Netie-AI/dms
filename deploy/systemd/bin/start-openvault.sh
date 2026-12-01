#!/bin/bash
# @NETIE_PREFIX@/bin/start-openvault.sh. OpenVault binds loopback only.
# Do not set OPENVAULT_ALLOW_PUBLIC_BIND. Unseal is an operator step (docs/DEPLOY.md);
# nothing here, and no ExecStartPost, ever reads a passphrase.
set -euo pipefail
export OPENVAULT_HOME=/var/lib/netie/openvault-home
export OPENVAULT_ROUTE_POLICY=/etc/netie/route_policy.json
export OPENVAULT_VERIFY_SERVICES=cortex
cd @NETIE_PREFIX@/openvault/OpenMW
exec /usr/local/bin/uv run --no-sync openmw console --host 127.0.0.1 --port 5000 \
     --cortex-url http://127.0.0.1:8010 --no-open-browser
