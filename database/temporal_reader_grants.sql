-- Sample for the local fictional upgrade fixture. Provision the two distinct
-- named logins privately first. For another database/user/host, replace the
-- schema and bind each exact USER() string to its actual UserID as installer.
USE micro_lending_midterm_test;
INSERT INTO TemporalReaderBinding (TechnicalAccount, UserID)
VALUES ('ta_admin@localhost',5), ('ta_auditor@localhost',6);

GRANT EXECUTE ON PROCEDURE micro_lending_midterm_test.sp_temporal_changes
    TO 'ta_admin'@'localhost', 'ta_auditor'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_test.sp_temporal_as_of
    TO 'ta_admin'@'localhost', 'ta_auditor'@'localhost';
