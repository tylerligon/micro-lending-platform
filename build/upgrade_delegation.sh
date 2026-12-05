#!/usr/bin/env bash
# Offline and one-time from Tyler's complete split-service schema. Apply runtime grants separately.
set -euo pipefail
cd "$(dirname "$0")/.."

client=("${MYSQL_BIN:-/usr/local/mysql/bin/mysql}" "--login-path=${MYSQL_LOGIN_PATH:-cs437}"
        "--database=${MYSQL_DATABASE:-micro_lending_dev}")
if [[ -n ${MYSQL_UNIX_SOCKET:-} ]]; then
    client+=(--protocol=SOCKET "--socket=$MYSQL_UNIX_SOCKET")
fi
if [[ -n ${MYSQL_ADMIN_USER:-} ]]; then
    client+=("--user=$MYSQL_ADMIN_USER")
fi

ready=$("${client[@]}" --batch --skip-column-names <<'SQL'
SELECT EXISTS (SELECT 1 FROM information_schema.ROUTINES
               WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_append_note')
 AND EXISTS (SELECT 1 FROM information_schema.TABLES
             WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='RepaymentAllocationHistory')
 AND NOT EXISTS (SELECT 1 FROM information_schema.TABLES
                 WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME LIKE 'Delegation%')
 AND EXISTS (SELECT 1 FROM performance_schema.setup_instruments WHERE NAME='transaction' AND ENABLED='YES')
 AND EXISTS (SELECT 1 FROM performance_schema.setup_consumers
             WHERE NAME='events_transactions_current' AND ENABLED='YES');
SQL
)
if [[ $ready != 1 ]]; then
    echo 'Expected the complete split-service ODS with transaction instrumentation and no delegation tables.' >&2
    exit 1
fi

# Source the same technical entry points as a fresh build without rerunning seed or history DDL.
{
    printf 'DELIMITER //\n'
    awk '
        /^CREATE PROCEDURE (sp_abort_assessment_cipher|sp_prepare_assessment|sp_assess_request|sp_expire_request|sp_run_due_delinquency)\(/ {
            routine = $3
            sub(/\(.*/, "", routine)
            print "DROP PROCEDURE " routine " //"
            capture = 1
        }
        capture { print }
        capture && /\/\/[[:space:]]*$/ { capture = 0 }
    ' database/02_programmability/{032_assessment,036_credit_workflow,054_delinquency}.sql
    printf 'DELIMITER ;\n'
} | "${client[@]}"
"${client[@]}" < database/02_programmability/060_delegated_identity.sql
