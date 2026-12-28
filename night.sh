#!/bin/bash
# night.sh: the unattended chain. One line per step in night.log
Q=/mnt/cache/netie-apps/api-credit; X=/mnt/cache/netie-apps/bird-next/export; exec >> $Q/night.log 2>&1
say() { echo "$(date +%d_%H:%M) $*"; }
ended() { grep -q '^exit ' $X/$1/run.log 2>/dev/null; }
diag() { docker exec -w /proof $1 python -u /data/export/tools/diag.py /data/export/bird500 /data/export "$2" "$3" 5 > $Q/$2.log 2>&1; say "$2 ended $?"; }
mkdir -p $X/tools; cp $Q/diag.py $X/tools/; small() { docker update --cpus 1 --cpu-shares 64 $1 >/dev/null; }; say "start"
docker image inspect dms-api:release-da56138 >/dev/null 2>&1 || bash /mnt/cache/netie-apps/rel-test/build2.sh | tail -2; say "image there"
until ended main-s56 && ended combo-s56; do sleep 30; done; say "both Sonnet arms ended"
docker rm -f bird-combo-s56 >/dev/null
bash $Q/arm.sh rel-test main-o56 8303 o56 5; small bird-main-o56; say "Opus arm started"
diag bird-main-s56 diag-s56 main-s56,combo-s56
until ended main-o56; do sleep 60; done; say "Opus arm ended"
diag bird-main-s56 diag-o56 main-o56
docker rm -f bird-main-o56 bird-main-s56 >/dev/null
bash $Q/mock.sh da56138 api-combo-s56 s56; say "mock on combo ended"
docker rm -f rel-test-api mock-erp mock-crm >/dev/null; say "night chain done"
