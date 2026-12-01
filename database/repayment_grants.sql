-- Create the dedicated local gateway account privately before applying this grant.
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_post_repayment TO 'repay_gateway'@'localhost';

