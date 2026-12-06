-- Review, commitments and activation. Install after the existing workflow and money routines.
START TRANSACTION;
INSERT INTO Permission (PermissionCode, LenderScope, AdministratorScope, AllowRestricted)
VALUES ('request.review',NULL,'ALL',0), ('funding.commit','ALL',NULL,0), ('funding.expire',NULL,NULL,0);
INSERT INTO RolePermission (RoleCode,PermissionCode,ScopeCode)
VALUES ('Administrator','request.review','ALL'), ('Lender','funding.commit','ALL');
INSERT INTO RequestWorkflowAction VALUES
 ('ApproveRequest','request.review','ReviewApproved'),
 ('RejectRequest','request.review','ReviewRejected'),
 ('CommitFunding','funding.commit','CommitmentAccepted'),
 ('ActivateFunding','funding.commit','LoanActivated'),
 ('CancelRequest','request.cancel','RequestCancelled'),
 ('ExpireFunding','funding.expire','RequestExpired');
INSERT INTO RequestWorkflowTransition(ActionCode,FromState,ToState) VALUES
 ('ApproveRequest','PendingReview','OpenFunding'), ('RejectRequest','PendingReview','Rejected'),
 ('CommitFunding','OpenFunding','OpenFunding'), ('ActivateFunding','OpenFunding','Funded'),
 ('CancelRequest','Submitted','Cancelled'), ('CancelRequest','PendingReview','Cancelled'),
 ('CancelRequest','OpenFunding','Cancelled'), ('ExpireFunding','OpenFunding','Expired');
COMMIT;

DELIMITER //
CREATE PROCEDURE sp_credit_failure(IN p_Action VARCHAR(32), IN p_Request BIGINT UNSIGNED,
    IN p_Role VARCHAR(16), IN p_Reference TEXT, IN p_Number INT, IN p_Message TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Reason VARCHAR(40);
    DECLARE v_Failed BOOLEAN;
    DECLARE v_Actor BIGINT UNSIGNED;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; SET @ml_audit_failed=1; END;
    SELECT UserID INTO v_Actor FROM `User` WHERE UserID=@ml_signed_in_user;
    SET v_Reason=CASE
        WHEN p_Number=1213 THEN 'DB_DEADLOCK'
        WHEN p_Number=1205 THEN 'DB_LOCK_TIMEOUT'
        WHEN p_Number<>1644 THEN 'DB_ERROR'
        WHEN p_Message LIKE '%integrity failure%' OR p_Message IN ('Incomplete operation receipt','Open funding has no final approval') THEN 'INTEGRITY_FAILURE'
        WHEN p_Message='Permission denied' THEN 'ROLE_REQUIRED'
        WHEN p_Message='Request is unavailable' THEN 'UNKNOWN_TARGET'
        WHEN p_Message='Stale request version' THEN 'STALE_VERSION'
        WHEN p_Message IN ('Workflow transition unavailable','Passing assessment required') THEN 'INVALID_STATE'
        WHEN p_Message='Self funding is forbidden' THEN 'SELF_FUNDING'
        WHEN p_Message IN ('Funding deadline reached','Funding deadline has not arrived') THEN 'DEADLINE_REACHED'
        WHEN p_Message='Funding capacity exceeded' THEN 'CAPACITY_EXCEEDED'
        WHEN p_Message='Borrower account is not active' THEN 'ACCOUNT_RESTRICTED'
        WHEN p_Message='Operation reference conflict' THEN 'OPERATION_CONFLICT'
        ELSE 'INVALID_INPUT' END;
    SET v_Failed=p_Number<>1644 OR v_Reason='INTEGRITY_FAILURE';
    START TRANSACTION;
    INSERT INTO AuditEvent (EventType,Outcome,ActorUserID,ActingRoleCode,ServiceActor,TechnicalAccount,SubjectType,
            SubjectKey,ContextID,AttemptedOperationReference,ReasonCode)
    VALUES (IF(v_Failed,'TransactionFailed','AttemptRejected'),IF(v_Failed,'Failed','Denied'),
        v_Actor,p_Role,IF(p_Action='ExpireFunding','Expiration',NULL),SESSION_USER(),'Attempt',
        CONCAT(IF(p_Action IN ('ApproveRequest','RejectRequest','CommitFunding','CancelRequest','ExpireFunding'),
                  p_Action,'Credit'),'/',
               COALESCE(CAST(p_Request AS CHAR),'none')),fn_action_context(),
        IF(CHAR_LENGTH(p_Reference) BETWEEN 1 AND 64 AND
           NOT REGEXP_LIKE(p_Reference,'[^A-Za-z0-9_-]','c'),p_Reference,NULL),v_Reason);
    COMMIT;
END //

-- The gateway uses a fresh private connection per command. The two savepoints
-- require one uninterrupted transaction across preparation, calculation and finish.
CREATE PROCEDURE sp_prepare_credit(IN p_Action VARCHAR(32), IN p_Request BIGINT UNSIGNED,
    IN p_Version BIGINT UNSIGNED, IN p_Reason TEXT, IN p_Amount TEXT, IN p_Reference TEXT)
SQL SECURITY DEFINER
prepare_credit: BEGIN
    DECLARE v_Actor BIGINT UNSIGNED DEFAULT @ml_signed_in_user;
    DECLARE v_Owner,v_Version,v_Operation,v_OldRequest BIGINT UNSIGNED;
    DECLARE v_State,v_NextState,v_ReceiptAction VARCHAR(20);
    DECLARE v_Role VARCHAR(16);
    DECLARE v_Event VARCHAR(40);
    DECLARE v_OwnerStatus VARCHAR(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
    DECLARE v_Deadline,v_Time DATETIME(6);
    DECLARE v_Amount,v_OldAmount,v_Principal,v_Pending,v_Burden DECIMAL(18,2);
    DECLARE v_Term SMALLINT UNSIGNED;
    DECLARE v_Clear BOOLEAN;
    DECLARE v_Receipt MEDIUMBLOB;
    DECLARE v_Context BINARY(16);
    DECLARE v_Started BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Error INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Error=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        IF v_Started THEN
            ROLLBACK;
            CALL sp_credit_failure(p_Action,p_Request,v_Role,p_Reference,v_Error,v_Message);
        END IF;
        SET @ml_credit_request=NULL;
        RESIGNAL;
    END;

    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SET v_Started=TRUE, @ml_credit_request=NULL;
    SET v_Context=fn_action_context();
    IF v_Actor IS NULL OR p_Action IS NULL OR
       p_Action NOT IN ('ApproveRequest','RejectRequest','CommitFunding') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
    CALL sp_lock_policy();
    SELECT BorrowerID INTO v_Owner FROM LoanRequest WHERE RequestID=p_Request;
    IF v_Owner IS NOT NULL THEN CALL sp_lock_users(v_Actor,v_Owner); END IF;
    CALL sp_require_permission(v_Actor,NULL,
        IF(p_Action='CommitFunding','funding.commit','request.review'),p_Request,v_Role);
    IF v_Owner IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Request is unavailable'; END IF;

    SELECT RequestState,RowVersion,FundingDeadlineAt,Principal,InstallmentCount
      INTO v_State,v_Version,v_Deadline,v_Principal,v_Term
    FROM LoanRequest WHERE RequestID=p_Request FOR UPDATE;
    SELECT AccountStatus INTO v_OwnerStatus FROM `User` WHERE UserID=v_Owner;
    SET v_Time=fn_temporal_utc();

    IF p_Action='CommitFunding' THEN
        IF NOT EXISTS (SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Lender') THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
        END IF;
        IF v_Actor=v_Owner THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Self funding is forbidden'; END IF;
        IF p_Reference IS NULL OR CHAR_LENGTH(p_Reference) NOT BETWEEN 1 AND 64
           OR REGEXP_LIKE(p_Reference,'[^A-Za-z0-9_-]','c') THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid operation reference';
        END IF;
        SET v_Amount=fn_money(p_Amount);
        IF v_Amount<=0 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Positive funding amount required'; END IF;

        SELECT OperationID,ActionCode,ReceiptSnapshot INTO v_Operation,v_ReceiptAction,v_Receipt
        FROM OperationReceipt WHERE CallerUserID=v_Actor AND OperationReference=p_Reference FOR UPDATE;
        IF v_Operation IS NOT NULL THEN
            SELECT RequestID,Amount INTO v_OldRequest,v_OldAmount FROM FundingCommitment
            WHERE OperationID=v_Operation;
            IF v_ReceiptAction<>'CommitFunding' OR NOT (v_OldRequest <=> p_Request)
               OR NOT (v_OldAmount <=> v_Amount) THEN
                SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Operation reference conflict';
            END IF;
            IF v_Receipt IS NULL THEN
                SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Incomplete operation receipt';
            END IF;
            COMMIT;
            SELECT v_Receipt AS ReceiptSnapshot;
            LEAVE prepare_credit;
        END IF;
        IF v_State<>'OpenFunding' OR v_Deadline IS NULL THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Workflow transition unavailable';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM RequestEvaluation WHERE RequestID=p_Request
                AND EvaluationKind='Review' AND Decision='Approve') THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Open funding has no final approval';
        END IF;
        IF v_Time>=v_Deadline THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Funding deadline reached'; END IF;
        IF v_OwnerStatus<>'Active' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Borrower account is not active'; END IF;
        SELECT COALESCE(SUM(Amount),0) INTO v_Pending FROM FundingCommitment
        WHERE RequestID=p_Request AND CommitmentState='Pending';
        IF v_Amount>v_Principal-v_Pending THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Funding capacity exceeded';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM BorrowerFormField WHERE FormCode='fund'
            AND FieldCode='amount' AND FieldType='money' AND v_Amount BETWEEN MinAmount AND MaxAmount) THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Contribution fails current form definition';
        END IF;
        CALL sp_require_request_transition(v_Actor,v_Role,'CommitFunding',p_Request,v_Version,
            v_Role,v_NextState,v_Event);
        IF v_NextState<>'OpenFunding' OR v_Event<>'CommitmentAccepted' THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Credit workflow integrity failure';
        END IF;
        IF v_Pending+v_Amount=v_Principal THEN
            CALL sp_require_request_transition(v_Actor,v_Role,'ActivateFunding',p_Request,v_Version,
                v_Role,v_NextState,v_Event);
            IF v_NextState<>'Funded' OR v_Event<>'LoanActivated' THEN
                SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Credit workflow integrity failure';
            END IF;
        END IF;
    ELSE
        IF NOT EXISTS (SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Administrator') THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
        END IF;
        IF p_Reason IS NULL OR NOT REGEXP_LIKE(p_Reason,'[^[:space:]]') OR CHAR_LENGTH(p_Reason)>1000 THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Review reason must contain 1 to 1000 characters';
        END IF;
        CALL sp_require_request_transition(v_Actor,v_Role,p_Action,p_Request,p_Version,
            v_Role,v_NextState,v_Event);
        IF NOT fn_lending_text_valid('review','reason',p_Reason) THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Review reason fails current form definition';
        END IF;
        IF v_State<>'PendingReview' OR
           (p_Action='ApproveRequest' AND (v_NextState<>'OpenFunding' OR v_Event<>'ReviewApproved')) OR
           (p_Action='RejectRequest' AND (v_NextState<>'Rejected' OR v_Event<>'ReviewRejected')) THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Credit workflow integrity failure';
        END IF;
        IF p_Action='ApproveRequest' AND v_OwnerStatus<>'Active' THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Borrower account is not active';
        END IF;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM RequestEvaluation WHERE RequestID=p_Request
           AND EvaluationKind='Submission' AND Result='Pass') OR
       NOT EXISTS (SELECT 1 FROM LoanRequest WHERE RequestID=p_Request AND PolicyCode='D1') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Passing assessment required';
    END IF;
    CALL sp_submission_exposure(v_Owner,p_Request,v_Time,v_Burden,v_Clear);
    SET @ml_credit_request=p_Request, @ml_credit_actor=v_Actor, @ml_credit_role=v_Role,
        @ml_credit_action=p_Action, @ml_credit_state=v_State, @ml_credit_next=v_NextState,
        @ml_credit_reason=TRIM(p_Reason), @ml_credit_reference=p_Reference,
        @ml_credit_amount=v_Amount, @ml_credit_pending=v_Pending, @ml_credit_term=v_Term,
        @ml_credit_principal=v_Principal, @ml_credit_time=v_Time, @ml_credit_context=v_Context,
        @ml_credit_burden=v_Burden, @ml_credit_clear=v_Clear;
    SAVEPOINT ml_credit_prepared;
    SELECT SubmittedIncomeCipher,SubmittedObligationsCipher,
        LOWER(HEX(v_Context)) AS ContextHex,
        IF(p_Action='CommitFunding','Funding','Review') AS EvaluationKind
    FROM LoanRequest WHERE RequestID=p_Request;
END //

CREATE PROCEDURE sp_calculate_credit(IN p_Income TEXT, IN p_Obligations TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Income,v_Obligations,v_Largest DECIMAL(18,2);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Error INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Error=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        ROLLBACK;
        CALL sp_credit_failure(@ml_credit_action,@ml_credit_request,@ml_credit_role,
            @ml_credit_reference,v_Error,v_Message);
        SET @ml_credit_request=NULL;
        RESIGNAL;
    END;
    IF @ml_credit_request IS NULL OR NOT (@ml_credit_actor <=> @ml_signed_in_user) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Matching prepared credit action required';
    END IF;
    RELEASE SAVEPOINT ml_credit_prepared;
    SET v_Income=fn_money(p_Income), v_Obligations=fn_money(p_Obligations);
    IF v_Income<=0 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid frozen financial inputs'; END IF;
    SET v_Largest=@ml_credit_principal
        - FLOOR(@ml_credit_principal*100/@ml_credit_term)*(@ml_credit_term-1)/100;
    SET @ml_credit_affordable=(v_Largest+@ml_credit_burden+v_Obligations<=v_Income);
    SAVEPOINT ml_credit_calculated;
    SELECT CAST(CAST(@ml_credit_burden AS DECIMAL(18,2)) AS CHAR) AS PlatformBurden;
END //

CREATE PROCEDURE sp_finish_credit(IN p_BurdenCipher BLOB)
SQL SECURITY DEFINER
finish_credit: BEGIN
    DECLARE v_Actor,v_Request,v_Evaluation,v_Operation,v_Commitment,v_Loan,v_Audit BIGINT UNSIGNED;
    DECLARE v_Action VARCHAR(32);
    DECLARE v_Kind VARCHAR(10);
    DECLARE v_Attempt INT UNSIGNED;
    DECLARE v_NoDelinquency,v_Affordable,v_Blocked BOOLEAN;
    DECLARE v_Decision VARCHAR(8);
    DECLARE v_Time,v_Deadline DATETIME(6);
    DECLARE v_Context BINARY(16);
    DECLARE v_PreviousContext BLOB DEFAULT @ml_context;
    DECLARE v_Number,v_Term SMALLINT UNSIGNED;
    DECLARE v_Amount,v_Pending,v_Principal,v_Base DECIMAL(18,2);
    DECLARE v_Response JSON;
    DECLARE v_Receipt MEDIUMBLOB;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Error INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Error=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        ROLLBACK;
        SET @ml_context=v_PreviousContext;
        IF v_Error=1644 AND v_Evaluation IS NOT NULL THEN
            CALL sp_credit_failure(@ml_credit_action,@ml_credit_request,@ml_credit_role,
                @ml_credit_reference,v_Error,'Credit workflow integrity failure');
            SET @ml_credit_request=NULL;
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Credit workflow integrity failure';
        END IF;
        CALL sp_credit_failure(@ml_credit_action,@ml_credit_request,@ml_credit_role,
            @ml_credit_reference,v_Error,v_Message);
        SET @ml_credit_request=NULL;
        RESIGNAL;
    END;

    IF @ml_credit_request IS NULL OR NOT (@ml_credit_actor <=> @ml_signed_in_user) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Matching prepared credit action required';
    END IF;
    RELEASE SAVEPOINT ml_credit_calculated;
    IF p_BurdenCipher IS NULL OR OCTET_LENGTH(p_BurdenCipher) NOT BETWEEN 33 AND 128
       OR LEFT(p_BurdenCipher,3)<>_binary'ML1' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid financial envelope';
    END IF;
    SET v_Actor=@ml_credit_actor, v_Request=@ml_credit_request, v_Action=@ml_credit_action,
        v_Kind=IF(v_Action='CommitFunding','Funding','Review'), v_Time=@ml_credit_time,
        v_Context=@ml_credit_context, @ml_context=v_Context,
        v_Affordable=@ml_credit_affordable, v_NoDelinquency=@ml_credit_clear;
    SET v_Blocked=v_Action<>'RejectRequest' AND NOT (v_Affordable AND v_NoDelinquency);
    SET v_Decision=CASE WHEN v_Blocked THEN NULL
        WHEN v_Action='ApproveRequest' THEN 'Approve' WHEN v_Action='RejectRequest' THEN 'Reject' END;
    SELECT COALESCE(MAX(AttemptNumber),0)+1 INTO v_Attempt
    FROM RequestEvaluation WHERE RequestID=v_Request AND EvaluationKind=v_Kind;
    INSERT INTO RequestEvaluation (RequestID,EvaluationKind,AttemptNumber,EvaluatedAt,PlatformBurdenCipher,
        NoDelinquencyPass,AffordabilityPass,CompletedAt,AdministratorID,Decision,Reason,DecidedAt,ContextID)
    VALUES (v_Request,v_Kind,v_Attempt,v_Time,p_BurdenCipher,v_NoDelinquency,v_Affordable,v_Time,
        IF(v_Kind='Review',v_Actor,NULL),v_Decision,IF(v_Decision IS NOT NULL,@ml_credit_reason,NULL),
        IF(v_Decision IS NOT NULL,v_Time,NULL),v_Context);
    SET v_Evaluation=LAST_INSERT_ID();

    IF v_Blocked THEN
        -- This branch has made no business mutation. Commit just the check and its denial together.
        INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,TechnicalAccount,
            SubjectType,SubjectKey,ContextID,AttemptedOperationReference,ReasonCode)
        VALUES (v_Time,'AttemptRejected','Denied',v_Actor,@ml_credit_role,SESSION_USER(),
            'Attempt',CONCAT(v_Action,'/',v_Request),v_Context,@ml_credit_reference,
            IF(v_NoDelinquency,'AFFORDABILITY_FAIL','DELINQUENCY_PRESENT'));
        COMMIT;
        SET @ml_credit_request=NULL, @ml_context=v_PreviousContext;
        IF v_Kind='Review' THEN
            SELECT CONCAT('409',CHAR(10),JSON_OBJECT('evaluationID',CAST(v_Evaluation AS CHAR),
                'affordabilityPass',v_Affordable,'noDelinquencyPass',v_NoDelinquency)) AS ReceiptSnapshot;
        ELSE
            SELECT CONCAT('409',CHAR(10),JSON_OBJECT()) AS ReceiptSnapshot;
        END IF;
        LEAVE finish_credit;
    END IF;

    IF v_Kind='Review' THEN
        SET v_Deadline=IF(v_Decision='Approve',v_Time+INTERVAL 14 DAY,NULL);
        UPDATE LoanRequest SET RequestState=@ml_credit_next,FundingDeadlineAt=v_Deadline,
            TerminalReason=IF(v_Decision='Reject',@ml_credit_reason,NULL),RowVersion=RowVersion+1
        WHERE RequestID=v_Request;
        INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,TechnicalAccount,
            SubjectType,SubjectKey,ContextID,ReasonCode)
        VALUES (v_Time,IF(v_Decision='Approve','ReviewApproved','ReviewRejected'),'Success',v_Actor,
            @ml_credit_role,SESSION_USER(),'RequestEvaluation',v_Evaluation,v_Context,'ADMIN_DECISION');
        SET v_Audit=LAST_INSERT_ID();
        INSERT INTO AuditChange VALUES (v_Audit,'RequestID',NULL,v_Request),
            (v_Audit,'RequestState',@ml_credit_state,@ml_credit_next),(v_Audit,'Decision',NULL,v_Decision),
            (v_Audit,'DecidedAt',NULL,v_Time);
        IF v_Deadline IS NOT NULL THEN
            INSERT INTO AuditChange VALUES (v_Audit,'FundingDeadlineAt',NULL,v_Deadline);
        END IF;
        SET v_Receipt=CONCAT('200',CHAR(10),JSON_OBJECT('requestID',CAST(v_Request AS CHAR),
            'evaluationID',CAST(v_Evaluation AS CHAR),'state',@ml_credit_next,'deadline',v_Deadline,
            'rowVersion',(SELECT RowVersion FROM LoanRequest WHERE RequestID=v_Request)));
    ELSE
        SET v_Amount=@ml_credit_amount, v_Pending=@ml_credit_pending+v_Amount,
            v_Principal=@ml_credit_principal, v_Term=@ml_credit_term;
        INSERT INTO OperationReceipt(CallerUserID,OperationReference,ActionCode)
        VALUES (v_Actor,@ml_credit_reference,'CommitFunding');
        SET v_Operation=LAST_INSERT_ID();
        INSERT INTO FundingCommitment(RequestID,OperationID,EvaluationID,Amount,CreatedAt)
        VALUES (v_Request,v_Operation,v_Evaluation,v_Amount,v_Time);
        SET v_Commitment=LAST_INSERT_ID();
        INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,TechnicalAccount,
            SubjectType,SubjectKey,ContextID,OperationID)
        VALUES (v_Time,'CommitmentAccepted','Success',v_Actor,@ml_credit_role,SESSION_USER(),
            'FundingCommitment',v_Commitment,v_Context,v_Operation);
        SET v_Audit=LAST_INSERT_ID();
        INSERT INTO AuditChange VALUES (v_Audit,'RequestID',NULL,v_Request),
            (v_Audit,'EvaluationID',NULL,v_Evaluation),(v_Audit,'Amount',NULL,v_Amount),
            (v_Audit,'CommitmentState',NULL,'Pending'),(v_Audit,'PendingTotal',@ml_credit_pending,v_Pending);

        IF @ml_credit_next='Funded' THEN
            INSERT INTO Loan(RequestID,ActivatedAt,LastEvaluatedAt) VALUES (v_Request,v_Time,v_Time);
            SET v_Loan=LAST_INSERT_ID(), v_Number=1, v_Base=FLOOR(v_Principal*100/v_Term)/100;
            WHILE v_Number<=v_Term DO
                INSERT INTO Installment VALUES (v_Loan,v_Number,
                    DATE_ADD(DATE(v_Time), INTERVAL v_Number MONTH),
                    IF(v_Number=v_Term,v_Principal-v_Base*(v_Term-1),v_Base));
                SET v_Number=v_Number+1;
            END WHILE;
            INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ServiceActor,InitiatingUserID,TechnicalAccount,
                SubjectType,SubjectKey,ContextID,OperationID)
            SELECT v_Time,'CommitmentApplied','Success','Activation',v_Actor,SESSION_USER(),
                'FundingCommitment',CommitmentID,v_Context,v_Operation
            FROM FundingCommitment WHERE RequestID=v_Request AND CommitmentState='Pending'
            ORDER BY CommitmentID;
            INSERT INTO AuditChange (AuditEventID,FieldName,OldValue,NewValue)
            SELECT AuditEventID,'CommitmentState','Pending','Applied' FROM AuditEvent
                WHERE ContextID=v_Context AND OperationID=v_Operation AND EventType='CommitmentApplied'
            UNION ALL
            SELECT AuditEventID,'AppliedAt',NULL,v_Time FROM AuditEvent
                WHERE ContextID=v_Context AND OperationID=v_Operation AND EventType='CommitmentApplied'
            UNION ALL
            SELECT AuditEventID,'LoanID',NULL,v_Loan FROM AuditEvent
                WHERE ContextID=v_Context AND OperationID=v_Operation AND EventType='CommitmentApplied';
            UPDATE FundingCommitment SET CommitmentState='Applied',AppliedAt=v_Time
            WHERE RequestID=v_Request AND CommitmentState='Pending';
            UPDATE LoanRequest SET RequestState='Funded',RowVersion=RowVersion+1 WHERE RequestID=v_Request;
            INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ServiceActor,InitiatingUserID,TechnicalAccount,
                SubjectType,SubjectKey,ContextID,OperationID)
            VALUES (v_Time,'LoanActivated','Success','Activation',v_Actor,SESSION_USER(),
                'Loan',v_Loan,v_Context,v_Operation);
            SET v_Audit=LAST_INSERT_ID();
            INSERT INTO AuditChange VALUES (v_Audit,'RequestID',NULL,v_Request),
                (v_Audit,'RequestState','OpenFunding','Funded'),(v_Audit,'LoanState',NULL,'Active'),
                (v_Audit,'ActivatedAt',NULL,v_Time),(v_Audit,'Principal',NULL,v_Principal),
                (v_Audit,'InstallmentCount',NULL,v_Term);
        END IF;

        SET v_Response=JSON_OBJECT('operationID',CAST(v_Operation AS CHAR),'commitmentID',CAST(v_Commitment AS CHAR),
            'requestID',CAST(v_Request AS CHAR),'amount',CAST(v_Amount AS CHAR),
            'commitmentState',IF(v_Loan IS NULL,'Pending','Applied'),
            'pendingTotal',IF(v_Loan IS NULL,CAST(v_Pending AS CHAR),'0.00'),
            'remainingAmount',CAST(v_Principal-v_Pending AS CHAR),'loanID',CAST(v_Loan AS CHAR));
        SET v_Receipt=CONCAT('201',CHAR(10),v_Response);
        UPDATE OperationReceipt SET ReceiptSnapshot=v_Receipt WHERE OperationID=v_Operation;
    END IF;
    COMMIT;
    SET @ml_credit_request=NULL, @ml_context=v_PreviousContext;
    SELECT v_Receipt AS ReceiptSnapshot;
END //
-- Internal routine. The wrappers expose distinct grants for human and worker calls.
CREATE PROCEDURE sp_end_credit_request(IN p_Action VARCHAR(32), IN p_Request BIGINT UNSIGNED,
    IN p_Version BIGINT UNSIGNED, IN p_Reason TEXT)
SQL SECURITY DEFINER
end_credit: BEGIN
    DECLARE v_Actor BIGINT UNSIGNED DEFAULT @ml_signed_in_user;
    DECLARE v_Scheduled BOOLEAN DEFAULT (p_Action='ExpireFundingIfDue');
    DECLARE v_Owner,v_Audit,v_Version BIGINT UNSIGNED;
    DECLARE v_Role VARCHAR(16);
    DECLARE v_State,v_Next VARCHAR(20);
    DECLARE v_Event VARCHAR(40);
    DECLARE v_Reason VARCHAR(1000);
    DECLARE v_ReasonCode VARCHAR(40);
    DECLARE v_Context BINARY(16);
    DECLARE v_Time,v_Deadline DATETIME(6);
    DECLARE v_Releases BIGINT UNSIGNED;
    DECLARE v_Started BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Error INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Error=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        IF v_Started THEN
            ROLLBACK;
            CALL sp_credit_failure(IF(v_Scheduled,'ExpireFunding',p_Action),p_Request,v_Role,NULL,v_Error,v_Message);
        END IF;
        RESIGNAL;
    END;

    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SET v_Started=TRUE, v_Context=fn_action_context();
    CALL sp_lock_policy();
    SELECT BorrowerID INTO v_Owner FROM LoanRequest WHERE RequestID=p_Request;
    IF v_Owner IS NULL AND NOT v_Scheduled THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Request is unavailable';
    END IF;
    IF v_Owner IS NOT NULL THEN
        CALL sp_lock_users(COALESCE(v_Actor,v_Owner),v_Owner);
        SELECT RequestState, FundingDeadlineAt, RowVersion
          INTO v_State,v_Deadline,v_Version
        FROM LoanRequest WHERE RequestID=p_Request FOR UPDATE;
    END IF;
    SET v_Time=fn_temporal_utc();

    IF p_Action='CancelRequest' THEN
        IF v_Actor IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied'; END IF;
        IF p_Reason IS NULL OR NOT REGEXP_LIKE(p_Reason,'[^[:space:]]') OR CHAR_LENGTH(p_Reason)>1000 THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Cancellation reason must contain 1 to 1000 characters';
        END IF;
        CALL sp_require_request_transition(v_Actor,NULL,
            IF(v_State='Draft','CancelDraft',p_Action),p_Request,p_Version,v_Role,v_Next,v_Event);
        IF v_State NOT IN ('Draft','Submitted','PendingReview','OpenFunding')
           OR v_Next<>'Cancelled' OR v_Event<>'RequestCancelled' THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Credit workflow integrity failure';
        END IF;
        IF v_State='OpenFunding' AND (v_Deadline IS NULL OR v_Time>=v_Deadline) THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Funding deadline reached';
        END IF;
        IF NOT fn_lending_text_valid('cancel','reason',p_Reason) THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Cancellation reason fails current form definition';
        END IF;
        SET v_Reason=TRIM(p_Reason), v_ReasonCode=IF(v_Actor=v_Owner,'BORROWER_CANCELLED','ADMIN_DECISION');
    ELSE
        IF v_Actor IS NOT NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied'; END IF;
        SELECT t.ToState,a.SuccessEventType INTO v_Next,v_Event
        FROM RequestWorkflowTransition t JOIN RequestWorkflowAction a USING(ActionCode)
        WHERE t.ActionCode='ExpireFunding' AND t.FromState=v_State AND t.IsEnabled=1
            AND a.PermissionCode='funding.expire';
        -- A cancellation, another worker or a policy change can win after discovery.
        IF v_Scheduled AND (NOT COALESCE(v_State='OpenFunding' AND v_Deadline<=v_Time,FALSE)
            OR v_Next IS NULL) THEN
            COMMIT;
            SELECT FALSE AS Expired,0 AS ReleasedCount;
            LEAVE end_credit;
        END IF;
        IF v_State<>'OpenFunding' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Workflow transition unavailable'; END IF;
        IF v_Deadline IS NULL OR v_Time<v_Deadline THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Funding deadline has not arrived';
        END IF;
        IF v_Next IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Workflow transition unavailable'; END IF;
        IF v_Next<>'Expired' OR v_Event<>'RequestExpired' THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Credit workflow integrity failure';
        END IF;
        SET v_Reason='Funding deadline elapsed', v_ReasonCode='WORKER_EXPIRED';
    END IF;
    IF EXISTS(SELECT 1 FROM Loan WHERE RequestID=p_Request)
       OR EXISTS(SELECT 1 FROM FundingCommitment WHERE RequestID=p_Request AND CommitmentState='Applied')
       OR (v_State='Draft' AND (EXISTS(SELECT 1 FROM FundingCommitment WHERE RequestID=p_Request)
           OR EXISTS(SELECT 1 FROM RequestEvaluation WHERE RequestID=p_Request))) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Credit workflow integrity failure';
    END IF;

    INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ServiceActor,InitiatingUserID,
        TechnicalAccount,SubjectType,SubjectKey,ContextID)
    SELECT v_Time,'CommitmentReleased','Success','Release',v_Actor,SESSION_USER(),
        'FundingCommitment',CommitmentID,v_Context
    FROM FundingCommitment WHERE RequestID=p_Request AND CommitmentState='Pending'
    ORDER BY CommitmentID;
    INSERT INTO AuditChange (AuditEventID,FieldName,OldValue,NewValue)
    SELECT AuditEventID,'CommitmentState','Pending','Released' FROM AuditEvent
        WHERE ContextID=v_Context AND EventType='CommitmentReleased'
    UNION ALL
    SELECT AuditEventID,'ReleasedAt',NULL,v_Time FROM AuditEvent
        WHERE ContextID=v_Context AND EventType='CommitmentReleased';
    UPDATE FundingCommitment SET CommitmentState='Released',ReleasedAt=v_Time
    WHERE RequestID=p_Request AND CommitmentState='Pending';
    SET v_Releases=ROW_COUNT();
    UPDATE LoanRequest SET RequestState=v_Next, TerminalReason=v_Reason, RowVersion=RowVersion+1
    WHERE RequestID=p_Request;
    INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,ServiceActor,
        TechnicalAccount,SubjectType,SubjectKey,ContextID,ReasonCode)
    VALUES (v_Time,v_Event,'Success',v_Actor,v_Role,IF(v_Actor IS NULL,'Expiration',NULL),SESSION_USER(),
        'LoanRequest',p_Request,v_Context,v_ReasonCode);
    SET v_Audit=LAST_INSERT_ID();
    INSERT INTO AuditChange VALUES (v_Audit,'RequestState',v_State,v_Next);
    IF v_Actor IS NULL THEN
        INSERT INTO AuditChange VALUES (v_Audit,'FundingDeadlineAt',v_Deadline,v_Deadline);
    ELSE
        INSERT INTO AuditChange VALUES (v_Audit,'TerminalReason',NULL,NULL);
    END IF;
    COMMIT;
    IF v_Scheduled THEN
        SELECT TRUE AS Expired,v_Releases AS ReleasedCount;
    ELSE
        SELECT p_Request AS RequestID,v_Next AS RequestState,v_Version+1 AS RowVersion,v_Releases AS ReleasedCount;
    END IF;
END //

CREATE PROCEDURE sp_cancel_request(IN p_Request BIGINT UNSIGNED, IN p_Version BIGINT UNSIGNED,
    IN p_Reason TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_PreviousContext BINARY(16) DEFAULT @ml_context;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN SET @ml_context=v_PreviousContext; RESIGNAL; END;
    SET @ml_context=fn_action_context();
    CALL sp_end_credit_request('CancelRequest',p_Request,p_Version,p_Reason);
    SET @ml_context=v_PreviousContext;
END //

CREATE PROCEDURE sp_expire_request(IN p_Request BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_PreviousContext BINARY(16) DEFAULT @ml_context;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN SET @ml_context=v_PreviousContext; RESIGNAL; END;
    SET @ml_signed_in_user=NULL,@ml_context=NULL,@@session.timestamp=DEFAULT,@@session.time_zone='+00:00';
    SET @ml_context=fn_action_context();
    CALL sp_end_credit_request('ExpireFunding',p_Request,NULL,NULL);
    SET @ml_context=v_PreviousContext;
END //
DELIMITER ;
