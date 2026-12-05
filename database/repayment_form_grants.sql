-- The console reads scoped metadata. A separately provisioned operator changes
-- its format through a procedure that requires the application's Administrator permission.
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_list_repayment_loans TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_read_repayment_form TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_set_repayment_amount_format TO 'repayment_form_admin'@'localhost';
