-- Offline cutover after borrower intake has installed IndicatorValue. The legacy
-- CHECKs still cover earlier build stages, including the optional historical seed.
-- Match the membership expression, never the independent audit failure-reason check.
SET @status_check = (SELECT tc.CONSTRAINT_NAME
    FROM information_schema.TABLE_CONSTRAINTS tc JOIN information_schema.CHECK_CONSTRAINTS cc
      USING (CONSTRAINT_SCHEMA, CONSTRAINT_NAME)
    WHERE tc.CONSTRAINT_SCHEMA=DATABASE() AND tc.TABLE_NAME='User'
      AND cc.CHECK_CLAUSE LIKE '(`AccountStatus` in (%)%)');
SET @outcome_check = (SELECT tc.CONSTRAINT_NAME
    FROM information_schema.TABLE_CONSTRAINTS tc JOIN information_schema.CHECK_CONSTRAINTS cc
      USING (CONSTRAINT_SCHEMA, CONSTRAINT_NAME)
    WHERE tc.CONSTRAINT_SCHEMA=DATABASE() AND tc.TABLE_NAME='AuditEvent'
      AND cc.CHECK_CLAUSE LIKE '(`Outcome` in (%)%)');
CREATE TEMPORARY TABLE stored_domain_preflight (ready BOOLEAN NOT NULL CHECK (ready=1));
INSERT INTO stored_domain_preflight VALUES (@status_check IS NOT NULL AND @outcome_check IS NOT NULL);

-- Keep published filter values within the persisted audit column width.
ALTER TABLE IndicatorValue ADD CONSTRAINT chk_audit_outcome_width
    CHECK (IndicatorCode <> 'AuditOutcome' OR CHAR_LENGTH(ValueCode) BETWEEN 1 AND 12);

-- Preserve labels and retirement decisions if a deployment pre-published an option.
INSERT INTO IndicatorValue (IndicatorCode, ValueCode, Label, DisplayOrder, IsActive)
SELECT d.domain_code, d.value_code, d.value_code, d.display_order, 1
FROM (SELECT 'AccountStatus' AS domain_code, 'Active' AS value_code, 10 AS display_order
      UNION ALL SELECT 'AccountStatus','Restricted',20
      UNION ALL SELECT 'AccountStatus','Inactive',30
      UNION ALL SELECT 'AuditOutcome','Success',10
      UNION ALL SELECT 'AuditOutcome','Denied',20
      UNION ALL SELECT 'AuditOutcome','Failed',30
      UNION ALL SELECT 'AuditOutcome','Interrupted',40) AS d
WHERE NOT EXISTS (SELECT 1 FROM IndicatorValue i
                  WHERE i.IndicatorCode=d.domain_code AND i.ValueCode=d.value_code);

-- Retired options still describe existing records, including historical seed rows.
INSERT INTO stored_domain_preflight SELECT NOT EXISTS (
    SELECT 1 FROM `User` u WHERE NOT EXISTS (SELECT 1 FROM IndicatorValue i
        WHERE i.IndicatorCode='AccountStatus' AND i.ValueCode=u.AccountStatus))
    AND NOT EXISTS (SELECT 1 FROM AuditEvent e WHERE NOT EXISTS (SELECT 1 FROM IndicatorValue i
        WHERE i.IndicatorCode='AuditOutcome' AND i.ValueCode=e.Outcome));
DROP TEMPORARY TABLE stored_domain_preflight;

DELIMITER //
CREATE TRIGGER trg_account_status_insert BEFORE INSERT ON `User` FOR EACH ROW
BEGIN
    IF NOT EXISTS (SELECT 1 FROM IndicatorValue WHERE IndicatorCode='AccountStatus'
                   AND ValueCode=NEW.AccountStatus AND IsActive=1 FOR SHARE) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Account status option unavailable';
    END IF;
END //
CREATE TRIGGER trg_account_status_option_update BEFORE UPDATE ON `User` FOR EACH ROW
BEGIN
    IF NEW.AccountStatus <> OLD.AccountStatus AND NOT EXISTS (
        SELECT 1 FROM IndicatorValue WHERE IndicatorCode='AccountStatus'
        AND ValueCode=NEW.AccountStatus AND IsActive=1 FOR SHARE) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Account status option unavailable';
    END IF;
END //
CREATE TRIGGER trg_audit_outcome_insert BEFORE INSERT ON AuditEvent FOR EACH ROW
BEGIN
    IF NOT EXISTS (SELECT 1 FROM IndicatorValue WHERE IndicatorCode='AuditOutcome'
                   AND ValueCode=NEW.Outcome AND IsActive=1 FOR SHARE) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Audit outcome option unavailable';
    END IF;
END //
CREATE TRIGGER trg_audit_outcome_update BEFORE UPDATE ON AuditEvent FOR EACH ROW
BEGIN
    IF NEW.Outcome <> OLD.Outcome AND NOT EXISTS (
        SELECT 1 FROM IndicatorValue WHERE IndicatorCode='AuditOutcome'
        AND ValueCode=NEW.Outcome AND IsActive=1 FOR SHARE) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Audit outcome option unavailable';
    END IF;
END //
-- Keep identities available for historical interpretation. Operators may change
-- labels, order, or activity. The control ledger records each such change.
CREATE TRIGGER trg_stored_domain_identity BEFORE UPDATE ON IndicatorValue FOR EACH ROW
BEGIN
    IF OLD.IndicatorCode IN ('AccountStatus','AuditOutcome') AND
       (NEW.IndicatorCode <> OLD.IndicatorCode OR NEW.ValueCode <> OLD.ValueCode) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Retire stored domain codes in place';
    END IF;
END //
CREATE TRIGGER trg_stored_domain_delete BEFORE DELETE ON IndicatorValue FOR EACH ROW
BEGIN
    IF OLD.IndicatorCode IN ('AccountStatus','AuditOutcome') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Retire stored domain codes in place';
    END IF;
END //
DELIMITER ;

-- Never open a write gap: both sets of guards coexist until this point.
SET @ddl=CONCAT('ALTER TABLE `User` DROP CHECK `',REPLACE(@status_check,'`','``'),'`');
PREPARE ddl FROM @ddl;
EXECUTE ddl;
DEALLOCATE PREPARE ddl;
SET @ddl=CONCAT('ALTER TABLE AuditEvent DROP CHECK `',REPLACE(@outcome_check,'`','``'),'`');
PREPARE ddl FROM @ddl;
EXECUTE ddl;
DEALLOCATE PREPARE ddl;
