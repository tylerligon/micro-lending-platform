-- Privately provision a separate maintenance account and use the target ODS name.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_set_repayment_amount_format TO 'repayment_form_admin'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegation_begin TO 'repayment_form_admin'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegation_end TO 'repayment_form_admin'@'localhost';
