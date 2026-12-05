-- Apply to the existing trusted lending gateway. No base table or view access.
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_rq06_monthly TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_rq07_review_queue TO 'lending_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_rq07_review_inputs TO 'lending_gateway'@'localhost';
