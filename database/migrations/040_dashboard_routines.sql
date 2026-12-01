-- Offline upgrade from the requests-only dashboard. Keep the stored revisions and index.
-- The canonical daily metrics fragment reinstalls these entry points and triggers.
DROP PROCEDURE sp_dashboard_requests;
DROP PROCEDURE sp_dashboard_summary;
DROP PROCEDURE sp_daily_ods_metrics;
DROP PROCEDURE sp_daily_ods_snapshot;
DROP PROCEDURE sp_require_dashboard_scope;
DROP TRIGGER trg_submission_day_insert;
DROP TRIGGER trg_submission_day_update;

