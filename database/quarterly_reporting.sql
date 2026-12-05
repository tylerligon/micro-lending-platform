-- Install once on the same MySQL server as the ODS. Refuse an existing schema.
CREATE DATABASE micro_lending_reporting CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
USE micro_lending_reporting;

CREATE TABLE QuarterlyPublication (
    singleton TINYINT PRIMARY KEY CHECK (singleton = 1),
    batch_id CHAR(36),
    source_cutoff DATETIME(6),
    CHECK ((batch_id IS NULL) = (source_cutoff IS NULL))
) ENGINE = InnoDB;
INSERT INTO QuarterlyPublication VALUES (1, NULL, NULL);

CREATE TABLE QuarterlyTotals (
    quarter CHAR(7) PRIMARY KEY,
    activated_count BIGINT UNSIGNED NOT NULL,
    funded_principal_cents DECIMAL(38,0) NOT NULL CHECK (funded_principal_cents >= 0),
    repaid_principal_cents DECIMAL(38,0) NOT NULL CHECK (repaid_principal_cents >= 0)
) ENGINE = InnoDB;

-- A single SELECT reads the three measures and their publication in one read view.
CREATE SQL SECURITY DEFINER VIEW PublishedQuarterly AS
SELECT t.quarter, t.activated_count, t.funded_principal_cents, t.repaid_principal_cents,
       p.batch_id, p.source_cutoff
FROM QuarterlyTotals AS t
CROSS JOIN QuarterlyPublication AS p
WHERE p.singleton = 1 AND p.batch_id IS NOT NULL;

-- Publication capture starts here. This section can also be installed once on a populated store.
CREATE TABLE PublicationChange (
    change_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    recorded_at TIMESTAMP(6) NOT NULL,
    technical_account VARCHAR(288) NOT NULL,
    batch_id CHAR(36) NOT NULL,
    source_table ENUM('QuarterlyTotals','QuarterlyPublication') NOT NULL,
    operation ENUM('INSERT','DELETE','UPDATE') NOT NULL,
    record_key VARCHAR(7) NOT NULL,
    prior_batch_id CHAR(36),
    source_cutoff DATETIME(6),
    INDEX ix_publication_change_batch (batch_id)
) ENGINE=InnoDB;

DELIMITER //
CREATE TRIGGER trg_publish_quarter_insert AFTER INSERT ON QuarterlyTotals FOR EACH ROW
BEGIN
    INSERT INTO PublicationChange (recorded_at,technical_account,batch_id,source_table,operation,record_key)
    VALUES (SYSDATE(6),USER(),BIN_TO_UUID(UUID_TO_BIN(@ml_publication_batch)),'QuarterlyTotals','INSERT',NEW.quarter);
END //
CREATE TRIGGER trg_publish_quarter_delete AFTER DELETE ON QuarterlyTotals FOR EACH ROW
BEGIN
    INSERT INTO PublicationChange (recorded_at,technical_account,batch_id,source_table,operation,record_key)
    VALUES (SYSDATE(6),USER(),BIN_TO_UUID(UUID_TO_BIN(@ml_publication_batch)),'QuarterlyTotals','DELETE',OLD.quarter);
END //
CREATE TRIGGER trg_publish_checkpoint AFTER UPDATE ON QuarterlyPublication FOR EACH ROW
BEGIN
    IF NOT (NEW.batch_id <=> @ml_publication_batch) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Publication batch context mismatch';
    END IF;
    INSERT INTO PublicationChange
        (recorded_at,technical_account,batch_id,source_table,operation,record_key,prior_batch_id,source_cutoff)
    VALUES (SYSDATE(6),USER(),BIN_TO_UUID(UUID_TO_BIN(NEW.batch_id)),'QuarterlyPublication','UPDATE',
            NEW.singleton,OLD.batch_id,NEW.source_cutoff);
END //
DELIMITER ;
