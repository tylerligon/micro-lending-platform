#!/usr/bin/env bash
# Offline cutover from an installed lending-forms release (with or without control capture).
set -euo pipefail
cd "$(dirname "$0")/.."
db=${MYSQL_DATABASE:-micro_lending_midterm_demo}
runtime=${LENDING_MYSQL_USER:-console_operator}
[[ $db =~ ^[A-Za-z0-9_]+$ && $runtime =~ ^[A-Za-z0-9_]+$ ]] || exit 2
client=("${MYSQL_BIN:-mysql}" "--login-path=${MYSQL_LOGIN_PATH:-cs437}" "--database=$db")
if [[ -n ${MYSQL_UNIX_SOCKET:-} ]]; then client+=(--protocol=SOCKET "--socket=$MYSQL_UNIX_SOCKET"); fi
if [[ -n ${MYSQL_ADMIN_USER:-} ]]; then client+=("--user=$MYSQL_ADMIN_USER"); fi

ready=$("${client[@]}" --batch --skip-column-names <<'SQL'
SELECT EXISTS (SELECT 1 FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE()
      AND ROUTINE_NAME='sp_delegated_lending_form')
  AND EXISTS (SELECT 1 FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE()
      AND TRIGGER_NAME='trg_account_status_transition')
  AND NOT EXISTS (SELECT 1 FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE()
      AND TRIGGER_NAME IN ('trg_account_status_insert','trg_audit_outcome_insert'));
SQL
)
[[ $ready == 1 ]] || { echo 'Expected the lending-forms release before the stored-domain cutover.' >&2; exit 1; }

# Use the current sources for the account-status guards in older implementations.
# Only sp_require_permission has a direct grant on the signed release.
{
    echo 'DELIMITER //'
    awk '
        /^CREATE PROCEDURE (sp_require_role|sp_require_permission|sp_create_loan_request|sp_set_role|sp_set_account_status|sp_prepare_credit)[ (]/ {
            name=$3
            sub(/\(.*/, "", name)
            print "DROP PROCEDURE " name " //"
            capture=1
        }
        capture { print }
        capture && /^END \/\/[[:space:]]*$/ { capture=0 }
    ' database/02_programmability/{025_entitlements,030_procedures,036_credit_workflow}.sql
    echo 'DELIMITER ;'
    echo 'DROP TRIGGER trg_account_status_transition;'
    cat database/02_programmability/040_account_status_guard.sql
    echo "GRANT EXECUTE ON PROCEDURE $db.sp_require_permission TO '$runtime'@'localhost';"
} | "${client[@]}"
"${client[@]}" < database/02_programmability/062_stored_domains.sql
