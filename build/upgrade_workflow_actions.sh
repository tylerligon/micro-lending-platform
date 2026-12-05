#!/usr/bin/env bash
# Offline installer for a populated signed ODS. Stop Lending and take a backup first.
set -euo pipefail
cd "$(dirname "$0")/.."
db=${MYSQL_DATABASE:-micro_lending_midterm_demo}
credit=${LENDING_CREDIT_MYSQL_USER:-credit_gateway}
expiry=${LENDING_EXPIRY_MYSQL_USER:-funding_expiry_worker}
for name in "$db" "$credit" "$expiry"; do [[ $name =~ ^[A-Za-z0-9_]+$ ]] || exit 2; done
[[ $credit != "$expiry" ]] || { echo 'Use distinct credit and expiry accounts.' >&2; exit 2; }
client=("${MYSQL_BIN:-mysql}" "--login-path=${MYSQL_LOGIN_PATH:-cs437}" "--database=$db")
if [[ -n ${MYSQL_UNIX_SOCKET:-} ]]; then client+=(--protocol=SOCKET "--socket=$MYSQL_UNIX_SOCKET"); fi
if [[ -n ${MYSQL_ADMIN_USER:-} ]]; then client+=("--user=$MYSQL_ADMIN_USER"); fi

ready=$("${client[@]}" --batch --skip-column-names <<SQL
SELECT (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE()
        AND ROUTINE_NAME IN ('sp_delegated_cancel_request','sp_expire_request','fn_lending_text_valid'))=3
    AND (SELECT COUNT(*) FROM mysql.user WHERE Host='localhost' AND User IN ('$credit','$expiry'))=2;
SQL
)
[[ $ready == 1 ]] || { echo 'Expected signed cancellation, lending metadata and the provisioned worker account.' >&2; exit 1; }
{
    echo 'DELIMITER //'
    echo 'DROP PROCEDURE IF EXISTS sp_end_credit_request //'
    sed -n '/^CREATE PROCEDURE sp_end_credit_request(/,/^END \/\//p' database/02_programmability/036_credit_workflow.sql
    echo 'DELIMITER ;'
} | "${client[@]}"
"${client[@]}" < database/02_programmability/063_workflow_actions.sql
sed "s/micro_lending_midterm_demo\./$db./g; s/'credit_gateway'/'$credit'/g" database/review_queue_grants.sql | "${client[@]}"
sed "s/micro_lending_midterm_demo\./$db./g; s/'funding_expiry_worker'/'$expiry'/g" database/funding_expiry_grants.sql | "${client[@]}"
