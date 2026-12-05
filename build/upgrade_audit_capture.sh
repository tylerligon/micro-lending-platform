#!/usr/bin/env bash
# Offline cutover from the signed candidate. Leave pre-cutover evidence as recorded.
set -euo pipefail
cd "$(dirname "$0")/.."
db=${MYSQL_DATABASE:-micro_lending_midterm_demo}
runtime=${LENDING_MYSQL_USER:-console_operator}
[[ $db =~ ^[A-Za-z0-9_]+$ && $runtime =~ ^[A-Za-z0-9_]+$ ]] || exit 2
client=("${MYSQL_BIN:-mysql}" "--login-path=${MYSQL_LOGIN_PATH:-cs437}" "--database=$db")
if [[ -n ${MYSQL_UNIX_SOCKET:-} ]]; then
    client+=(--protocol=SOCKET "--socket=$MYSQL_UNIX_SOCKET")
fi
if [[ -n ${MYSQL_ADMIN_USER:-} ]]; then
    client+=("--user=$MYSQL_ADMIN_USER")
fi
state=$("${client[@]}" --batch --skip-column-names <<'SQL'
SELECT EXISTS (SELECT 1 FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE()
        AND ROUTINE_NAME='sp_delegation_verify')
    AND EXISTS (SELECT 1 FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE()
        AND ROUTINE_NAME='sp_audit_trail_page')
    AND NOT EXISTS (SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()
        AND TABLE_NAME='ControlChange')
    AND NOT EXISTS (SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA='micro_lending_reporting'
        AND TABLE_NAME='PublicationChange');
SELECT EXISTS (SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='micro_lending_reporting');
SQL
)
case "$state" in
    $'1\n1') report=1 ;;
    $'1\n0') report=0 ;;
    *) echo 'Expected the signed predecessor with the original Audit Trail and no existing capture installation.' >&2; exit 1 ;;
esac
# Retire unsigned read grants with their routine. Restore only the signed entry.
"${client[@]}" -e 'DROP PROCEDURE sp_audit_trail_page'
"${client[@]}" < database/02_programmability/053_audit_trail.sql
"${client[@]}" < database/02_programmability/061_control_capture.sql
{
    echo 'DELIMITER //'
    echo 'DROP PROCEDURE sp_record_failure //'
    sed -n '/^CREATE PROCEDURE sp_record_failure(/,/^END \/\//p' database/02_programmability/025_entitlements.sql
    echo 'DROP PROCEDURE sp_delegated_role_assets //'
    sed -n '/^CREATE PROCEDURE sp_delegated_role_assets(/,/^END \/\//p' database/02_programmability/060_delegated_identity.sql
    echo 'DELIMITER ;'
} | "${client[@]}"
"${client[@]}" -e "GRANT EXECUTE ON PROCEDURE $db.sp_delegated_audit_trail_page TO '$runtime'@'localhost'"
"${client[@]}" -e "GRANT EXECUTE ON PROCEDURE $db.sp_delegated_role_assets TO '$runtime'@'localhost'"
if [[ $report == 1 ]]; then
    sed -n '/^-- Publication capture starts here/,$p' database/quarterly_reporting.sql |
        "${client[@]}" --database=micro_lending_reporting
fi
MYSQL_DATABASE="$db" LENDING_MYSQL_USER="$runtime" bash build/upgrade_financing_history.sh
MYSQL_DATABASE="$db" bash build/upgrade_workflow_actions.sh
"${client[@]}" < database/05_validation/010_object_validation.sql
