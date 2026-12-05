-- Install after lending, temporal capture, and the permission catalogue.
-- Provision distinct local accounts and random keys separately. No runtime table grants.
CREATE TABLE DelegationSigner (
    TechnicalAccount VARCHAR(288) COLLATE utf8mb4_0900_bin PRIMARY KEY,
    SigningKey VARBINARY(32) NOT NULL CHECK (OCTET_LENGTH(SigningKey)=32)
) ENGINE=InnoDB;

-- Rollback cannot restore a consumed challenge. Restart clears unfinished calls.
CREATE TABLE DelegationCheckout (
    ConnectionID BIGINT UNSIGNED PRIMARY KEY,
    TechnicalAccount VARCHAR(288) COLLATE utf8mb4_0900_bin NOT NULL,
    Challenge BINARY(32),
    ExpiresAt DATETIME(6) NOT NULL,
    ActorUserID BIGINT UNSIGNED,
    ContextID BINARY(16)
) ENGINE=MEMORY;

CREATE TABLE DelegationPhase (
    ConnectionID BIGINT UNSIGNED PRIMARY KEY,
    ThreadID BIGINT UNSIGNED NOT NULL,
    TransactionEvent BIGINT UNSIGNED NOT NULL,
    TechnicalAccount VARCHAR(288) COLLATE utf8mb4_0900_bin NOT NULL,
    ActorUserID BIGINT UNSIGNED NOT NULL,
    ContextID BINARY(16) NOT NULL,
    NextCall VARCHAR(32) COLLATE utf8mb4_0900_bin NOT NULL,
    StateDigest BINARY(32) NOT NULL,
    ExpiresAt DATETIME(6) NOT NULL
) ENGINE=MEMORY;

CREATE TABLE DelegationAsset (
    PermissionCode VARCHAR(40) COLLATE utf8mb4_0900_bin NOT NULL,
    Asset VARCHAR(64) NOT NULL,
    Operation VARCHAR(40) NOT NULL,
    PRIMARY KEY (PermissionCode, Asset, Operation),
    FOREIGN KEY (PermissionCode) REFERENCES Permission(PermissionCode)
) ENGINE=InnoDB;

INSERT INTO DelegationAsset VALUES
    ('permission.manage','RolePermission','read role assets'),
    ('permission.manage','RolePermission','configure permission'),
    ('permission.manage','Role','configure role'),
    ('permission.manage','RequestWorkflowTransition','configure transition'),
    ('role.assign','UserRole','assign or revoke role'),
    ('user.create','User','create user'),
    ('account.status','User','change account status'),
    ('profile.edit','BorrowerProfile','save profile'),
    ('request.create','LoanRequest','create draft'),
    ('request.edit','LoanRequest','edit draft'),
    ('request.submit','LoanRequest','submit request'),
    ('request.submit','RequestEvaluation','resume assessment'),
    ('request.cancel','LoanRequest','cancel request'),
    ('request.cancel','FundingCommitment','release commitments'),
    ('request.read','LoanRequest','read request'),
    ('loan.read','Loan','read loan'),
    ('request.review','RequestEvaluation','review request'),
    ('request.review','LoanRequest','open funding or reject request'),
    ('funding.commit','FundingCommitment','commit funding'),
    ('funding.commit','Loan','activate fully funded loan'),
    ('funding.commit','Installment','create installment schedule'),
    ('repayment.post','Repayment','post repayment'),
    ('repayment.post','RepaymentAllocation','allocate repayment'),
    ('repayment.post','Loan','refresh condition or settle loan'),
    ('loan.evaluate','Loan','evaluate delinquency'),
    ('note.append','OversightNote','append note or correction'),
    ('note.read','OversightNote','read notes');

CREATE TABLE DelegationActivity (
    ActivityID BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    OccurredAt DATETIME(6) NOT NULL,
    Operation ENUM('role.assets','permission.matrix','workflow.read','delegation.prune') NOT NULL,
    TechnicalAccount VARCHAR(288) COLLATE utf8mb4_0900_bin NOT NULL,
    ActorUserID BIGINT UNSIGNED,
    ContextID BINARY(16) NOT NULL,
    RoleFilter VARCHAR(16),
    ExpiredCheckouts INT UNSIGNED,
    CHECK ((Operation='delegation.prune' AND ActorUserID IS NULL AND ExpiredCheckouts IS NOT NULL)
        OR (Operation<>'delegation.prune' AND ActorUserID IS NOT NULL AND ExpiredCheckouts IS NULL))
) ENGINE=InnoDB;

DELIMITER //
CREATE PROCEDURE sp_delegation_begin()
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Challenge BINARY(32) DEFAULT (RANDOM_BYTES(32));
    IF NOT EXISTS(SELECT 1 FROM DelegationSigner WHERE TechnicalAccount=BINARY USER()) THEN
        CALL sp_delegation_end();
        SET @@session.timestamp=DEFAULT,@@session.time_zone='+00:00';
        CALL sp_record_failure(NULL,'DelegationBegin','NOT_AUTHENTICATED',UUID_TO_BIN(UUID()),FALSE);
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Delegation denied';
    END IF;
    REPLACE INTO DelegationCheckout (ConnectionID,TechnicalAccount,Challenge,ExpiresAt)
    VALUES (CONNECTION_ID(),USER(),v_Challenge,fn_temporal_utc()+INTERVAL 30 SECOND);
    SELECT HEX(v_Challenge) AS Challenge;
END //

CREATE FUNCTION fn_delegation_mac(p_Key BINARY(32), p_Message VARBINARY(2048))
RETURNS BINARY(32) DETERMINISTIC NO SQL SQL SECURITY INVOKER
BEGIN
    -- RFC 2104, fixed 32-byte keys and SHA-256's 64-byte block.
    DECLARE v_Block BINARY(64) DEFAULT (CAST(p_Key AS BINARY(64)));
    RETURN UNHEX(SHA2(CONCAT(v_Block ^ REPEAT(X'5C',64),
                 UNHEX(SHA2(CONCAT(v_Block ^ REPEAT(X'36',64),p_Message),256))),256));
END //

CREATE FUNCTION fn_delegation_field(p_Value LONGBLOB)
RETURNS VARCHAR(64) CHARACTER SET ascii DETERMINISTIC NO SQL SQL SECURITY INVOKER
RETURN COALESCE(UPPER(SHA2(p_Value,256)),'-') //

CREATE FUNCTION fn_delegation_actor(p_Context BINARY(16))
RETURNS BIGINT UNSIGNED NOT DETERMINISTIC READS SQL DATA SQL SECURITY DEFINER
RETURN (SELECT ActorUserID FROM DelegationCheckout
        WHERE ConnectionID=CONNECTION_ID() AND TechnicalAccount=BINARY USER()
          AND ContextID=p_Context AND Challenge IS NULL) //

CREATE FUNCTION fn_delegation_transaction() RETURNS BIGINT UNSIGNED
NOT DETERMINISTIC READS SQL DATA SQL SECURITY DEFINER
RETURN (SELECT EVENT_ID FROM performance_schema.events_transactions_current
        WHERE THREAD_ID=PS_CURRENT_THREAD_ID() AND STATE='ACTIVE') //

CREATE PROCEDURE sp_delegation_verify(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255), IN p_Binding VARBINARY(1024), IN p_Phased BOOLEAN)
SQL SECURITY INVOKER
BEGIN
    DECLARE v_Challenge,v_Key,v_Expected BINARY(32);
    SET @ml_signed_in_user=NULL,@ml_context=NULL;
    SET @@session.timestamp=DEFAULT,@@session.time_zone='+00:00';
    -- Caller-owned transactions cannot enclose commands that open their own transaction.
    IF NOT p_Phased THEN
        SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    END IF;
    IF @@autocommit<>1 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Delegation denied'; END IF;
    SELECT c.Challenge,s.SigningKey INTO v_Challenge,v_Key
        FROM DelegationCheckout c JOIN DelegationSigner s USING(TechnicalAccount)
        WHERE c.ConnectionID=CONNECTION_ID() AND c.TechnicalAccount=BINARY USER();
    SET v_Expected=fn_delegation_mac(v_Key,CONCAT(HEX(v_Challenge),'|',p_User,'|',HEX(p_Context),'|',p_Binding));
    IF v_Challenge IS NULL OR p_User IS NULL OR p_User=0 OR p_Context IS NULL
       OR OCTET_LENGTH(p_Context)<>16 OR p_Proof IS NULL OR OCTET_LENGTH(p_Proof)<>32
       OR v_Expected IS NULL OR NOT (SHA2(v_Expected,256) <=> SHA2(p_Proof,256)) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Delegation denied';
    END IF;
    UPDATE DelegationCheckout SET Challenge=NULL,ActorUserID=p_User,ContextID=p_Context
    WHERE ConnectionID=CONNECTION_ID() AND TechnicalAccount=BINARY USER() AND Challenge=v_Challenge
      AND ExpiresAt>fn_temporal_utc();
    IF ROW_COUNT()<>1 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Delegation denied'; END IF;
    SET @ml_context=p_Context,@ml_signed_in_user=fn_delegation_actor(p_Context);
END //

CREATE PROCEDURE sp_delegation_clear()
SQL SECURITY INVOKER
BEGIN
    DELETE FROM DelegationCheckout WHERE ConnectionID=CONNECTION_ID() AND TechnicalAccount=BINARY USER();
    SET @ml_signed_in_user=NULL,@ml_context=NULL;
END //

CREATE PROCEDURE sp_delegation_end()
SQL SECURITY DEFINER
BEGIN
    ROLLBACK;
    DELETE FROM DelegationPhase WHERE ConnectionID=CONNECTION_ID() AND TechnicalAccount=BINARY USER();
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegation_failed(IN p_Action VARCHAR(64), IN p_Context VARBINARY(255), IN p_Number INT,
    IN p_Message TEXT, IN p_Verified BOOLEAN)
SQL SECURITY INVOKER
BEGIN
    DECLARE v_Actor BIGINT UNSIGNED DEFAULT (IF(p_Verified,fn_delegation_actor(p_Context),NULL));
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Delegation failure audit unavailable';
    CALL sp_delegation_end();
    IF v_Actor IS NULL THEN
        CALL sp_record_failure(NULL,p_Action,'NOT_AUTHENTICATED',UUID_TO_BIN(UUID()),FALSE);
    ELSE
        CALL sp_record_failure(v_Actor,p_Action,CASE
            WHEN p_Number=1213 THEN 'DB_DEADLOCK' WHEN p_Number=1205 THEN 'DB_LOCK_TIMEOUT'
            WHEN p_Number<>1644 THEN 'DB_ERROR' WHEN p_Message LIKE '%audit%failure%' THEN 'INTEGRITY_FAILURE'
            WHEN p_Message LIKE '%Permission%' THEN 'ROLE_REQUIRED'
            WHEN p_Message='Loan unavailable: unknown target' THEN 'UNKNOWN_TARGET'
            WHEN p_Message='Loan unavailable: owner required' THEN 'OWNER_REQUIRED'
            ELSE 'INVALID_INPUT' END,
            p_Context,p_Number<>1644 OR p_Message LIKE '%audit%failure%');
    END IF;
END //

CREATE PROCEDURE sp_delegation_save_phase(IN p_Next VARCHAR(32), IN p_Digest BINARY(32))
SQL SECURITY INVOKER
BEGIN
    DECLARE v_Transaction BIGINT UNSIGNED DEFAULT (fn_delegation_transaction());
    IF v_Transaction IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Delegation transaction instrumentation unavailable';
    END IF;
    REPLACE INTO DelegationPhase VALUES (CONNECTION_ID(),PS_CURRENT_THREAD_ID(),v_Transaction,USER(),
        @ml_signed_in_user,@ml_context,p_Next,p_Digest,fn_temporal_utc()+INTERVAL 30 SECOND);
END //

CREATE PROCEDURE sp_delegation_require_phase(IN p_Next VARCHAR(32), IN p_Digest BINARY(32))
SQL SECURITY INVOKER
BEGIN
    DELETE FROM DelegationPhase WHERE ConnectionID=CONNECTION_ID() AND ThreadID=PS_CURRENT_THREAD_ID()
      AND TechnicalAccount=BINARY USER() AND ActorUserID=@ml_signed_in_user AND ContextID=@ml_context
      AND NextCall=BINARY p_Next AND StateDigest=p_Digest AND TransactionEvent=fn_delegation_transaction()
      AND ExpiresAt>fn_temporal_utc();
    IF ROW_COUNT()<>1 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Delegation phase denied';
    END IF;
END //

-- The unsigned ingress path is limited to failures without human attribution.
CREATE PROCEDURE sp_anonymous_failure(IN p_Action VARCHAR(64), IN p_Reason VARCHAR(40),
    IN p_Failed BOOLEAN, IN p_Context BINARY(16))
SQL SECURITY DEFINER
BEGIN
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    SET @ml_signed_in_user=NULL,@@session.timestamp=DEFAULT,@@session.time_zone='+00:00';
    CALL sp_record_failure(NULL,p_Action,p_Reason,p_Context,p_Failed);
END //

CREATE PROCEDURE sp_prune_delegations()
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Now DATETIME(6) DEFAULT (fn_temporal_utc());
    DECLARE v_Expired INT UNSIGNED;
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    DELETE c FROM DelegationCheckout c LEFT JOIN performance_schema.threads t
        ON t.PROCESSLIST_ID=c.ConnectionID
    WHERE c.ExpiresAt<=v_Now AND (c.Challenge IS NOT NULL OR t.THREAD_ID IS NULL);
    SET v_Expired=ROW_COUNT();
    DELETE FROM DelegationPhase WHERE ExpiresAt<=v_Now;
    INSERT INTO DelegationActivity (OccurredAt,Operation,TechnicalAccount,ContextID,ExpiredCheckouts)
    VALUES (v_Now,'delegation.prune',USER(),UUID_TO_BIN(UUID()),v_Expired+ROW_COUNT());
END //

CREATE FUNCTION fn_delegation_submit_request_state() RETURNS BINARY(32)
NOT DETERMINISTIC NO SQL SQL SECURITY INVOKER
RETURN UNHEX(SHA2(CONCAT_WS('|',
    fn_delegation_field(@ml_submit_user), fn_delegation_field(@ml_submit_request),
    fn_delegation_field(@ml_submit_context), fn_delegation_field(@ml_submit_profile_version),
    fn_delegation_field(@ml_submit_request_version), fn_delegation_field(@ml_submit_income_digest),
    fn_delegation_field(@ml_submit_obligations_digest), fn_delegation_field(@ml_submit_time),
    fn_delegation_field(@ml_submit_burden), fn_delegation_field(@ml_submit_no_delinquency)),256)) //

CREATE FUNCTION fn_delegation_calculate_credit_state() RETURNS BINARY(32)
NOT DETERMINISTIC NO SQL SQL SECURITY INVOKER
RETURN UNHEX(SHA2(CONCAT_WS('|',
    fn_delegation_field(@ml_credit_request), fn_delegation_field(@ml_credit_actor),
    fn_delegation_field(@ml_credit_role), fn_delegation_field(@ml_credit_action),
    fn_delegation_field(@ml_credit_state), fn_delegation_field(@ml_credit_next),
    fn_delegation_field(@ml_credit_reason), fn_delegation_field(@ml_credit_reference),
    fn_delegation_field(@ml_credit_amount), fn_delegation_field(@ml_credit_pending),
    fn_delegation_field(@ml_credit_term), fn_delegation_field(@ml_credit_principal),
    fn_delegation_field(@ml_credit_time), fn_delegation_field(@ml_credit_context),
    fn_delegation_field(@ml_credit_burden), fn_delegation_field(@ml_credit_clear)),256)) //

CREATE FUNCTION fn_delegation_finish_credit_state() RETURNS BINARY(32)
NOT DETERMINISTIC NO SQL SQL SECURITY INVOKER
RETURN UNHEX(SHA2(CONCAT(HEX(fn_delegation_calculate_credit_state()),'|',
    fn_delegation_field(@ml_credit_affordable)),256)) //

CREATE PROCEDURE sp_delegated_append_note(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Request BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED, IN p_Text TEXT, IN p_Corrects BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('append_note',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','append_note',fn_delegation_field(p_Request),fn_delegation_field(p_Loan),fn_delegation_field(p_Text),fn_delegation_field(p_Corrects)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_append_note(p_Request,p_Loan,p_Text,p_Corrects);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_borrower_resume_assessment(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Request BIGINT UNSIGNED, IN p_Version BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('borrower_resume_assessment',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','borrower_resume_assessment',fn_delegation_field(p_Request),fn_delegation_field(p_Version)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_borrower_resume_assessment(p_Request,p_Version);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_borrower_workspace(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Request BIGINT UNSIGNED, IN p_Before BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('borrower_workspace',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','borrower_workspace',fn_delegation_field(p_Request),fn_delegation_field(p_Before)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_borrower_workspace(p_Request,p_Before);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_calculate_credit(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Income TEXT, IN p_Obligations TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('calculate_credit',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','calculate_credit',fn_delegation_field(p_Income),fn_delegation_field(p_Obligations)),TRUE);
    SET v_Verified=TRUE;
    CALL sp_delegation_require_phase('calculate_credit',fn_delegation_calculate_credit_state());
    CALL sp_calculate_credit(p_Income,p_Obligations);
    CALL sp_delegation_save_phase('finish_credit',fn_delegation_finish_credit_state());
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_cancel_request(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Request BIGINT UNSIGNED, IN p_Version BIGINT UNSIGNED, IN p_Reason TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('cancel_request',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','cancel_request',fn_delegation_field(p_Request),fn_delegation_field(p_Version),fn_delegation_field(p_Reason)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_cancel_request(p_Request,p_Version,p_Reason);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_configure_permission(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Role VARCHAR(16), IN p_Permission VARCHAR(40), IN p_Scope VARCHAR(16), IN p_Version BIGINT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('configure_permission',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','configure_permission',fn_delegation_field(p_Role),fn_delegation_field(p_Permission),fn_delegation_field(p_Scope),fn_delegation_field(p_Version)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_configure_permission(@ml_signed_in_user,p_Role,p_Permission,p_Scope,p_Version);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_configure_role(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Code VARCHAR(16), IN p_Class VARCHAR(16), IN p_Description VARCHAR(255), IN p_Active BOOLEAN, IN p_Version BIGINT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('configure_role',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','configure_role',fn_delegation_field(p_Code),fn_delegation_field(p_Class),fn_delegation_field(p_Description),fn_delegation_field(p_Active),fn_delegation_field(p_Version)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_configure_role(@ml_signed_in_user,p_Code,p_Class,p_Description,p_Active,p_Version);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_create_loan_request(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Purpose TEXT, IN p_Principal TEXT, IN p_InstallmentCount INT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('create_loan_request',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','create_loan_request',fn_delegation_field(p_Purpose),fn_delegation_field(p_Principal),fn_delegation_field(p_InstallmentCount)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_create_loan_request(@ml_signed_in_user,p_Purpose,p_Principal,p_InstallmentCount);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_create_user(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_LoginName TEXT, IN p_DisplayName TEXT, IN p_PublicAlias TEXT, IN p_EmailCipher BLOB, IN p_PasswordHash TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('create_user',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','create_user',fn_delegation_field(p_LoginName),fn_delegation_field(p_DisplayName),fn_delegation_field(p_PublicAlias),fn_delegation_field(p_EmailCipher),fn_delegation_field(p_PasswordHash)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_create_user(@ml_signed_in_user,p_LoginName,p_DisplayName,p_PublicAlias,p_EmailCipher,p_PasswordHash);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_evaluate_delinquency(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Loan BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('evaluate_delinquency',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','evaluate_delinquency',fn_delegation_field(p_Loan)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_evaluate_delinquency(p_Loan);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_finish_credit(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_BurdenCipher BLOB)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('finish_credit',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','finish_credit',fn_delegation_field(p_BurdenCipher)),TRUE);
    SET v_Verified=TRUE;
    CALL sp_delegation_require_phase('finish_credit',fn_delegation_finish_credit_state());
    CALL sp_finish_credit(p_BurdenCipher);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_permission_matrix(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255))
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Role VARCHAR(16);
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('permission_matrix',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        'permission_matrix',FALSE);
    SET v_Verified=TRUE;
    START TRANSACTION;
    CALL sp_require_permission(@ml_signed_in_user,NULL,'permission.manage',NULL,v_Role);
    INSERT INTO DelegationActivity (OccurredAt,Operation,TechnicalAccount,ActorUserID,ContextID,RoleFilter)
    VALUES (fn_temporal_utc(),'permission.matrix',USER(),@ml_signed_in_user,p_Context,NULL);
    SELECT r.RoleCode,r.RoleClass,r.Description,r.IsActive,r.RowVersion,p.PermissionCode,rp.ScopeCode,
        CASE r.RoleClass WHEN 'Borrower' THEN p.BorrowerScope WHEN 'Lender' THEN p.LenderScope
            WHEN 'Administrator' THEN p.AdministratorScope ELSE p.AuditorScope END AS SupportedScope
    FROM `Role` r CROSS JOIN Permission p LEFT JOIN RolePermission rp
      ON rp.RoleCode=r.RoleCode AND rp.PermissionCode=p.PermissionCode
    ORDER BY r.RoleCode,p.PermissionCode;
    COMMIT;
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_post_repayment(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Loan BIGINT UNSIGNED, IN p_Amount TEXT, IN p_Reference TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('post_repayment',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','post_repayment',fn_delegation_field(p_Loan),fn_delegation_field(p_Amount),fn_delegation_field(p_Reference)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_post_repayment(@ml_signed_in_user,NULL,p_Loan,p_Amount,p_Reference);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_prepare_credit(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Action VARCHAR(32), IN p_Request BIGINT UNSIGNED, IN p_Version BIGINT UNSIGNED, IN p_Reason TEXT, IN p_Amount TEXT, IN p_Reference TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('prepare_credit',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','prepare_credit',fn_delegation_field(p_Action),fn_delegation_field(p_Request),fn_delegation_field(p_Version),fn_delegation_field(p_Reason),fn_delegation_field(p_Amount),fn_delegation_field(p_Reference)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_prepare_credit(p_Action,p_Request,p_Version,p_Reason,p_Amount,p_Reference);
    IF @ml_credit_request IS NOT NULL THEN
        CALL sp_delegation_save_phase('calculate_credit',fn_delegation_calculate_credit_state());
    END IF;
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_prepare_submission(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_RequestID BIGINT UNSIGNED, IN p_ExpectedVersion BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('prepare_submission',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','prepare_submission',fn_delegation_field(p_RequestID),fn_delegation_field(p_ExpectedVersion)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_prepare_submission(@ml_signed_in_user,p_RequestID,p_ExpectedVersion);
    CALL sp_delegation_save_phase('submit_request',fn_delegation_submit_request_state());
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_record_failure(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Action VARCHAR(64), IN p_Reason VARCHAR(40), IN p_Failed BOOLEAN)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('record_failure',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','record_failure',fn_delegation_field(p_Action),fn_delegation_field(p_Reason),fn_delegation_field(p_Failed)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_record_failure(@ml_signed_in_user,p_Action,p_Reason,p_Context,p_Failed);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_role_assets(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Filter VARCHAR(16))
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Role VARCHAR(16);
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('role_assets',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','role_assets',fn_delegation_field(p_Filter)),FALSE);
    SET v_Verified=TRUE;
    START TRANSACTION;
    CALL sp_require_permission(@ml_signed_in_user,NULL,'permission.manage',NULL,v_Role);
    INSERT INTO DelegationActivity (OccurredAt,Operation,TechnicalAccount,ActorUserID,ContextID,RoleFilter)
    VALUES (fn_temporal_utc(),'role.assets',USER(),@ml_signed_in_user,p_Context,p_Filter);
    SELECT rp.RoleCode,rp.PermissionCode,a.Asset,a.Operation,rp.ScopeCode
    FROM RolePermission rp JOIN DelegationAsset a USING(PermissionCode)
    JOIN `Role` r USING(RoleCode)
    WHERE (p_Filter IS NULL OR rp.RoleCode=BINARY p_Filter) AND r.IsActive=1
      AND (a.Asset NOT IN ('AuditEvent','v_temporal_fields') OR
        (r.RoleClass IN ('Administrator','Auditor') AND rp.ScopeCode='ALL'
         AND EXISTS (SELECT 1 FROM RolePermission paired WHERE paired.RoleCode=rp.RoleCode
            AND paired.PermissionCode=IF(rp.PermissionCode='request.read','loan.read','request.read')
            AND paired.ScopeCode='ALL')))
    ORDER BY rp.RoleCode,rp.PermissionCode,a.Asset,a.Operation;
    COMMIT;
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_save_profile(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_ExpectedVersion BIGINT UNSIGNED, IN p_Income TEXT, IN p_Obligations TEXT, IN p_IncomeCipher BLOB, IN p_ObligationsCipher BLOB)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('save_profile',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','save_profile',fn_delegation_field(p_ExpectedVersion),fn_delegation_field(p_Income),fn_delegation_field(p_Obligations),fn_delegation_field(p_IncomeCipher),fn_delegation_field(p_ObligationsCipher)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_save_profile(@ml_signed_in_user,p_ExpectedVersion,p_Income,p_Obligations,p_IncomeCipher,p_ObligationsCipher);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_set_account_status(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_UserID BIGINT UNSIGNED, IN p_ExpectedVersion BIGINT UNSIGNED, IN p_Status TEXT, IN p_Reason TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('set_account_status',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','set_account_status',fn_delegation_field(p_UserID),fn_delegation_field(p_ExpectedVersion),fn_delegation_field(p_Status),fn_delegation_field(p_Reason)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_set_account_status(@ml_signed_in_user,p_UserID,p_ExpectedVersion,p_Status,p_Reason);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_set_request_transition(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_Action VARCHAR(32), IN p_FromState VARCHAR(20), IN p_Enabled BOOLEAN, IN p_ExpectedVersion BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('set_request_transition',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','set_request_transition',fn_delegation_field(p_Action),fn_delegation_field(p_FromState),fn_delegation_field(p_Enabled),fn_delegation_field(p_ExpectedVersion)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_set_request_transition(@ml_signed_in_user,p_Action,p_FromState,p_Enabled,p_ExpectedVersion);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_set_role(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_UserID BIGINT UNSIGNED, IN p_RoleCode TEXT, IN p_Grant BOOLEAN)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('set_role',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','set_role',fn_delegation_field(p_UserID),fn_delegation_field(p_RoleCode),fn_delegation_field(p_Grant)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_set_role(@ml_signed_in_user,p_UserID,p_RoleCode,p_Grant);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_submit_request(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_RequestID BIGINT UNSIGNED, IN p_SubmissionContext BLOB, IN p_Income TEXT, IN p_Obligations TEXT, IN p_SubmittedIncomeCipher BLOB, IN p_SubmittedObligationsCipher BLOB, IN p_PlatformBurdenCipher BLOB)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('submit_request',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','submit_request',fn_delegation_field(p_RequestID),fn_delegation_field(p_SubmissionContext),fn_delegation_field(p_Income),fn_delegation_field(p_Obligations),fn_delegation_field(p_SubmittedIncomeCipher),fn_delegation_field(p_SubmittedObligationsCipher),fn_delegation_field(p_PlatformBurdenCipher)),TRUE);
    SET v_Verified=TRUE;
    CALL sp_delegation_require_phase('submit_request',fn_delegation_submit_request_state());
    CALL sp_submit_request(@ml_signed_in_user,p_RequestID,p_SubmissionContext,p_Income,p_Obligations,p_SubmittedIncomeCipher,p_SubmittedObligationsCipher,p_PlatformBurdenCipher);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_update_loan_request(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255),
    IN p_RequestID BIGINT UNSIGNED, IN p_ExpectedVersion BIGINT UNSIGNED, IN p_Purpose TEXT, IN p_Principal TEXT, IN p_InstallmentCount INT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('update_loan_request',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','update_loan_request',fn_delegation_field(p_RequestID),fn_delegation_field(p_ExpectedVersion),fn_delegation_field(p_Purpose),fn_delegation_field(p_Principal),fn_delegation_field(p_InstallmentCount)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_update_loan_request(@ml_signed_in_user,p_RequestID,p_ExpectedVersion,p_Purpose,p_Principal,p_InstallmentCount);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_workflow_policy(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255))
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Role VARCHAR(16);
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('workflow_policy',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        'workflow_policy',FALSE);
    SET v_Verified=TRUE;
    START TRANSACTION;
    CALL sp_require_permission(@ml_signed_in_user,NULL,'permission.manage',NULL,v_Role);
    INSERT INTO DelegationActivity (OccurredAt,Operation,TechnicalAccount,ActorUserID,ContextID,RoleFilter)
    VALUES (fn_temporal_utc(),'workflow.read',USER(),@ml_signed_in_user,p_Context,NULL);
    SELECT t.ActionCode,t.FromState,t.ToState,a.PermissionCode,a.SuccessEventType,t.IsEnabled,t.RowVersion
    FROM RequestWorkflowTransition t JOIN RequestWorkflowAction a USING(ActionCode)
    ORDER BY t.ActionCode,t.FromState;
    COMMIT;
    CALL sp_delegation_clear();
END //

CREATE TRIGGER trg_delegated_BorrowerProfile_history BEFORE INSERT ON BorrowerProfileHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //

CREATE TRIGGER trg_delegated_LoanRequest_history BEFORE INSERT ON LoanRequestHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //

CREATE TRIGGER trg_delegated_RequestEvaluation_history BEFORE INSERT ON RequestEvaluationHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //

CREATE TRIGGER trg_delegated_FundingCommitment_history BEFORE INSERT ON FundingCommitmentHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //

CREATE TRIGGER trg_delegated_Loan_history BEFORE INSERT ON LoanHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //

CREATE TRIGGER trg_delegated_Installment_history BEFORE INSERT ON InstallmentHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //

CREATE TRIGGER trg_delegated_Repayment_history BEFORE INSERT ON RepaymentHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //

CREATE TRIGGER trg_delegated_RepaymentAllocation_history BEFORE INSERT ON RepaymentAllocationHistory FOR EACH ROW
    SET NEW.VerifiedUserID=fn_delegation_actor(NEW.CorrelationID) //
CREATE PROCEDURE sp_delegated_save_draft_with_purpose_preset(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255), IN p_Request BIGINT UNSIGNED, IN p_Version BIGINT UNSIGNED, IN p_Preset TEXT, IN p_Purpose TEXT, IN p_Principal TEXT, IN p_InstallmentCount INT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('save_draft_with_purpose_preset',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','save_draft_with_purpose_preset',fn_delegation_field(p_Request),fn_delegation_field(p_Version),fn_delegation_field(p_Preset),fn_delegation_field(p_Purpose),fn_delegation_field(p_Principal),fn_delegation_field(p_InstallmentCount)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_save_draft_with_purpose_preset(@ml_signed_in_user,p_Request,p_Version,p_Preset,p_Purpose,p_Principal,p_InstallmentCount);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_set_repayment_amount_format(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255), IN p_Role VARCHAR(16), IN p_Digits INT, IN p_Revision BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('set_repayment_amount_format',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','set_repayment_amount_format',fn_delegation_field(p_Role),fn_delegation_field(p_Digits),fn_delegation_field(p_Revision)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_set_repayment_amount_format(@ml_signed_in_user,p_Role,p_Digits,p_Revision);
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE sp_delegated_post_repayment_form(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255), IN p_Loan BIGINT UNSIGNED, IN p_Amount TEXT, IN p_Reference TEXT, IN p_Revision BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('post_repayment_form',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT_WS('|','post_repayment_form',fn_delegation_field(p_Loan),fn_delegation_field(p_Amount),fn_delegation_field(p_Reference),fn_delegation_field(p_Revision)),FALSE);
    SET v_Verified=TRUE;
    CALL sp_repayment_form_terms(p_Loan,p_Reference,p_Amount,p_Revision);
    CALL sp_post_repayment(@ml_signed_in_user,NULL,p_Loan,p_Amount,p_Reference);
    CALL sp_delegation_clear();
END //

DELIMITER ;
