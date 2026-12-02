#!/usr/bin/env bash
# Additive one-time upgrade of the integrated f2b85ac schema. Stop callers first.
set -euo pipefail
cd "$(dirname "$0")/.."
mysql_bin="${MYSQL_BIN:-/usr/local/mysql/bin/mysql}"
login="${MYSQL_LOGIN_PATH:-cs437}"
db="${MYSQL_DATABASE:-micro_lending_dev}"
client=("$mysql_bin" "--login-path=$login" "--database=$db")
ready=$("${client[@]}" --batch --skip-column-names <<'SQL'
SELECT IF(
 (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME IN ('sp_submit_request','sp_lock_policy')) = 2
 AND EXISTS (SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='RequestEvaluationHistory')
 AND NOT EXISTS (SELECT 1 FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME IN ('sp_prepare_assessment','sp_assess_request'))
 AND NOT EXISTS (SELECT 1 FROM Permission WHERE PermissionCode='request.assess'), 'ready','stop');
SQL
)
[[ "$ready" == ready ]] || { echo 'Unexpected schema or already installed: inspect before upgrade.' >&2; exit 1; }
"${client[@]}" < database/02_programmability/032_assessment.sql
"${client[@]}" < database/02_programmability/042_assessment_guards.sql
"${client[@]}" < database/05_validation/010_object_validation.sql
