-- Final ODS counts exclude the separate reporting database and build registry.
-- A temporary table keeps these assertions out of the installed object counts.
CREATE TEMPORARY TABLE integrated_ods_census AS SELECT
    (SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE') AS table_count,
    (SELECT COUNT(*) FROM information_schema.COLUMNS c JOIN information_schema.TABLES t USING(TABLE_SCHEMA,TABLE_NAME)
     WHERE c.TABLE_SCHEMA=DATABASE() AND t.TABLE_TYPE='BASE TABLE') AS column_count,
    (SELECT COUNT(*) FROM information_schema.REFERENTIAL_CONSTRAINTS WHERE CONSTRAINT_SCHEMA=DATABASE()) AS foreign_key_count,
    (SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS WHERE CONSTRAINT_SCHEMA=DATABASE() AND CONSTRAINT_TYPE='CHECK') AS check_count,
    (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_TYPE='PROCEDURE') AS procedure_count,
    (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_TYPE='FUNCTION') AS function_count,
    (SELECT COUNT(*) FROM information_schema.VIEWS WHERE TABLE_SCHEMA=DATABASE()) AS view_count,
    (SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE()) AS trigger_count;
SELECT * FROM integrated_ods_census;
CREATE TEMPORARY TABLE census_check (
    matches_expected BOOLEAN NOT NULL CHECK (matches_expected = 1)
);
INSERT INTO census_check SELECT
    (table_count,column_count,foreign_key_count,check_count,procedure_count,function_count,view_count,trigger_count)
    = (42,351,37,71,125,13,8,117)
FROM integrated_ods_census;
DROP TEMPORARY TABLE census_check, integrated_ods_census;

SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' ORDER BY TABLE_NAME;

SELECT TABLE_NAME, COLUMN_NAME, COLLATION_NAME FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND ((TABLE_NAME = 'User' AND COLUMN_NAME IN ('LoginName', 'AccountStatus'))
       OR (TABLE_NAME IN ('Role', 'UserRole') AND COLUMN_NAME = 'RoleCode'))
ORDER BY TABLE_NAME, COLUMN_NAME;
