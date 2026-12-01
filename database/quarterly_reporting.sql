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
