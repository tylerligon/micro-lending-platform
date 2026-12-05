-- Create the dedicated local gateway account privately before applying this grant.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_post_repayment TO 'repay_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_post_repayment_form TO 'repay_gateway'@'localhost';

GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegation_begin TO 'repay_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegation_end TO 'repay_gateway'@'localhost';
