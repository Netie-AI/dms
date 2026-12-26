#!/bin/sh
# Public allowlist: DMS_API_BASE only.
# The value is the API prefix the browser uses. It is not a server flag, a
# bearer, or a key. Unset leaves env.js empty so the app stays on /api.
# Source with DMS_ENVJS_LIB=1 to load json_string without writing the file.
set -eu

json_string() {
  # JSON string contents (no surrounding quotes). Quotes, slashes, and the
  # characters that can close a script tag are escaped. Other controls are
  # dropped so the file stays valid JavaScript.
  printf '%s' "$1" | awk '
    BEGIN { ORS = "" }
    {
      if (NR > 1) printf "\\n"
      s = $0
      gsub(/\\/, "\\\\", s)
      gsub(/"/, "\\\"", s)
      gsub(/\r/, "\\r", s)
      gsub(/\t/, "\\t", s)
      gsub(/</, "\\u003c", s)
      gsub(/>/, "\\u003e", s)
      gsub(/&/, "\\u0026", s)
      gsub(/[\001-\010\013\014\016-\037]/, "", s)
      printf "%s", s
    }
  '
}

if [ "${DMS_ENVJS_LIB:-}" = "1" ]; then
  return 0 2>/dev/null || exit 0
fi

OUT="${DMS_ENVJS_OUT:-/usr/share/nginx/html/env.js}"

pairs=""

# add NAME IS_SET VALUE. The value is data for %s, never the format string.
add() {
  [ -n "$2" ] || return 0
  if [ "${#3}" -gt 512 ]; then
    echo "$1 is too long; left out of env.js" >&2
    return 0
  fi
  pairs="$pairs${pairs:+,}\"$1\":\"$(json_string "$3")\""
}

add DMS_API_BASE "${DMS_API_BASE+x}" "${DMS_API_BASE-}"
# Address of Netie Crew, for "Hand over to Crew" under an answer. Unset: the button is not there.
add DMS_CREW_URL "${DMS_CREW_URL+x}" "${DMS_CREW_URL-}"
printf 'window.__ENV={%s};\n' "$pairs" > "$OUT"
