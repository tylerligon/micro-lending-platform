#!/usr/bin/env bash
# One-time offline upgrade from the integrated candidate or the reports upgrade.
set -euo pipefail
cd "$(dirname "$0")/.."

db=${MYSQL_DATABASE:-micro_lending_dev}
runtime=${LENDING_MYSQL_USER:-console_operator}
credit=${LENDING_CREDIT_MYSQL_USER:-credit_gateway}
client=("${MYSQL_BIN:-/usr/local/mysql/bin/mysql}" "--login-path=${MYSQL_LOGIN_PATH:-cs437}" "--database=$db")
if [[ -n ${MYSQL_UNIX_SOCKET:-} ]]; then client+=(--protocol=SOCKET "--socket=$MYSQL_UNIX_SOCKET"); fi
if [[ -n ${MYSQL_ADMIN_USER:-} ]]; then client+=("--user=$MYSQL_ADMIN_USER"); fi
if [[ ! $db =~ ^[A-Za-z0-9_]+$ || ! $runtime =~ ^[A-Za-z0-9_]+$ || ! $credit =~ ^[A-Za-z0-9_]+$ ]]; then
    echo 'Expected simple database and runtime account names.' >&2
    exit 1
fi
ready=$("${client[@]}" --batch --skip-column-names <<'SQL'
SELECT EXISTS(SELECT 1 FROM information_schema.ROUTINES
              WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_delegated_workflow_policy')
  AND EXISTS(SELECT 1 FROM information_schema.TABLES
             WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='LendingFormField')
  AND NOT EXISTS(SELECT 1 FROM information_schema.ROUTINES
                 WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_delegated_lending_form')
  AND NOT EXISTS(SELECT 1 FROM BorrowerFormField WHERE FormCode='review');
SQL
)
if [[ $ready != 1 ]]; then
    echo 'Expected the integrated ODS before lending form metadata. Inspect the target before upgrading.' >&2
    exit 1
fi
"${client[@]}" < database/02_programmability/061_lending_form_fields.sql
{
    printf 'DELIMITER //\n'
    awk '
        /^CREATE PROCEDURE (sp_prepare_credit|sp_end_credit_request|sp_borrower_workspace|sp_append_note|sp_review_queue_page|sp_marketplace_candidates|sp_repayment_form_terms)\(/ ||
        /^CREATE TRIGGER trg_request_frozen_terms / {
            name=$3
            sub(/\(.*/, "", name)
            print "DROP " $2 " " name " //"
            capture=1
        }
        capture { print }
        capture && /\/\/[[:space:]]*$/ { capture=0 }
    ' database/02_programmability/{036_credit_workflow,037_borrower_intake,038_review_queue,039_lender_marketplace,040_triggers,055_oversight_notes,057_repayment_form_metadata}.sql
    printf 'DELIMITER ;\n'
    printf "GRANT EXECUTE ON PROCEDURE %s.sp_delegated_lending_form TO '%s'@'localhost';\n" "$db" "$runtime"
    printf "GRANT EXECUTE ON PROCEDURE %s.sp_marketplace_candidates TO '%s'@'localhost';\n" "$db" "$credit"
    printf "GRANT EXECUTE ON PROCEDURE %s.sp_review_queue_page TO '%s'@'localhost';\n" "$db" "$credit"
    printf "GRANT EXECUTE ON PROCEDURE %s.sp_repayment_form_terms TO '%s'@'localhost';\n" "$db" "$runtime"
} | "${client[@]}"
