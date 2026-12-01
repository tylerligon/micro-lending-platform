-- The installer creates these four local accounts separately, with private credentials.
-- The two BI accounts represent entitled Administrator and Auditor summary readers.
GRANT SELECT ON micro_lending_dev.QuarterlyActivation TO 'quarterly_extract'@'localhost';
GRANT SELECT ON micro_lending_dev.QuarterlyRepayment TO 'quarterly_extract'@'localhost';
GRANT SELECT ON micro_lending_dev.QuarterlyChange TO 'quarterly_extract'@'localhost';

GRANT SELECT, INSERT, DELETE ON micro_lending_reporting.QuarterlyTotals TO 'quarterly_publish'@'localhost';
GRANT SELECT, UPDATE (batch_id, source_cutoff) ON micro_lending_reporting.QuarterlyPublication TO 'quarterly_publish'@'localhost';

GRANT SELECT ON micro_lending_reporting.PublishedQuarterly TO 'quarterly_admin'@'localhost';
GRANT SELECT ON micro_lending_reporting.PublishedQuarterly TO 'quarterly_auditor'@'localhost';
