-- Also apply entitlements_console_grants.sql for the private lending runtime account.
-- Run after installing the full lending schema. Adjust database and account if needed.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_post_repayment TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_borrower_loans TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_audit_trail_page TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_evaluate_delinquency TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_append_note TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_oversight_notes TO 'console_operator'@'localhost';
