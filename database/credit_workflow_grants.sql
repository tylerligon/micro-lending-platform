-- Private Lending runtime. Apply after 036_credit_workflow.sql and console grants.
-- Adjust the schema and account to match your deployment.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_prepare_credit TO 'credit_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_calculate_credit TO 'credit_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_finish_credit TO 'credit_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_cancel_request TO 'credit_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegation_begin TO 'credit_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegation_end TO 'credit_gateway'@'localhost';
