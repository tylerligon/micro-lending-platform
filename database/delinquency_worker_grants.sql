-- Provision this technical account privately. Adjust schema/account for deployment.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_due_delinquency_loans TO 'delinquency_worker'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_run_due_delinquency TO 'delinquency_worker'@'localhost';
