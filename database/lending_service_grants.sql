-- Also apply entitlements_console_grants.sql for the private lending runtime account.
-- Run after installing the full lending schema. Adjust database and account if needed.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_borrower_loans TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_audit_trail_page TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_rq08_history TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_evaluate_delinquency TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_append_note TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_oversight_notes TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_rq06_monthly TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_rq03_participation TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_rq04_worklist TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_rq05_delinquency TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_report_loan_detail TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_repayment_form_terms TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_lending_form TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_rq08_history TO 'console_operator'@'localhost';
