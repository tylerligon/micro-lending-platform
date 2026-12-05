-- Run as build administrator AFTER creating a dedicated local MySQL account using
-- a private credential prompt. Replace console_operator with that account name.
-- Do not grant helper execution or direct business/audit-table writes.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_require_permission TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_configure_role TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_configure_permission TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_set_role TO 'console_operator'@'localhost';
-- The console is a trusted operator gateway. Its MySQL credentials must remain local.
-- Stored procedures execute as the installer; review that definer before deployment.

GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_auth_lookup TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_session_user TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_record_failure TO 'console_operator'@'localhost';

-- Workflow policy metadata is non-private; mutation is audited and version-checked.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_set_request_transition TO 'console_operator'@'localhost';

-- Only scoped dashboard reads. Private routines and lending tables stay closed.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_dashboard_summary TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_dashboard_requests TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_dashboard_financial_page TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegation_begin TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegation_end TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_role_assets TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_permission_matrix TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_workflow_policy TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_anonymous_failure TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_create_user TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_set_account_status TO 'console_operator'@'localhost';
