-- Privately provision a separate maintenance account and use the target ODS name.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_set_repayment_amount_format TO 'repayment_form_admin'@'localhost';
