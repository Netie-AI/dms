#!/bin/sh
# Writes env.js, then starts nginx. Does not rewrite the nginx config.
set -eu
/docker-entrypoint.d/40-write-env.sh
exec nginx -g 'daemon off;'
