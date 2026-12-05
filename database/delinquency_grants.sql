-- Provision the existing trusted lending gateway and a dedicated scheduler
-- identity before applying. Neither identity needs direct business-table grants.
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_evaluate_delinquency TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_rq04_worklist TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_rq05_delinquency TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_delinquency_loan TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_evaluate_due_delinquency TO 'delinquency_worker'@'localhost';
-- MySQL checks the definer's schema EVENT privilege on each scheduled run.
GRANT EVENT ON micro_lending_dev.* TO 'delinquency_worker'@'localhost';
