-- Persistent request-page revisions and index, retained across the financial dashboard upgrade.
CREATE TABLE DashboardSubmissionDay (
    DayUTC DATE PRIMARY KEY,
    Revision BIGINT UNSIGNED NOT NULL
) ENGINE = InnoDB;

CREATE INDEX ix_dashboard_submitted ON LoanRequest (SubmittedAt, RequestID);
