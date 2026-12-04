-- Apply to the private LENDING_CREDIT_MYSQL_USER after installing the review queue.
-- Replace the database and login names for the target deployment.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_review_queue_page TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_review_request_detail TO 'console_operator'@'localhost';
