-- The identity owner provisions this dedicated account privately first.
-- No human RolePermission, generic SELECT, DML or broad EXECUTE is needed.
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_prepare_assessment TO 'assessment_worker'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_assess_request TO 'assessment_worker'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_abort_assessment_cipher TO 'assessment_worker'@'localhost';
