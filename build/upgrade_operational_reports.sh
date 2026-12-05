#!/usr/bin/env bash
# Offline upgrade from the populated 4280c8d Lending schema. Stop callers and take a backup first.
set -euo pipefail
cd "$(dirname "$0")/.."
mysql=${MYSQL_BIN:-/usr/local/mysql/bin/mysql}
login=${MYSQL_LOGIN_PATH:-cs437}
db=${MYSQL_DATABASE:-micro_lending_midterm_demo}
runtime=${LENDING_MYSQL_USER:-console_operator}
credit=${LENDING_CREDIT_MYSQL_USER:-credit_gateway}
form_admin=${LENDING_FORM_MYSQL_USER:-repayment_form_admin}
for name in "$db" "$runtime" "$credit" "$form_admin"; do
    [[ $name =~ ^[A-Za-z0-9_]+$ ]] || { echo 'Use simple MySQL schema and account names.' >&2; exit 2; }
done
if [[ $runtime == "$credit" || $runtime == "$form_admin" || $credit == "$form_admin" ]]; then
    echo 'Use distinct Lending, credit and repayment-form accounts.' >&2
    exit 2
fi
client=("$mysql" "--login-path=$login" "--database=$db")
if [[ -n ${MYSQL_UNIX_SOCKET:-} ]]; then
    client+=(--protocol=SOCKET "--socket=$MYSQL_UNIX_SOCKET")
fi

preflight=$("${client[@]}" --batch --skip-column-names <<SQL
SELECT EXISTS (SELECT 1 FROM mysql.user WHERE Host='localhost' AND User='$runtime')
   AND EXISTS (SELECT 1 FROM mysql.user WHERE Host='localhost' AND User='$credit')
   AND EXISTS (SELECT 1 FROM mysql.user WHERE Host='localhost' AND User='$form_admin')
   AND 5 = (SELECT COUNT(*) FROM mysql.user WHERE Host='localhost'
       AND User IN ('borrower_gateway','assessment_worker','funding_expiry_worker','delinquency_worker','identity_pruner'))
   AND EXISTS (SELECT 1 FROM mysql.user WHERE Host='localhost' AND User='repay_gateway')
   AND EXISTS (SELECT 1 FROM performance_schema.setup_consumers
       WHERE NAME='events_transactions_current' AND ENABLED='YES')
   AND EXISTS (SELECT 1 FROM performance_schema.setup_instruments WHERE NAME='transaction' AND ENABLED='YES')
   AND NOT EXISTS (SELECT 1 FROM information_schema.TABLES
       WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN ('LendingFormField','DelegationSigner'))
   AND NOT EXISTS (SELECT 1 FROM information_schema.ROUTINES
       WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_pending_assessment_requests')
   AND NOT EXISTS (SELECT 1 FROM IndicatorValue WHERE IndicatorCode='RequestPurposePreset')
   AND EXISTS (SELECT 1 FROM information_schema.ROUTINES
       WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_oversight_notes')
   AND EXISTS (SELECT 1 FROM information_schema.ROUTINES
       WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_review_queue_page')
   AND NOT EXISTS (SELECT 1 FROM information_schema.ROUTINES
       WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_rq06_monthly')
   AND NOT EXISTS (SELECT 1 FROM Permission WHERE PermissionCode IN
       ('reports.monthly.read','reports.review_queue.read'));
SQL
)
[[ $preflight == 1 ]] || { echo 'Expected a complete predecessor ODS, provisioned runtime accounts, transaction instrumentation, and no prior migration.' >&2; exit 1; }

"${client[@]}" < database/02_programmability/056_operational_reports.sql
"${client[@]}" < database/02_programmability/057_repayment_form_metadata.sql
"${client[@]}" <<'SQL'
DROP PROCEDURE sp_review_request_detail;
DROP PROCEDURE sp_review_queue_page;
DROP PROCEDURE sp_review_queue_scope;
SQL
"${client[@]}" < database/02_programmability/038_review_queue.sql
# Finish the integrated schema before running its census.
"${client[@]}" < database/02_programmability/033_assessment_recovery.sql
"${client[@]}" < database/02_programmability/037_borrower_purpose_presets.sql
"${client[@]}" < database/02_programmability/040_account_status_guard.sql
MYSQL_DATABASE="$db" bash build/upgrade_delegation.sh
MYSQL_DATABASE="$db" bash build/upgrade_lending_forms.sh

revoke_execute() {
    local account=$1 routine
    shift
    for routine in "$@"; do
        echo "REVOKE IF EXISTS EXECUTE ON PROCEDURE $db.$routine FROM '$account'@'localhost';"
    done
}
{
    revoke_execute "$runtime" sp_configure_role sp_configure_permission sp_set_role sp_set_request_transition \
        sp_record_failure sp_failure_exists sp_post_repayment sp_evaluate_delinquency sp_append_note \
        sp_prepare_credit sp_calculate_credit sp_finish_credit sp_cancel_request
    revoke_execute "$credit" sp_prepare_credit sp_calculate_credit sp_finish_credit sp_cancel_request
    revoke_execute repay_gateway sp_post_repayment
    revoke_execute borrower_gateway sp_borrower_workspace sp_save_profile sp_create_loan_request \
        sp_update_loan_request sp_prepare_submission sp_submit_request sp_borrower_resume_assessment
    revoke_execute "$form_admin" sp_set_repayment_amount_format
    for table in Role Permission RolePermission RequestWorkflowState RequestWorkflowAction RequestWorkflowTransition; do
        echo "REVOKE IF EXISTS SELECT ON $db.$table FROM '$runtime'@'localhost';"
    done
} | "${client[@]}"

apply_grants() {
    local file=$1 old=$2 account=$3
    sed "s/micro_lending_midterm_demo\./$db./g; s/'$old'/'$account'/g" "database/$file" | "${client[@]}"
}
for file in entitlements_console_grants.sql lending_service_grants.sql; do
    apply_grants "$file" console_operator "$runtime"
done
for file in review_queue_grants.sql credit_workflow_grants.sql lender_marketplace_grants.sql; do
    apply_grants "$file" console_operator "$credit"
done
apply_grants repayment_form_grants.sql repayment_form_admin "$form_admin"
for file in repayment_grants.sql borrower_intake_grants.sql funding_expiry_grants.sql \
    delinquency_worker_grants.sql delegation_maintenance_grants.sql; do
    sed "s/micro_lending_midterm_demo\./$db./g" "database/$file" | "${client[@]}"
done
"${client[@]}" < database/05_validation/010_object_validation.sql
echo 'Integrated ODS upgrade validated.'
