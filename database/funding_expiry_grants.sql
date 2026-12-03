-- Provision a separate worker login and adjust the schema and account before applying.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_expire_request TO 'funding_expiry_worker'@'localhost';
