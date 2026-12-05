-- Optional FR-47 pilot, installed once after temporal capture. No runtime table grants.
CREATE TABLE DelegationSigner (
    TechnicalAccount VARCHAR(288) COLLATE utf8mb4_0900_bin PRIMARY KEY,
    SigningKey VARBINARY(32) NOT NULL CHECK (OCTET_LENGTH(SigningKey)=32)
) ENGINE=InnoDB;

-- MEMORY discards unfinished grants on restart. Changes are deliberately not
-- transactional: rolling back a failed command cannot resurrect a consumed proof.
CREATE TABLE DelegationCheckout (
    ConnectionID BIGINT UNSIGNED PRIMARY KEY,
    TechnicalAccount VARCHAR(288) COLLATE utf8mb4_0900_bin NOT NULL,
    Challenge BINARY(32) NULL,
    ExpiresAt DATETIME(6) NOT NULL,
    VerifiedUserID BIGINT UNSIGNED NULL,
    ContextID BINARY(16) NULL
) ENGINE=MEMORY;

CREATE TABLE DelegationAsset (
    PermissionCode VARCHAR(40) COLLATE utf8mb4_0900_bin NOT NULL,
    Asset VARCHAR(64) NOT NULL,
    Operation VARCHAR(40) NOT NULL,
    PRIMARY KEY (PermissionCode, Asset, Operation),
    FOREIGN KEY (PermissionCode) REFERENCES Permission(PermissionCode)
) ENGINE=InnoDB;
INSERT INTO DelegationAsset VALUES
    ('permission.manage','RolePermission','read role assets'), ('repayment.post','Repayment','post repayment');

-- The existing AuditEvent catalogue covers lending writes and denied attempts.
CREATE TABLE DelegationActivity (
    ActivityID BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    OccurredAt DATETIME(6) NOT NULL,
    Operation ENUM('role.assets','delegation.prune') NOT NULL,
    TechnicalAccount VARCHAR(288) COLLATE utf8mb4_0900_bin NOT NULL,
    ActorUserID BIGINT UNSIGNED NULL,
    ContextID BINARY(16) NOT NULL,
    RoleFilter VARCHAR(16) NULL,
    ExpiredCheckouts INT UNSIGNED NULL,
    CHECK ((Operation='role.assets' AND ActorUserID IS NOT NULL AND RoleFilter IS NOT NULL AND ExpiredCheckouts IS NULL)
        OR (Operation='delegation.prune' AND ActorUserID IS NULL AND RoleFilter IS NULL AND ExpiredCheckouts IS NOT NULL))
) ENGINE=InnoDB;

DELIMITER //
CREATE PROCEDURE sp_delegation_begin()
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Challenge BINARY(32) DEFAULT (RANDOM_BYTES(32));
    IF NOT EXISTS(SELECT 1 FROM DelegationSigner WHERE TechnicalAccount=BINARY USER()) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
    REPLACE INTO DelegationCheckout (ConnectionID,TechnicalAccount,Challenge,ExpiresAt)
    VALUES (CONNECTION_ID(),USER(),v_Challenge,fn_temporal_utc()+INTERVAL 30 SECOND);
    SELECT HEX(v_Challenge) AS Challenge;
END //

CREATE PROCEDURE sp_delegation_end()
SQL SECURITY DEFINER
BEGIN
    DELETE FROM DelegationCheckout WHERE ConnectionID=CONNECTION_ID() AND TechnicalAccount=BINARY USER();
END //

CREATE FUNCTION fn_delegation_mac(p_Key BINARY(32), p_Message VARBINARY(1024))
RETURNS BINARY(32) DETERMINISTIC NO SQL SQL SECURITY INVOKER
BEGIN
    -- RFC 2104, fixed 32-byte keys and SHA-256's 64-byte block.
    DECLARE v_Block BINARY(64) DEFAULT (CAST(p_Key AS BINARY(64)));
    RETURN UNHEX(SHA2(CONCAT(v_Block ^ REPEAT(X'5C',64),
                 UNHEX(SHA2(CONCAT(v_Block ^ REPEAT(X'36',64),p_Message),256))),256));
END //

CREATE PROCEDURE sp_delegation_verify(
    IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255), IN p_Proof VARBINARY(255),
    IN p_Binding VARBINARY(512))
SQL SECURITY INVOKER
BEGIN
    DECLARE v_Challenge, v_Key, v_Expected BINARY(32);
    -- A single session serializes commands. Only the worker may delete expired
    -- challenges concurrently. Recheck expiry and challenge on the final UPDATE.
    SELECT c.Challenge,s.SigningKey INTO v_Challenge,v_Key FROM DelegationCheckout c
        JOIN DelegationSigner s USING(TechnicalAccount)
        WHERE c.ConnectionID=CONNECTION_ID() AND c.TechnicalAccount=BINARY USER();
    SET v_Expected=fn_delegation_mac(v_Key,CONCAT_WS('|',HEX(v_Challenge),CAST(p_User AS CHAR),
                                                   HEX(p_Context),p_Binding));
    IF v_Challenge IS NULL OR p_User IS NULL OR p_Context IS NULL OR OCTET_LENGTH(p_Context)<>16
       OR p_Binding IS NULL OR p_Proof IS NULL OR OCTET_LENGTH(p_Proof)<>32
       OR NOT (SHA2(v_Expected,256) <=> SHA2(p_Proof,256)) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
    UPDATE DelegationCheckout SET Challenge=NULL,VerifiedUserID=p_User,ContextID=p_Context
    WHERE ConnectionID=CONNECTION_ID() AND TechnicalAccount=BINARY USER() AND Challenge=v_Challenge
      AND ExpiresAt>fn_temporal_utc();
    IF ROW_COUNT()<>1 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied'; END IF;
END //

CREATE FUNCTION fn_delegation_actor(p_Context BINARY(16))
RETURNS BIGINT UNSIGNED NOT DETERMINISTIC READS SQL DATA SQL SECURITY DEFINER
RETURN (SELECT VerifiedUserID FROM DelegationCheckout
        WHERE ConnectionID=CONNECTION_ID() AND TechnicalAccount=BINARY USER() AND ContextID=p_Context
        AND Challenge IS NULL) //

CREATE TRIGGER trg_delegated_repayment_history BEFORE INSERT ON RepaymentHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //
CREATE TRIGGER trg_delegated_allocation_history BEFORE INSERT ON RepaymentAllocationHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //
CREATE TRIGGER trg_delegated_loan_history BEFORE INSERT ON LoanHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //

CREATE PROCEDURE sp_delegated_post_repayment(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255), IN p_Loan BIGINT UNSIGNED, IN p_Amount TEXT, IN p_Reference TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Previous LONGBLOB DEFAULT @ml_context;
    DECLARE v_Checking BOOLEAN DEFAULT FALSE;
    DECLARE v_Role VARCHAR(16);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO;
        SET @ml_context=v_Previous;
        CALL sp_delegation_end();
        IF v_Checking AND v_Number=1644 THEN
            CALL sp_record_failure(NULL,'sp_delegated_post_repayment','NOT_AUTHENTICATED',UUID_TO_BIN(UUID()),FALSE);
        END IF;
        RESIGNAL;
    END;
    -- Reject a caller-owned transaction before verification or its failure audit.
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    SET v_Checking=TRUE;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,CONCAT('repayment.post|',
        UPPER(SHA2(CAST(p_Loan AS CHAR),256)),'|',UPPER(SHA2(p_Amount,256)),'|',UPPER(SHA2(p_Reference,256))));
    SET v_Checking=FALSE;
    -- Select an eligible configured role, including named Borrower-class roles.
    -- The financial transaction rechecks this candidate under its policy lock.
    SELECT ur.RoleCode INTO v_Role FROM UserRole ur JOIN `Role` r USING(RoleCode)
    JOIN RolePermission rp USING(RoleCode)
    WHERE ur.UserID=p_User AND ur.ActiveMarker=1 AND r.IsActive=1 AND r.RoleClass='Borrower'
      AND rp.PermissionCode='repayment.post' AND rp.ScopeCode='OWN'
    ORDER BY ur.RoleCode LIMIT 1;
    SET @ml_context=p_Context;
    CALL sp_post_repayment(p_User,v_Role,p_Loan,p_Amount,p_Reference);
    SET @ml_context=v_Previous;
    CALL sp_delegation_end();
END //

CREATE PROCEDURE sp_delegated_role_assets(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255), IN p_Filter VARCHAR(16))
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Role VARCHAR(16);
    DECLARE v_Started BOOLEAN DEFAULT FALSE;
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO;
        IF v_Started THEN ROLLBACK; END IF;
        CALL sp_delegation_end();
        IF v_Started AND v_Number=1644 THEN
            IF v_Verified THEN
                CALL sp_record_failure(p_User,'sp_delegated_role_assets','ROLE_REQUIRED',p_Context,FALSE);
            ELSE
                CALL sp_record_failure(NULL,'sp_delegated_role_assets','NOT_AUTHENTICATED',UUID_TO_BIN(UUID()),FALSE);
            END IF;
        END IF;
        RESIGNAL;
    END;
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SET v_Started=TRUE;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,CONCAT('role.assets|',UPPER(SHA2(p_Filter,256))));
    SET v_Verified=TRUE;
    CALL sp_require_permission(p_User,NULL,'permission.manage',NULL,v_Role);
    INSERT INTO DelegationActivity(OccurredAt,Operation,TechnicalAccount,ActorUserID,ContextID,RoleFilter)
    VALUES(fn_temporal_utc(),'role.assets',USER(),p_User,p_Context,p_Filter);
    SELECT rp.RoleCode,rp.PermissionCode,a.Asset,a.Operation,rp.ScopeCode
    FROM RolePermission rp JOIN DelegationAsset a USING(PermissionCode)
    JOIN `Role` r USING(RoleCode)
    WHERE rp.RoleCode=BINARY p_Filter AND r.IsActive=1 ORDER BY rp.PermissionCode,a.Asset,a.Operation;
    COMMIT;
    CALL sp_delegation_end();
END //

CREATE PROCEDURE sp_prune_delegations()
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Now DATETIME(6) DEFAULT (fn_temporal_utc());
    DECLARE v_Started BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        IF v_Started THEN ROLLBACK; END IF;
        RESIGNAL;
    END;
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SET v_Started=TRUE;
    -- A consumed proof may be inside a live repayment waiting on a row lock.
    -- Its actor must survive until the transaction's temporal triggers finish.
    DELETE c FROM DelegationCheckout c LEFT JOIN performance_schema.threads t
        ON t.PROCESSLIST_ID=c.ConnectionID
    WHERE c.ExpiresAt<=v_Now AND (c.Challenge IS NOT NULL OR t.THREAD_ID IS NULL);
    INSERT INTO DelegationActivity (OccurredAt,Operation,TechnicalAccount,ContextID,ExpiredCheckouts)
        VALUES (v_Now,'delegation.prune',USER(),UUID_TO_BIN(UUID()),ROW_COUNT());
    COMMIT;
END //
DELIMITER ;
