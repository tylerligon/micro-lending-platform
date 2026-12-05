-- Apply as the database operator after delinquency_grants.sql, on the ODS.
-- The server's event_scheduler setting must be ON. Each sweep checks only
-- Active loans whose latest observation predates today's UTC business date.
SET @delinquency_install_zone=@@session.time_zone;
SET SESSION time_zone='+00:00';
CREATE DEFINER='delinquency_worker'@'localhost' EVENT ev_daily_delinquency
 ON SCHEDULE EVERY 15 MINUTE STARTS CURRENT_TIMESTAMP
 DO CALL sp_evaluate_due_delinquency(CURRENT_USER());
SET SESSION time_zone=@delinquency_install_zone;
SET @delinquency_install_zone=NULL;
