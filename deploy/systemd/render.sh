#!/bin/bash
# Render the unit and launcher templates in this directory into place.
#   sudo deploy/systemd/render.sh [PREFIX] [USER]      defaults: /opt/netie netie
# Only @NETIE_PREFIX@ and @NETIE_USER@ are substituted. No secret passes through here.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
prefix="${1:-/opt/netie}"
user="${2:-netie}"
case "$prefix$user" in *[!A-Za-z0-9/._-]*) echo "render: prefix and user must be plain path characters" >&2; exit 2;; esac
install -d -o "$user" -g "$user" -m 750 "$prefix/bin"
for f in "$here"/bin/start-*.sh; do
  sed -e "s|@NETIE_PREFIX@|$prefix|g" -e "s|@NETIE_USER@|$user|g" "$f" > "$prefix/bin/$(basename "$f")"
  chown "$user:$user" "$prefix/bin/$(basename "$f")"; chmod 750 "$prefix/bin/$(basename "$f")"
done
for f in "$here"/netie-*.service; do
  sed -e "s|@NETIE_PREFIX@|$prefix|g" -e "s|@NETIE_USER@|$user|g" "$f" > "/etc/systemd/system/$(basename "$f")"
  chmod 644 "/etc/systemd/system/$(basename "$f")"
done
systemctl daemon-reload
if grep -n '@[A-Z_]*@' "$prefix"/bin/start-*.sh /etc/systemd/system/netie-*.service; then
  echo "render: an unreplaced placeholder is left" >&2; exit 1
fi
echo "rendered into $prefix/bin and /etc/systemd/system"
