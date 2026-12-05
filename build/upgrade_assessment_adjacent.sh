#!/usr/bin/env bash
# Offline, one-time upgrade from either the f2b85ac or Dec 2 ODS.
set -euo pipefail
cd "$(dirname "$0")/.."
mysql=${MYSQL_BIN:-/usr/local/mysql/bin/mysql}
login=${MYSQL_LOGIN_PATH:-cs437}
db=${MYSQL_DATABASE:-micro_lending_dev}
client=("$mysql" "--login-path=$login" "--database=$db")
preflight=$("${client[@]}" --batch --skip-column-names <<'SQL'
WITH census AS (
    SELECT
      (SELECT COUNT(*) FROM information_schema.TABLES
       WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE') AS tables_found,
      (SELECT COUNT(*) FROM information_schema.ROUTINES
       WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_TYPE='PROCEDURE') AS procedures_found
)
SELECT CASE
    WHEN NOT EXISTS (SELECT 1 FROM TemporalCoverage WHERE Singleton=1)
      OR (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE()
          AND ROUTINE_NAME IN ('sp_post_repayment','sp_temporal_scope','sp_temporal_changes','sp_temporal_as_of'))<>4
      OR NOT EXISTS (SELECT 1 FROM information_schema.VIEWS
                     WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='v_temporal_changes')
      OR EXISTS (SELECT 1 FROM Permission
                 WHERE PermissionCode IN ('loan.evaluate','note.append','note.read',
                                          'reports.monthly.read','reports.review_queue.read'))
      THEN 'unrecognized'
    WHEN tables_found=33 AND procedures_found=48
      AND NOT EXISTS (SELECT 1 FROM Permission WHERE PermissionCode='repayment.form.read')
      THEN 'f2b85ac'
    WHEN tables_found=38 AND procedures_found=70
      AND EXISTS (SELECT 1 FROM Permission WHERE PermissionCode='repayment.form.read')
      AND (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE()
           AND ROUTINE_NAME IN ('sp_delegation_begin','sp_commit_funding','sp_read_repayment_form'))=3
      THEN 'dec2'
    ELSE 'unrecognized' END FROM census;
SQL
)
if [[ $preflight != f2b85ac && $preflight != dec2 ]]; then
    echo 'Expected the f2b85ac or Dec 2 ODS with completed temporal cutover. Inspect the target before upgrading.' >&2
    exit 1
fi
install_sql() {
    echo "Applying $1 to $db"
    "${client[@]}" < "$1"
}
if [[ $preflight == f2b85ac ]]; then
# MySQL removes routine-specific privileges when a procedure is dropped.
# Keep the existing grantees and grant options when replacing these routines.
reader_grants=$("${client[@]}" --batch --raw --skip-column-names <<'SQL'
SELECT CONCAT('GRANT ', CONCAT_WS(', ',
    IF(FIND_IN_SET('Execute', Proc_priv), 'EXECUTE', NULL),
    IF(FIND_IN_SET('Alter Routine', Proc_priv), 'ALTER ROUTINE', NULL)),
    ' ON PROCEDURE `', REPLACE(Db,'`','``'), '`.`', Routine_name, '` TO ', QUOTE(User), '@', QUOTE(Host),
    IF(FIND_IN_SET('Grant', Proc_priv), ' WITH GRANT OPTION', ''), ';')
FROM mysql.procs_priv
WHERE Db=DATABASE() AND Routine_type='PROCEDURE'
  AND Routine_name IN ('sp_temporal_scope','sp_temporal_changes','sp_temporal_as_of')
  AND (FIND_IN_SET('Execute', Proc_priv) OR FIND_IN_SET('Alter Routine', Proc_priv));
SQL
)
install_sql database/02_programmability/036_lending.sql
install_sql database/02_programmability/036_repayment_form.sql
echo "Updating temporal reads on $db"
{
    cat <<'SQL'
DROP PROCEDURE sp_temporal_changes;
DROP PROCEDURE sp_temporal_as_of;
DROP PROCEDURE sp_temporal_scope;
DROP VIEW v_temporal_changes;
SQL
    cat database/02_programmability/052_temporal_reads.sql
    # QUOTE() escapes account names for a session that accepts backslash escapes.
    if [[ -n $reader_grants ]]; then
        printf "SET SESSION sql_mode='';\n%s\n" "$reader_grants"
    fi
} | "${client[@]}"
install_sql database/02_programmability/060_delegated_identity.sql
fi
install_sql database/02_programmability/037_delinquency.sql
install_sql database/02_programmability/037_oversight_notes.sql
install_sql database/02_programmability/037_operational_reports.sql
install_sql database/05_validation/010_object_validation.sql
echo 'Upgrade complete. Apply scoped runtime grants before restarting callers.'
