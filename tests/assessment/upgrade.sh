#!/usr/bin/env bash
set -euo pipefail
mysql=/usr/local/mysql/bin/mysql
db=micro_lending_assessment_upgrade_test
"$mysql" --login-path=cs437 -e "CREATE DATABASE $db CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
while IFS= read -r path; do
 case "$path" in
 ''|'#'*|database/00_create_database.sql) continue ;;
 esac
 git show "f2b85ac:$path" | "$mysql" --login-path=cs437 "$db" >/dev/null
done < <(git show f2b85ac:database/manifest.txt)
"$mysql" --login-path=cs437 "$db" <<'SQL' >/dev/null
INSERT INTO `User`(UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash) VALUES(1,'upgrade_admin','Admin','upgrade_admin',X'01','fixture-only');
INSERT INTO UserRole(UserID,RoleCode) VALUES(1,'Administrator');
CALL sp_create_user(1,'upgrade_borrower','Borrower','upgrade_borrower',X'01','fixture-only');
CALL sp_set_role(1,2,'Borrower',1);
CALL sp_save_profile(2,NULL,'300','100',X'01',X'02');
CALL sp_create_loan_request(2,'Upgrade preservation','600',3);
CALL sp_prepare_submission(2,1,0);
CALL sp_submit_request(2,1,@ml_submit_context,'300','100',X'11',X'12',X'13');
SQL
before=$("$mysql" --login-path=cs437 "$db" -N -e 'SELECT COUNT(*) FROM LoanRequest; SELECT COUNT(*) FROM RequestEvaluation; SELECT COUNT(*) FROM AuditEvent; SELECT COUNT(*) FROM RequestEvaluationHistory;')
MYSQL_DATABASE="$db" bash build/upgrade_assessment.sh >/dev/null
after=$("$mysql" --login-path=cs437 "$db" -N -e 'SELECT COUNT(*) FROM LoanRequest; SELECT COUNT(*) FROM RequestEvaluation; SELECT COUNT(*) FROM AuditEvent; SELECT COUNT(*) FROM RequestEvaluationHistory;')
[[ "$before" == "$after" ]]
if MYSQL_DATABASE="$db" bash build/upgrade_assessment.sh >/dev/null 2>&1; then
 echo 'Repeated upgrade unexpectedly succeeded'; exit 1
fi
"$mysql" --login-path=cs437 -e "DROP DATABASE $db"
echo 'Populated f2b85ac upgrade preserved request/evaluation/audit/history counts; repeat refused'
