-- One observed definition transition per release run. Filter for a passed BuildRun
-- when selecting verified versions. The installer owns write access to this schema.
CREATE TABLE IF NOT EXISTS build_admin.BuildObjectVersion (
    BuildRunID BINARY(16) NOT NULL,
    StoreName VARCHAR(64) COLLATE utf8mb4_0900_bin NOT NULL,
    ObjectSchema VARCHAR(64) COLLATE utf8mb4_0900_bin NOT NULL,
    ObjectKind VARCHAR(16) COLLATE utf8mb4_0900_bin NOT NULL,
    ObjectName VARCHAR(64) COLLATE utf8mb4_0900_bin NOT NULL,
    PriorSHA256 BINARY(32),
    DefinitionSHA256 BINARY(32),
    ObservedAt DATETIME(6) NOT NULL,
    PRIMARY KEY (BuildRunID, StoreName, ObjectSchema, ObjectKind, ObjectName),
    FOREIGN KEY (BuildRunID) REFERENCES build_admin.BuildRun (BuildRunID),
    CHECK (PriorSHA256 IS NOT NULL OR DefinitionSHA256 IS NOT NULL)
) ENGINE=InnoDB;
