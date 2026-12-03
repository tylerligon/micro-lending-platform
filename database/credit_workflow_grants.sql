-- Private Lending runtime. Apply after 036_credit_workflow.sql and console grants.
-- Adjust the schema and account to match your deployment.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_prepare_credit TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_calculate_credit TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_finish_credit TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_cancel_request TO 'console_operator'@'localhost';
