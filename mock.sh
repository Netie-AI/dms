#!/bin/bash
# mock.sh <image sha7> <run name> <s56|o56>: mock users, business questions, messy data, all through the gate
T=/mnt/cache/netie-apps/rel-test; M=/mnt/cache/netie-apps/build/mock; Q=/mnt/cache/netie-apps/api-credit; G=http://127.0.0.1:8132
umask 077; sed "s#^DMS_LLM_DIRECT_HOPS=.*#DMS_LLM_DIRECT_HOPS=$G/$3/$2/v1|claude#" $T/env.list > $Q/env.list
grep -q 8131 $Q/env.list && { echo "still the bridge"; exit 1; }
# the data stays loaded: start the databases when they exist, load them only once
docker start mock-erp mock-crm >/dev/null 2>&1 || bash $M/scripts/verify/mock_company/up.sh netie-core /mnt/cache/netie-apps/mock 0-3
# the first lines of run.sh rebuild env.list from the old container: skip them, use ours
rm -rf $Q/code; cp -a /mnt/cache/netie-apps/build/${CODE:-rel-test2} $Q/code; chmod -R a+rX $Q/code
P=; for d in apps/api packages/core packages/cortex_client packages/executor packages/ledger packages/ao_vendor packages/create_docs; do P=$P/code/$d:; done
grep -v 'rel-test-api --format\|env.new' $T/run.sh | sed "s#--env-file \$T/env.list#--env-file $Q/env.list -v $Q/code:/code -e PYTHONPATH=$P#" > $Q/run-api.sh
bash $Q/run-api.sh $1; sleep 8; docker update --cpus 2 --cpu-shares 128 rel-test-api mock-erp mock-crm >/dev/null; rm -f $T/sql.log $T/link.log
docker exec -u 0 rel-test-api sh -c 'python /mv/mock_company/trace_sql.py $(python -c "import dms_executor.inplace_ask as m;print(m.__file__)"); touch /t/sql.log /t/link.log; chmod 666 /t/sql.log /t/link.log'
docker restart rel-test-api >/dev/null
for i in $(seq 90); do docker exec rel-test-api python -c "import socket;s=socket.socket();s.settimeout(2);raise SystemExit(s.connect_ex(('127.0.0.1',8250)))" && break; sleep 2; done
docker exec rel-test-api env | grep -c "$G/$3/$2"; docker exec rel-test-api python -c "import dms_executor.inplace_ask as m;print(m.__file__)"
docker exec -u 0 rel-test-api python -u /mv/mock_users.py --api http://127.0.0.1:8250 --user-model $G/s56/client/v1 --login-file /mock/login --out /t/$2.json --truth /t/truth.json --at-once 5 > $Q/$2-mock.log 2>&1; echo "mock ended $?"
docker exec -u 0 rel-test-api python -u /t/q28.py http://127.0.0.1:8250 /t/csv_clean /t/q-$2.json 3 > $Q/$2-q28.log 2>&1; echo "q28 ended $?"
docker exec -u 0 rel-test-api python -u /t/mess.py http://127.0.0.1:8250 /t/m-$2.json 2 > $Q/$2-mess.log 2>&1; echo "mess ended $?"
