#!/bin/bash
# arm.sh <src clone> <name> <port> <s56|o56> <at once>: BIRD dev split on a clone's code, through the gate
B=/mnt/cache/netie-apps; IMG=release-a6d582f
sed -e "s#SRC=$B/build/rel-test#SRC=$B/build/$1#" -e "s#bird-rel-api#bird-$2#g" -e "s#8098#$3#g" \
 -e "s#http://127.0.0.1:8131/v1|claude#http://127.0.0.1:8132/$4/$2/v1|claude#" \
 -e "s#--client-base http://127.0.0.1:8131/v1#--client-base http://127.0.0.1:8132/s56/client/v1#" $B/bird-next/runrel.sh > $B/api-credit/run-$2.sh
grep -q 8131 $B/api-credit/run-$2.sh && { echo "still uses the bridge"; exit 1; }
bash $B/api-credit/run-$2.sh ${IMG#release-} $2 $5
