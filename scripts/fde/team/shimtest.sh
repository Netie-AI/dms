#!/bin/sh
# Run this tree's shim inside the bench container, which holds the CLI sign-in.
#   sh shimtest.sh cold|warm <port> [probe|time]     and    sh shimtest.sh log <name>
set -eu
B=netie-dms-shim-bench
HERE=$(cd "$(dirname "$0")" && pwd)
case "$1" in
  warm) n=6 ;;
  cold) n=0 ;;
  log) docker exec $B sh -c "tail -n 2 /tmp/$2.log" | cut -c1-200; exit 0 ;;
  *) exit 2 ;;
esac
docker exec -i $B sh -c 'cat > /tmp/team_server.py' < "$HERE/../../../tools/cli_shim/server.py"
docker exec -i $B sh -c 'cat > /tmp/shim_probe.py' < "$HERE/shim_probe.py"
docker exec -d -e CLI_SHIM_WARM=$n -e DMS_SHIM_CONCURRENCY=8 $B sh -c "python3 /tmp/team_server.py --port $2 --timeout 120 > /tmp/$1.log 2>&1"
sleep 4
docker exec $B sh -c "grep -c 'Address already in use' /tmp/$1.log || true"
if [ "${3:-}" ]; then
  mode=$3; [ "$mode" = probe ] && mode=
  docker exec -d $B sh -c "python3 /tmp/shim_probe.py $2 $mode > /tmp/$1-$3.log 2>&1"
fi
