#!/bin/bash
# Runs once, inside the mysql:8.0 entrypoint, before 02-seed.sql.
# Creates the login DMS uses: SELECT and SHOW VIEW on the demo database, nothing else.
# The password comes from the container env (MYSQL_WH_RO_PASSWORD), never from git.
# The entrypoint sources a non-executable .sh, so no `set -u` here: it would leak
# into the entrypoint's own shell.
set -eo pipefail

: "${MYSQL_WH_RO_PASSWORD:?MYSQL_WH_RO_PASSWORD must be set}"
case "$MYSQL_WH_RO_PASSWORD" in
  *\'*|*\\*) echo "MYSQL_WH_RO_PASSWORD must not contain quotes or backslashes" >&2; exit 1 ;;
esac

mysql --protocol=socket -uroot -p"${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE USER IF NOT EXISTS 'dms_ro'@'%' IDENTIFIED BY '${MYSQL_WH_RO_PASSWORD}';
GRANT SELECT, SHOW VIEW ON \`${MYSQL_DATABASE}\`.* TO 'dms_ro'@'%';
SQL
echo "dms_ro created with SELECT, SHOW VIEW on ${MYSQL_DATABASE}.*"
