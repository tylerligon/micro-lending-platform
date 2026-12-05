-- Private Lending intake and assessment accounts. Replace schema and login names
-- for the deployment. Browser users have no MySQL credentials.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_borrower_workspace TO 'borrower_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_save_profile TO 'borrower_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_create_loan_request TO 'borrower_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_update_loan_request TO 'borrower_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_prepare_submission TO 'borrower_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_submit_request TO 'borrower_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_borrower_resume_assessment TO 'borrower_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegated_save_draft_with_purpose_preset TO 'borrower_gateway'@'localhost';

GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_prepare_assessment TO 'assessment_worker'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_assess_request TO 'assessment_worker'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_abort_assessment_cipher TO 'assessment_worker'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_pending_assessment_requests TO 'assessment_worker'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegation_begin TO 'borrower_gateway'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_delegation_end TO 'borrower_gateway'@'localhost';
