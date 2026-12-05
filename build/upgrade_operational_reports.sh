#!/usr/bin/env bash
# Offline upgrade from the populated 4280c8d Lending schema. Stop callers and take a backup first.
set -euo pipefail
cd "$(dirname "$0")/.."
mysql=${MYSQL_BIN:-/usr/local/mysql/bin/mysql}
login=${MYSQL_LOGIN_PATH:-cs437}
db=${MYSQL_DATABASE:-micro_lending_midterm_demo}
runtime=${LENDING_MYSQL_USER:-console_operator}
credit=${LENDING_CREDIT_MYSQL_USER:-$runtime}
form_admin=${LENDING_FORM_MYSQL_USER:-repayment_form_admin}
for name in "$db" "$runtime" "$credit" "$form_admin"; do
    [[ $name =~ ^[A-Za-z0-9_]+$ ]] || { echo 'Use simple MySQL schema and account names.' >&2; exit 2; }
done
client=("$mysql" "--login-path=$login" "--database=$db")
if [[ -n ${MYSQL_UNIX_SOCKET:-} ]]; then
    client+=(--protocol=SOCKET "--socket=$MYSQL_UNIX_SOCKET")
fi

preflight=$("${client[@]}" --batch --skip-column-names <<SQL
SELECT EXISTS (SELECT 1 FROM mysql.user WHERE Host='localhost' AND User='$runtime')
   AND EXISTS (SELECT 1 FROM mysql.user WHERE Host='localhost' AND User='$credit')
   AND EXISTS (SELECT 1 FROM mysql.user WHERE Host='localhost' AND User='$form_admin')
   AND NOT EXISTS (SELECT 1 FROM information_schema.TABLES
       WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='LendingFormField')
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
[[ $preflight == 1 ]] || { echo 'Expected a complete predecessor ODS, existing runtime accounts, and no operational-report migration.' >&2; exit 1; }

"${client[@]}" < database/02_programmability/056_operational_reports.sql
"${client[@]}" < database/02_programmability/057_repayment_form_metadata.sql
"${client[@]}" <<'SQL'
DROP PROCEDURE sp_review_request_detail;
DROP PROCEDURE sp_review_queue_page;
DROP PROCEDURE sp_review_queue_scope;
SQL
"${client[@]}" < database/02_programmability/038_review_queue.sql
sed "s/micro_lending_midterm_demo\./$db./g; s/'console_operator'/'$runtime'/g" \
    database/lending_service_grants.sql | "${client[@]}"
sed "s/micro_lending_midterm_demo\./$db./g; s/'console_operator'/'$credit'/g" \
    database/review_queue_grants.sql | "${client[@]}"
sed "s/micro_lending_midterm_demo\./$db./g; s/'repayment_form_admin'/'$form_admin'/g" \
    database/repayment_form_grants.sql | "${client[@]}"
"${client[@]}" < database/05_validation/010_object_validation.sql
echo 'Operational-report upgrade validated.'
