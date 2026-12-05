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
ready=$("${client[@]}" -Ns -e "SELECT EXISTS(SELECT 1 FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_delegated_audit_trail_page') AND NOT EXISTS(SELECT 1 FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_delegated_rq08_history') AND EXISTS(SELECT 1 FROM mysql.user WHERE User='$runtime' AND Host='localhost')")
[[ $ready == 1 ]] || { echo 'Expected the signed Audit Trail installation' >&2; exit 1; }
# Replace the three internal writers and the existing signed correlation reader.
{
    echo 'DELIMITER //'
    for routine in sp_update_loan_request sp_prepare_submission sp_submit_request; do
        echo "DROP PROCEDURE $routine //"
        sed -n "/^CREATE PROCEDURE $routine(/,/^END \/\//p" database/02_programmability/030_procedures.sql
    done
    echo 'DELIMITER ;'
} | "${client[@]}"
"${client[@]}" -e 'DROP PROCEDURE sp_delegated_audit_trail_page'
"${client[@]}" < database/02_programmability/053_audit_trail.sql
"${client[@]}" -e "GRANT EXECUTE ON PROCEDURE $db.sp_delegated_audit_trail_page TO '$runtime'@'localhost'"
"${client[@]}" < database/02_programmability/062_cycle_history.sql
"${client[@]}" -e "GRANT EXECUTE ON PROCEDURE $db.sp_delegated_rq08_history TO '$runtime'@'localhost'"
bash build/upgrade_stored_domains.sh
"${client[@]}" < database/05_validation/010_object_validation.sql
