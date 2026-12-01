-- Dedicated evaluator instance only. Refuse any pre-existing schema with this name.
CREATE DATABASE build_admin CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
USE build_admin;

CREATE TABLE BuildRun (
    BuildRunID BINARY(16) PRIMARY KEY,
    RequestedTag VARCHAR(100) NOT NULL,
    ResolvedCommit VARCHAR(64) NOT NULL,
    TargetSchema VARCHAR(64) NOT NULL,
    StartedAt DATETIME(6) NOT NULL,
    FinishedAt DATETIME(6),
    Outcome VARCHAR(12) NOT NULL CHECK (Outcome IN ('running', 'passed', 'failed')),
    EnvironmentManifest JSON NOT NULL
) ENGINE=InnoDB;

CREATE TABLE BuildStep (
    BuildRunID BINARY(16) NOT NULL,
    StepNumber SMALLINT UNSIGNED NOT NULL CHECK (StepNumber > 0),
    ScriptPath VARCHAR(255) NOT NULL,
    ScriptSHA256 BINARY(32),
    StartedAt DATETIME(6) NOT NULL,
    FinishedAt DATETIME(6) NOT NULL,
    Outcome VARCHAR(12) NOT NULL CHECK (Outcome IN ('passed', 'failed')),
    SafeError TEXT,
    PRIMARY KEY (BuildRunID, StepNumber),
    UNIQUE (BuildRunID, ScriptPath),
    FOREIGN KEY (BuildRunID) REFERENCES BuildRun (BuildRunID)
) ENGINE=InnoDB;

CREATE TABLE StoreVersion (
    BuildRunID BINARY(16) NOT NULL,
    StoreName VARCHAR(64) NOT NULL,
    EngineVersion VARCHAR(64) NOT NULL,
    ReleaseCommit VARCHAR(64) NOT NULL,
    VerifiedAt DATETIME(6) NOT NULL,
    PRIMARY KEY (BuildRunID, StoreName),
    FOREIGN KEY (BuildRunID) REFERENCES BuildRun (BuildRunID)
) ENGINE=InnoDB;
