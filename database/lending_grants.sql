-- Provision both local accounts privately before applying. Gateway has no table privileges.
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_prepare_lending TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_review_request TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_commit_funding TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_cancel_request TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_rq01_fundable TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_lending_list_check TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_lender_statement TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_lending_own_request TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_record_failure TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_expire_request TO 'lending_expirer'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_record_failure TO 'lending_expirer'@'localhost';
