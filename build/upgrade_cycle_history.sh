#!/usr/bin/env bash
# Add the signed event reader on the populated December 5 ODS with writers drained.
set -euo pipefail
cd "$(dirname "$0")/.."
db=${MYSQL_DATABASE:-micro_lending_midterm_demo}
runtime=${LENDING_MYSQL_USER:-console_operator}
[[ $db =~ ^[A-Za-z0-9_]+$ && $runtime =~ ^[A-Za-z0-9_]+$ ]] || exit 2
client=("${MYSQL_BIN:-mysql}" "--login-path=${MYSQL_LOGIN_PATH:-cs437}" "--database=$db")
if [[ -n ${MYSQL_UNIX_SOCKET:-} ]]; then client+=(--protocol=SOCKET "--socket=$MYSQL_UNIX_SOCKET"); fi
if [[ -n ${MYSQL_ADMIN_USER:-} ]]; then client+=("--user=$MYSQL_ADMIN_USER"); fi
ready=$("${client[@]}" -Ns -e "SELECT COUNT(*)=1 FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_delegated_audit_trail_page'")
[[ $ready == 1 ]] || { echo 'Expected the signed Audit Trail installation' >&2; exit 1; }
"${client[@]}" < database/02_programmability/062_cycle_history.sql
"${client[@]}" -e "GRANT EXECUTE ON PROCEDURE $db.sp_delegated_rq08_history TO '$runtime'@'localhost'"
"${client[@]}" < database/05_validation/010_object_validation.sql
