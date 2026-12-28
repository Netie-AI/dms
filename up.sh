#!/bin/bash
# up.sh: start the budget gate beside OpenVault (loopback of netie-core only)
O=/mnt/cache/netie-apps/api-credit; mkdir -p $O/out; cp "$(dirname "$0")"/*.py "$(dirname "$0")"/*.sh $O/
docker rm -f api-tap >/dev/null 2>&1
docker run -d --name api-tap --network container:netie-core --restart no --label netie.updater=off --cpus 0.5 -m 256m \
  --env-file <(grep '^OPENVAULT_API_KEY=' /mnt/cache/netie-apps/svc/secrets/dms.env) -e DAY_USD="${1:-24}" -e SLOTS=10 \
  -v $O/tap.py:/tap.py:ro -v $O/out:/out python:3.12-alpine python /tap.py | cut -c1-12
