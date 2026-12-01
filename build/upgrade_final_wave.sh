#!/usr/bin/env bash
# Offline, one-time from the 8fb8b54 requests-only dashboard, with or without the quarterly journal.
set -euo pipefail
cd "$(dirname "$0")/.."
mysql=${MYSQL_BIN:-/usr/local/mysql/bin/mysql}
login=${MYSQL_LOGIN_PATH:-cs437}
db=${MYSQL_DATABASE:-micro_lending_dev}
client=("$mysql" "--login-path=$login" "--database=$db")
preflight=$("${client[@]}" --batch --skip-column-names <<'SQL'
SELECT CASE WHEN
 (SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE') IN (21,22)
 AND (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME IN
 ('sp_dashboard_summary','sp_dashboard_requests','sp_daily_ods_metrics','sp_daily_ods_snapshot','sp_require_dashboard_scope'))=5
 AND (SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE() AND TRIGGER_NAME LIKE 'trg_submission_day_%')=2
 AND EXISTS (SELECT 1 FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='LoanRequest' AND INDEX_NAME='ix_dashboard_submitted')
 AND NOT EXISTS (SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN ('DashboardFinancialDay','TemporalCoverage'))
 AND NOT EXISTS (SELECT 1 FROM Permission WHERE PermissionCode='repayment.post')
 THEN 'ready' ELSE 'unrecognized' END;
SELECT (SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN
 ('QuarterlyChange','QuarterlyActivation','QuarterlyRepayment')) +
 (SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE() AND TRIGGER_NAME LIKE 'trg_quarterly_%');
SQL
)
case "$preflight" in
    $'ready\n0') quarterly=install ;;
    $'ready\n10') quarterly=present ;;
    *) echo 'Expected a requests-only dashboard with an absent or complete quarterly journal. Inspect the target before upgrading.' >&2; exit 1 ;;
esac
install_sql() {
    echo "Applying $1 to $db"
    "${client[@]}" < "$1"
}
install_sql database/migrations/040_dashboard_routines.sql
install_sql database/02_programmability/012_daily_ods_metrics.sql
if [[ $quarterly == install ]]; then
    install_sql database/02_programmability/013_quarterly_source.sql
fi
# The manifest puts all post-fixture upgrades and final validation after this marker.
while IFS= read -r file; do
    install_sql "$file"
done < <(awk '$0 == "# database/04_seed/020_midterm_sample_data.sql" { emit=1; next } emit && /^database\// { print }' database/manifest.txt)
echo 'Upgrade complete. Apply the documented runtime grants before restarting callers.'

