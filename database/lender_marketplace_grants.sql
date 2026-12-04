-- Apply to the private LENDING_CREDIT_MYSQL_USER. Adjust the schema and login.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_marketplace_candidates TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_marketplace_eligible TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_marketplace_receipts TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_marketplace_options TO 'console_operator'@'localhost';
