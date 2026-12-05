-- Install after 035_repayments and the reference/workflow seeds. Trusted gateway
-- owns one READ COMMITTED transaction per command, including all prepare/finish calls.
START TRANSACTION;
INSERT INTO Permission (PermissionCode,AdministratorScope,LenderScope,AllowRestricted) VALUES
 ('request.review','ALL',NULL,0),('funding.commit',NULL,'ALL',0),
 ('funding.list',NULL,'ALL',0),('funding.statement',NULL,'SELF',1);
INSERT INTO RolePermission VALUES ('Administrator','request.review','ALL'),
 ('Lender','funding.commit','ALL'),('Lender','funding.list','ALL'),('Lender','funding.statement','SELF');
INSERT INTO RequestWorkflowAction VALUES ('ApproveRequest','request.review','ReviewApproved'),
 ('RejectRequest','request.review','ReviewRejected'),('CommitFunding','funding.commit','CommitmentAccepted'),
 ('ActivateLoan','funding.commit','LoanActivated'),('CancelRequest','request.cancel','RequestCancelled');
INSERT INTO RequestWorkflowTransition(ActionCode,FromState,ToState) VALUES
 ('ApproveRequest','PendingReview','OpenFunding'),('RejectRequest','PendingReview','Rejected'),
 ('CommitFunding','OpenFunding','OpenFunding'),('ActivateLoan','OpenFunding','Funded'),
 ('CancelRequest','Submitted','Cancelled'),('CancelRequest','PendingReview','Cancelled'),
 ('CancelRequest','OpenFunding','Cancelled');
COMMIT;

DELIMITER //
CREATE FUNCTION fn_lending_now() RETURNS DATETIME(6) NOT DETERMINISTIC NO SQL
BEGIN
 IF @@session.time_zone <> '+00:00' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='UTC session required'; END IF;
 RETURN SYSDATE(6);
END //

CREATE FUNCTION fn_lending_largest(p_Principal DECIMAL(18,2),p_Count INT)
RETURNS DECIMAL(18,2) DETERMINISTIC NO SQL
RETURN p_Principal - (p_Count-1) * (CAST(p_Principal*100 AS UNSIGNED) DIV p_Count) / 100 //

CREATE TRIGGER trg_lending_evaluation_fixed BEFORE UPDATE ON RequestEvaluation FOR EACH ROW
BEGIN
 IF OLD.EvaluationKind IN ('Review','Funding') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable lending evaluation';
 END IF;
END //
CREATE TRIGGER trg_lending_evaluation_delete BEFORE DELETE ON RequestEvaluation FOR EACH ROW
BEGIN
 IF OLD.EvaluationKind IN ('Review','Funding') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable lending evaluation';
 END IF;
END //
CREATE TRIGGER trg_lending_commitment_fixed BEFORE UPDATE ON FundingCommitment FOR EACH ROW
BEGIN
 IF OLD.CommitmentID<>NEW.CommitmentID OR OLD.RequestID<>NEW.RequestID OR OLD.OperationID<>NEW.OperationID
 OR OLD.EvaluationID<>NEW.EvaluationID OR OLD.Amount<>NEW.Amount OR OLD.CreatedAt<>NEW.CreatedAt
 OR OLD.CommitmentState<>'Pending' OR NEW.CommitmentState NOT IN ('Applied','Released') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable commitment or invalid transition';
 END IF;
END //
CREATE TRIGGER trg_lending_commitment_delete BEFORE DELETE ON FundingCommitment FOR EACH ROW
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable commitment' //

CREATE PROCEDURE sp_lending_lock(IN p_Actor BIGINT UNSIGNED, IN p_Request BIGINT UNSIGNED,
 OUT p_Owner BIGINT UNSIGNED, OUT p_State VARCHAR(20), OUT p_Version BIGINT UNSIGNED,
 OUT p_Deadline DATETIME(6))
BEGIN
 CALL sp_lock_policy();
 SELECT BorrowerID INTO p_Owner FROM LoanRequest WHERE RequestID=p_Request;
 IF p_Owner IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='UNKNOWN_TARGET'; END IF;
 CALL sp_lock_users(COALESCE(p_Actor,p_Owner),p_Owner);
 SELECT RequestState,RowVersion,FundingDeadlineAt INTO p_State,p_Version,p_Deadline
 FROM LoanRequest WHERE RequestID=p_Request FOR UPDATE;
END //

-- Validate before releasing private envelopes to the trusted decryptor. On replay,
-- return only the original response. The policy and borrower locks survive this call.
CREATE PROCEDURE sp_prepare_lending(IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16),
 IN p_Request BIGINT UNSIGNED, IN p_Action VARCHAR(32), IN p_Version BIGINT UNSIGNED,
 IN p_Amount TEXT, IN p_Ref TEXT)
prep: BEGIN
 DECLARE v_Owner,v_Version,v_Op BIGINT UNSIGNED;
 DECLARE v_State,v_Next,v_Selected,v_ReceiptAction VARCHAR(20); DECLARE v_Event VARCHAR(40);
 DECLARE v_Deadline,v_Time DATETIME(6); DECLARE v_Snapshot MEDIUMBLOB;
 DECLARE v_Amount,v_Remaining,v_Burden DECIMAL(18,2); DECLARE v_Current BOOLEAN;
 SET @lend_prepared=NULL;
 IF p_Actor IS NULL OR p_Role IS NULL OR p_Action IS NULL OR
    BINARY p_Action NOT IN ('CommitFunding','ApproveRequest','RejectRequest') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT';
 END IF;
 CALL sp_lock_policy();
 IF p_Action='CommitFunding' THEN
  IF p_Ref IS NULL OR CHAR_LENGTH(p_Ref) NOT BETWEEN 1 AND 64 OR REGEXP_LIKE(p_Ref,'[^a-zA-Z0-9_-]','c')
   THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT'; END IF;
  SET v_Amount=fn_money(p_Amount);
  IF v_Amount<=0 OR REGEXP_LIKE(p_Amount,'[^0-9.]','c') THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT'; END IF;
  SELECT OperationID,ActionCode,ReceiptSnapshot INTO v_Op,v_ReceiptAction,v_Snapshot FROM OperationReceipt
    WHERE CallerUserID=p_Actor AND OperationReference=p_Ref;
  IF v_Op IS NOT NULL THEN
   CALL sp_require_permission(p_Actor,p_Role,'funding.commit',NULL,v_Selected);
   IF v_ReceiptAction<>'CommitFunding' OR NOT EXISTS (SELECT 1 FROM FundingCommitment WHERE RequestID=p_Request AND OperationID=v_Op AND Amount=v_Amount)
    THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='OPERATION_CONFLICT'; END IF;
   IF v_Snapshot IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INTEGRITY_FAILURE'; END IF;
   SELECT v_Snapshot AS ReceiptSnapshot;
   LEAVE prep;
  END IF;
 END IF;
 CALL sp_lending_lock(p_Actor,p_Request,v_Owner,v_State,v_Version,v_Deadline);
 CALL sp_require_request_transition(p_Actor,p_Role,p_Action,p_Request,
    IF(p_Action='CommitFunding',v_Version,p_Version),v_Selected,v_Next,v_Event);
 SET v_Time=fn_lending_now();
 IF NOT EXISTS (SELECT 1 FROM RequestEvaluation WHERE RequestID=p_Request AND EvaluationKind='Submission'
  AND Result='Pass') THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_STATE'; END IF;
 IF p_Action<>'RejectRequest' THEN CALL sp_require_role(v_Owner,'Borrower',FALSE); END IF;
 IF p_Action='CommitFunding' THEN
  IF p_Actor=v_Owner THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='SELF_FUNDING'; END IF;
  IF v_Deadline IS NULL OR v_Time>=v_Deadline THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='DEADLINE_REACHED'; END IF;
  IF NOT EXISTS (SELECT 1 FROM RequestEvaluation WHERE RequestID=p_Request AND Decision='Approve'
     AND EvaluationKind='Review' AND Result='Pass') THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_STATE'; END IF;
  SELECT RemainingToFund INTO v_Remaining FROM v_request_funding_progress WHERE RequestID=p_Request;
  IF v_Amount>v_Remaining THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='CAPACITY_EXCEEDED'; END IF;
 END IF;
 CALL sp_submission_exposure(v_Owner,p_Request,v_Time,v_Burden,v_Current);
 SET @lend_prepared=fn_action_context(), @lend_actor=p_Actor, @lend_role=v_Selected, @lend_request=p_Request,
     @lend_action=p_Action,@lend_ref=p_Ref,@lend_amount=v_Amount,@lend_time=v_Time,
     @lend_burden=v_Burden,@lend_current=v_Current,@lend_remaining=v_Remaining,@lend_version=v_Version;
 -- A commit or rollback between prepare and finish invalidates this marker.
 SAVEPOINT lending_prepared;
 SELECT SubmittedIncomeCipher,SubmittedObligationsCipher,v_Burden AS Burden
 FROM LoanRequest WHERE RequestID=p_Request AND PolicyCode='D1';
END //

-- On a failed eligibility check, preserve its sampled facts, roll back the action
-- and record the historical evaluation/denial under newly acquired parent locks.
CREATE PROCEDURE sp_lending_evaluate(IN p_Expected VARCHAR(32), IN p_Income TEXT, IN p_External TEXT,
 IN p_BurdenCipher VARBINARY(128), IN p_ReviewReason TEXT, OUT p_Eval BIGINT UNSIGNED, OUT p_Denied VARCHAR(40))
BEGIN
 DECLARE v_Owner BIGINT UNSIGNED; DECLARE v_Time,v_Deadline DATETIME(6); DECLARE v_Rechecked DECIMAL(18,2); DECLARE v_Current BOOLEAN;
 DECLARE v_State VARCHAR(20); DECLARE v_Version BIGINT UNSIGNED;
 DECLARE v_Kind,v_Decision VARCHAR(16); DECLARE v_Affordable BOOLEAN; DECLARE v_Attempt INT;
 DECLARE v_Income,v_External DECIMAL(18,2);
 IF @lend_prepared IS NULL OR NOT (@lend_prepared <=> @ml_context) OR BINARY @lend_action<>p_Expected
    OR p_BurdenCipher IS NULL OR OCTET_LENGTH(p_BurdenCipher)<32 THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INTEGRITY_FAILURE';
 END IF;
 RELEASE SAVEPOINT lending_prepared;
 SELECT BorrowerID,FundingDeadlineAt INTO v_Owner,v_Deadline FROM LoanRequest WHERE RequestID=@lend_request;
 SET v_Time=fn_lending_now();
 IF p_Expected='CommitFunding' AND v_Time>=v_Deadline THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='DEADLINE_REACHED'; END IF;
 IF DATE(v_Time)<>DATE(@lend_time) THEN
  CALL sp_submission_exposure(v_Owner,@lend_request,v_Time,v_Rechecked,v_Current);
  IF v_Rechecked<>CAST(@lend_burden AS DECIMAL(18,2)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='STALE_VERSION'; END IF;
  SET @lend_current=v_Current;
 END IF;
 SET @lend_time=v_Time;
 SET v_Income=fn_money(p_Income),v_External=fn_money(p_External);
 IF v_Income<=0 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='CIPHER_INVALID'; END IF;
 SELECT fn_lending_largest(Principal,InstallmentCount)+CAST(@lend_burden AS DECIMAL(18,2))+v_External<=v_Income INTO v_Affordable
 FROM LoanRequest WHERE RequestID=@lend_request;
 SET v_Kind=IF(p_Expected='CommitFunding','Funding','Review');
 SET p_Denied=CASE WHEN p_Expected='RejectRequest' THEN NULL WHEN NOT @lend_current THEN 'DELINQUENCY_PRESENT'
                    WHEN NOT v_Affordable THEN 'AFFORDABILITY_FAIL' ELSE NULL END;
 IF v_Kind='Review' THEN
  IF p_ReviewReason IS NULL OR NOT REGEXP_LIKE(p_ReviewReason,'[^[:space:]]') OR CHAR_LENGTH(p_ReviewReason)>1000
    THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT'; END IF;
  IF p_Denied IS NULL THEN SET v_Decision=IF(p_Expected='ApproveRequest','Approve','Reject'); END IF;
 END IF;
 IF p_Denied IS NOT NULL THEN
  -- Session/local values retain the original time, flags, encrypted total and
  -- reviewer through rollback. A competing action may enter before reacquisition.
  ROLLBACK;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  CALL sp_lending_lock(@lend_actor,@lend_request,v_Owner,v_State,v_Version,v_Deadline);
 END IF;
 SELECT COALESCE(MAX(AttemptNumber),0)+1 INTO v_Attempt FROM RequestEvaluation
 WHERE RequestID=@lend_request AND EvaluationKind=v_Kind;
 INSERT INTO RequestEvaluation(RequestID,EvaluationKind,AttemptNumber,EvaluatedAt,PlatformBurdenCipher,
  NoDelinquencyPass,AffordabilityPass,CompletedAt,AdministratorID,Decision,Reason,DecidedAt,ContextID)
 VALUES(@lend_request,v_Kind,v_Attempt,@lend_time,p_BurdenCipher,@lend_current,v_Affordable,@lend_time,
  IF(v_Kind='Review',@lend_actor,NULL),v_Decision,IF(v_Decision IS NULL,NULL,TRIM(p_ReviewReason)),
  IF(v_Decision IS NULL,NULL,@lend_time),@ml_context);
 SET p_Eval=LAST_INSERT_ID(), @lend_prepared=NULL;
 IF p_Denied IS NOT NULL THEN
  INSERT INTO AuditEvent(OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,TechnicalAccount,
   SubjectType,SubjectKey,ContextID,AttemptedOperationReference,ReasonCode)
  VALUES(@lend_time,'AttemptRejected','Denied',@lend_actor,@lend_role,SESSION_USER(),'Attempt',
   CONCAT(p_Expected,'/',@lend_request),@ml_context,@lend_ref,p_Denied);
 END IF;
END //

CREATE PROCEDURE sp_review_request(IN p_Income TEXT, IN p_External TEXT, IN p_BurdenCipher VARBINARY(128), IN p_Reason TEXT)
review: BEGIN
 DECLARE v_Eval,v_Audit BIGINT UNSIGNED; DECLARE v_Denied VARCHAR(40); DECLARE v_State VARCHAR(20);
 DECLARE v_Deadline DATETIME(6);
 IF @lend_action IS NULL OR @lend_action NOT IN ('ApproveRequest','RejectRequest') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_STATE'; END IF;
 CALL sp_lending_evaluate(@lend_action,p_Income,p_External,p_BurdenCipher,p_Reason,v_Eval,v_Denied);
 IF v_Denied IS NOT NULL THEN SELECT v_Denied AS Denied; LEAVE review; END IF;
 SET v_State=IF(@lend_action='ApproveRequest','OpenFunding','Rejected');
 SET v_Deadline=IF(v_State='OpenFunding',DATE_ADD(@lend_time,INTERVAL 14 DAY),NULL);
 UPDATE LoanRequest SET RequestState=v_State,FundingDeadlineAt=v_Deadline,RowVersion=RowVersion+1,
  TerminalReason=IF(v_State='Rejected',TRIM(p_Reason),NULL) WHERE RequestID=@lend_request;
 INSERT INTO AuditEvent(OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,TechnicalAccount,SubjectType,SubjectKey,ContextID,ReasonCode)
 VALUES(@lend_time,IF(v_State='Rejected','ReviewRejected','ReviewApproved'),'Success',@lend_actor,@lend_role,
  SESSION_USER(),'RequestEvaluation',v_Eval,@ml_context,'ADMIN_DECISION');
 SET v_Audit=LAST_INSERT_ID();
 INSERT INTO AuditChange VALUES(v_Audit,'RequestID',NULL,@lend_request),
  (v_Audit,'Decision',NULL,IF(v_State='Rejected','Reject','Approve')),(v_Audit,'DecidedAt',NULL,@lend_time),
  (v_Audit,'RequestState','PendingReview',v_State);
 IF v_Deadline IS NOT NULL THEN INSERT INTO AuditChange VALUES(v_Audit,'FundingDeadlineAt',NULL,v_Deadline); END IF;
 SELECT @lend_request AS RequestID,v_Eval AS EvaluationID,v_State AS RequestState,v_Deadline AS FundingDeadlineAt,
        @lend_version+1 AS RowVersion;
END //

-- All per-pledge events share the parent action context. Apply/release only Pending
-- rows; the immutable-amount guard and exactly one originating Loan protect history.
CREATE PROCEDURE sp_lending_move_pledges(IN p_Request BIGINT UNSIGNED, IN p_Time DATETIME(6),
 IN p_Actor BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED, IN p_Operation BIGINT UNSIGNED)
BEGIN
 DECLARE v_Event VARCHAR(40); DECLARE v_State VARCHAR(8);
 SET v_Event=IF(p_Loan IS NULL,'CommitmentReleased','CommitmentApplied'),v_State=IF(p_Loan IS NULL,'Released','Applied');
 INSERT INTO AuditEvent(OccurredAt,EventType,Outcome,ServiceActor,InitiatingUserID,TechnicalAccount,SubjectType,SubjectKey,ContextID,OperationID)
 SELECT p_Time,v_Event,'Success',IF(p_Loan IS NULL,'Release','Activation'),p_Actor,SESSION_USER(),'FundingCommitment',
        CommitmentID,@ml_context,p_Operation FROM FundingCommitment WHERE RequestID=p_Request AND CommitmentState='Pending';
 INSERT INTO AuditChange SELECT AuditEventID,'CommitmentState','Pending',v_State FROM AuditEvent
  WHERE ContextID=@ml_context AND EventType=v_Event;
 INSERT INTO AuditChange SELECT AuditEventID,IF(p_Loan IS NULL,'ReleasedAt','AppliedAt'),NULL,p_Time
  FROM AuditEvent WHERE ContextID=@ml_context AND EventType=v_Event;
 IF p_Loan IS NOT NULL THEN
  INSERT INTO AuditChange SELECT AuditEventID,'LoanID',NULL,p_Loan FROM AuditEvent WHERE ContextID=@ml_context AND EventType=v_Event;
 END IF;
 UPDATE FundingCommitment SET CommitmentState=v_State,AppliedAt=IF(p_Loan IS NULL,NULL,p_Time),
  ReleasedAt=IF(p_Loan IS NULL,p_Time,NULL) WHERE RequestID=p_Request AND CommitmentState='Pending';
END //

CREATE PROCEDURE sp_commit_funding(IN p_Income TEXT, IN p_External TEXT, IN p_BurdenCipher VARBINARY(128))
fund: BEGIN
 DECLARE v_Eval,v_Op,v_Commit,v_Loan,v_Audit BIGINT UNSIGNED;
 DECLARE v_Denied,v_Event VARCHAR(40); DECLARE v_Role,v_Next VARCHAR(20);
 DECLARE v_Principal,v_Base,v_Remaining DECIMAL(18,2); DECLARE v_Count,v_N INT;
 DECLARE v_Snapshot MEDIUMBLOB;
 IF @lend_prepared IS NULL OR @lend_action<>'CommitFunding' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_STATE'; END IF;
 CALL sp_lending_evaluate('CommitFunding',p_Income,p_External,p_BurdenCipher,NULL,v_Eval,v_Denied);
 IF v_Denied IS NOT NULL THEN SELECT v_Denied AS Denied; LEAVE fund; END IF;
 SELECT Principal,InstallmentCount INTO v_Principal,v_Count FROM LoanRequest WHERE RequestID=@lend_request;
 SET v_Remaining=CAST(@lend_remaining AS DECIMAL(18,2))-CAST(@lend_amount AS DECIMAL(18,2));
 INSERT INTO OperationReceipt(CallerUserID,OperationReference,ActionCode) VALUES(@lend_actor,@lend_ref,'CommitFunding');
 SET v_Op=LAST_INSERT_ID();
 INSERT INTO FundingCommitment(RequestID,OperationID,EvaluationID,Amount,CreatedAt)
 VALUES(@lend_request,v_Op,v_Eval,@lend_amount,@lend_time);
 SET v_Commit=LAST_INSERT_ID();
 INSERT INTO AuditEvent(OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,TechnicalAccount,SubjectType,SubjectKey,ContextID,OperationID)
 VALUES(@lend_time,'CommitmentAccepted','Success',@lend_actor,@lend_role,SESSION_USER(),'FundingCommitment',v_Commit,@ml_context,v_Op);
 SET v_Audit=LAST_INSERT_ID();
 INSERT INTO AuditChange VALUES(v_Audit,'RequestID',NULL,@lend_request),(v_Audit,'Amount',NULL,@lend_amount),
  (v_Audit,'CommitmentState',NULL,'Pending'),(v_Audit,'EvaluationID',NULL,v_Eval),(v_Audit,'PendingTotal',NULL,v_Principal-v_Remaining);
 IF v_Remaining=0 THEN
  CALL sp_require_request_transition(@lend_actor,@lend_role,'ActivateLoan',@lend_request,@lend_version,v_Role,v_Next,v_Event);
  INSERT INTO Loan(RequestID,ActivatedAt,LastEvaluatedAt) VALUES(@lend_request,@lend_time,@lend_time);
  SET v_Loan=LAST_INSERT_ID(),v_N=1,v_Base=(CAST(v_Principal*100 AS UNSIGNED) DIV v_Count)/100;
  WHILE v_N<=v_Count DO
   INSERT INTO Installment(LoanID,InstallmentNumber,DueDate,ScheduledPrincipal)
   VALUES(v_Loan,v_N,DATE_ADD(DATE(@lend_time),INTERVAL v_N MONTH),
          IF(v_N=v_Count,v_Principal-v_Base*(v_Count-1),v_Base));
   SET v_N=v_N+1;
  END WHILE;
  CALL sp_lending_move_pledges(@lend_request,@lend_time,@lend_actor,v_Loan,v_Op);
  UPDATE LoanRequest SET RequestState='Funded',RowVersion=RowVersion+1 WHERE RequestID=@lend_request;
  INSERT INTO AuditEvent(OccurredAt,EventType,Outcome,ServiceActor,InitiatingUserID,TechnicalAccount,SubjectType,SubjectKey,ContextID,OperationID)
  VALUES(@lend_time,'LoanActivated','Success','Activation',@lend_actor,SESSION_USER(),'Loan',v_Loan,@ml_context,v_Op);
  SET v_Audit=LAST_INSERT_ID();
  INSERT INTO AuditChange VALUES(v_Audit,'RequestID',NULL,@lend_request),(v_Audit,'LoanState',NULL,'Active'),
   (v_Audit,'ActivatedAt',NULL,@lend_time),(v_Audit,'InstallmentCount',NULL,v_Count),
   (v_Audit,'Principal',NULL,v_Principal),(v_Audit,'RequestState','OpenFunding','Funded');
 END IF;
 SET v_Snapshot=CONCAT('201',CHAR(10),JSON_OBJECT('operationID',CAST(v_Op AS CHAR),'commitmentID',CAST(v_Commit AS CHAR),
  'requestID',CAST(@lend_request AS CHAR),'amount',CAST(CAST(@lend_amount AS DECIMAL(18,2)) AS CHAR),
  'commitmentState',IF(v_Loan IS NULL,'Pending','Applied'),'pendingTotal',CAST(IF(v_Loan IS NULL,v_Principal-v_Remaining,0.00) AS CHAR),
  'remainingAmount',CAST(v_Remaining AS CHAR),'loanID',CAST(v_Loan AS CHAR)));
 UPDATE OperationReceipt SET ReceiptSnapshot=v_Snapshot WHERE OperationID=v_Op;
 SELECT v_Snapshot AS ReceiptSnapshot;
END //

-- Only sp_expire_request is granted to the worker. Users cannot select an
-- expiry time or invoke the internal actorless branch through cancellation.
CREATE PROCEDURE sp_lending_close(IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_Request BIGINT UNSIGNED,
 IN p_Version BIGINT UNSIGNED, IN p_Reason TEXT, IN p_Expire BOOLEAN)
BEGIN
 DECLARE v_Owner,v_Version,v_Audit BIGINT UNSIGNED; DECLARE v_Released INT;
 DECLARE v_State,v_Selected,v_Next VARCHAR(20); DECLARE v_Event,v_Code VARCHAR(40);
 DECLARE v_Time,v_Deadline DATETIME(6);
 SAVEPOINT lending_close;
 RELEASE SAVEPOINT lending_close;
 CALL sp_lending_lock(p_Actor,p_Request,v_Owner,v_State,v_Version,v_Deadline);
 SET v_Time=fn_lending_now();
 IF p_Expire THEN
  IF v_State<>'OpenFunding' OR v_Deadline IS NULL OR v_Time<v_Deadline THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_STATE'; END IF;
  SET v_Next='Expired',v_Event='RequestExpired',v_Code='WORKER_EXPIRED';
 ELSE
  IF p_Actor IS NULL OR p_Role IS NULL OR p_Reason IS NULL OR CHAR_LENGTH(p_Reason)>1000 OR NOT REGEXP_LIKE(p_Reason,'[^[:space:]]')
   THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT'; END IF;
  CALL sp_require_request_transition(p_Actor,p_Role,IF(v_State='Draft','CancelDraft','CancelRequest'),
    p_Request,p_Version,v_Selected,v_Next,v_Event);
  IF v_State='OpenFunding' AND (v_Deadline IS NULL OR v_Time>=v_Deadline) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='DEADLINE_REACHED'; END IF;
  SET v_Code=IF(EXISTS(SELECT 1 FROM `Role` WHERE RoleCode=v_Selected AND RoleClass='Administrator'),'ADMIN_DECISION','BORROWER_CANCELLED');
 END IF;
 SELECT COUNT(*) INTO v_Released FROM FundingCommitment WHERE RequestID=p_Request AND CommitmentState='Pending';
 CALL sp_lending_move_pledges(p_Request,v_Time,p_Actor,NULL,NULL);
 UPDATE LoanRequest SET RequestState=v_Next,RowVersion=RowVersion+1,TerminalReason=TRIM(p_Reason) WHERE RequestID=p_Request;
 INSERT INTO AuditEvent(OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,ServiceActor,TechnicalAccount,SubjectType,SubjectKey,ContextID,ReasonCode)
 VALUES(v_Time,v_Event,'Success',p_Actor,v_Selected,IF(p_Expire,'Expiration',NULL),SESSION_USER(),'LoanRequest',p_Request,@ml_context,v_Code);
 SET v_Audit=LAST_INSERT_ID();
 INSERT INTO AuditChange VALUES(v_Audit,'RequestState',v_State,v_Next);
 IF p_Expire THEN INSERT INTO AuditChange VALUES(v_Audit,'FundingDeadlineAt',NULL,v_Deadline);
 ELSE INSERT INTO AuditChange VALUES(v_Audit,'TerminalReason',NULL,'[recorded]'); END IF;
 SELECT p_Request AS RequestID,v_Next AS RequestState,v_Released AS ReleasedCount,v_Version+1 AS RowVersion;
END //
CREATE PROCEDURE sp_cancel_request(IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_Request BIGINT UNSIGNED,
 IN p_Version BIGINT UNSIGNED, IN p_Reason TEXT)
 CALL sp_lending_close(p_Actor,p_Role,p_Request,p_Version,p_Reason,FALSE) //
CREATE PROCEDURE sp_expire_request(IN p_Request BIGINT UNSIGNED)
expiry: BEGIN
 DECLARE v_Request BIGINT UNSIGNED DEFAULT p_Request;
 IF v_Request IS NULL THEN
  -- A worker processes one overdue request per transaction in stable order.
  CALL sp_lock_policy();
  SELECT RequestID INTO v_Request FROM LoanRequest WHERE RequestState='OpenFunding' AND FundingDeadlineAt<=fn_lending_now()
   ORDER BY FundingDeadlineAt,RequestID LIMIT 1;
  IF v_Request IS NULL THEN SELECT NULL AS RequestID WHERE FALSE; LEAVE expiry; END IF;
 END IF;
 CALL sp_lending_close(NULL,NULL,v_Request,NULL,'Funding deadline reached',TRUE);
END //

-- The feature gateway holds the existing policy mutex across enumeration and
-- decryption. All supported exposure writers acquire this same mutex first.
CREATE PROCEDURE sp_rq01_fundable(IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16),
 IN p_Min TEXT, IN p_Max TEXT, IN p_Term INT)
BEGIN
 DECLARE v_Role VARCHAR(16); DECLARE v_Min,v_Max DECIMAL(18,2); DECLARE v_Time DATETIME(6);
 IF p_Role IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='ROLE_REQUIRED'; END IF;
 CALL sp_require_permission(p_Actor,p_Role,'funding.list',NULL,v_Role);
 SET v_Min=IF(p_Min IS NULL,0,fn_money(p_Min)),v_Max=IF(p_Max IS NULL,2000,fn_money(p_Max));
 IF v_Max<v_Min OR p_Term NOT IN (3,6) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT'; END IF;
 SET v_Time=fn_lending_now(),@lend_list_time=v_Time,@lend_list_actor=p_Actor,@lend_list_context=@ml_context;
 SELECT q.RequestID,u.PublicAlias,q.Purpose,q.Principal,g.PendingPrincipal AS PendingTotal,g.RemainingToFund AS RemainingAmount,
  q.InstallmentCount,fn_lending_largest(q.Principal,q.InstallmentCount) AS LargestInstallment,e.DecidedAt AS ApprovedAt,
  q.FundingDeadlineAt,q.SubmittedIncomeCipher,q.SubmittedObligationsCipher
 FROM LoanRequest q JOIN `User` u ON u.UserID=q.BorrowerID JOIN v_request_funding_progress g USING(RequestID)
 JOIN RequestEvaluation e ON e.RequestID=q.RequestID AND e.EvaluationKind='Review' AND e.Decision='Approve' AND e.Result='Pass'
 WHERE q.RequestState='OpenFunding' AND q.PolicyCode='D1' AND u.AccountStatus='Active' AND q.BorrowerID<>p_Actor
 AND EXISTS(SELECT 1 FROM UserRole ur JOIN `Role` r USING(RoleCode) WHERE ur.UserID=u.UserID AND ur.ActiveMarker=1 AND r.IsActive AND r.RoleClass='Borrower')
 AND EXISTS(SELECT 1 FROM RequestWorkflowTransition WHERE ActionCode='CommitFunding' AND FromState='OpenFunding' AND IsEnabled)
 AND q.FundingDeadlineAt>v_Time AND g.RemainingToFund>0 AND q.Principal BETWEEN v_Min AND v_Max
 AND (p_Term IS NULL OR q.InstallmentCount=p_Term) ORDER BY q.FundingDeadlineAt,q.RequestID;
 SELECT v_Time AS AsOf;
END //
CREATE PROCEDURE sp_lending_list_check(IN p_Request BIGINT UNSIGNED, IN p_Income TEXT, IN p_External TEXT)
BEGIN
 DECLARE v_Owner BIGINT UNSIGNED; DECLARE v_Burden,v_Largest DECIMAL(18,2); DECLARE v_Current BOOLEAN;
 IF @lend_list_context IS NULL OR NOT (@lend_list_context <=> @ml_context) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_STATE'; END IF;
 SELECT BorrowerID,fn_lending_largest(Principal,InstallmentCount) INTO v_Owner,v_Largest
 FROM LoanRequest WHERE RequestID=p_Request AND RequestState='OpenFunding' AND BorrowerID<>@lend_list_actor;
 IF v_Owner IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_STATE'; END IF;
 CALL sp_submission_exposure(v_Owner,p_Request,@lend_list_time,v_Burden,v_Current);
 SELECT v_Current AND v_Largest+v_Burden+fn_money(p_External)<=fn_money(p_Income) AS Eligible;
END //

CREATE PROCEDURE sp_lender_statement(IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16))
BEGIN
 DECLARE v_Role VARCHAR(16); DECLARE v_Time DATETIME(6);
 IF p_Role IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='ROLE_REQUIRED'; END IF;
 CALL sp_require_permission(p_Actor,p_Role,'funding.statement',NULL,v_Role);
 SET v_Time=fn_lending_now();
 SELECT c.CommitmentID,c.RequestID,l.LoanID,c.Amount,c.CommitmentState,c.CreatedAt,c.AppliedAt,c.ReleasedAt,o.OperationReference
 FROM OperationReceipt o JOIN FundingCommitment c USING(OperationID) LEFT JOIN Loan l USING(RequestID)
 WHERE o.CallerUserID=p_Actor ORDER BY c.CreatedAt DESC,c.CommitmentID DESC;
 SELECT RequestID,SUM(Amount) AS OwnTotal,SUM(IF(CommitmentState='Pending',Amount,0)) AS PendingTotal,
  SUM(IF(CommitmentState='Applied',Amount,0)) AS AppliedTotal,SUM(IF(CommitmentState='Released',Amount,0)) AS ReleasedTotal
 FROM FundingCommitment JOIN OperationReceipt USING(OperationID) WHERE CallerUserID=p_Actor GROUP BY RequestID ORDER BY RequestID;
 SELECT b.RequestID,b.BorrowerID,b.LoanID,b.ScheduledPrincipal AS Principal,b.AllocatedPrincipal AS TotalRepaid,
  b.OutstandingPrincipal,SUM(IF(i.DueDate<DATE(v_Time),i.RemainingPrincipal,0)) AS OverduePrincipal,
  MIN(IF(i.DueDate<DATE(v_Time) AND i.RemainingPrincipal>0,i.DueDate,NULL)) AS OldestOverdueDueDate,
  COALESCE(DATEDIFF(DATE(v_Time),MIN(IF(i.DueDate<DATE(v_Time) AND i.RemainingPrincipal>0,i.DueDate,NULL))),0) AS DaysPastDue
 FROM v_loan_balances b JOIN v_installment_remaining i USING(LoanID)
 WHERE EXISTS(SELECT 1 FROM FundingCommitment c JOIN OperationReceipt o USING(OperationID)
  WHERE c.RequestID=b.RequestID AND c.CommitmentState='Applied' AND o.CallerUserID=p_Actor)
 GROUP BY b.RequestID,b.BorrowerID,b.LoanID,b.ScheduledPrincipal,b.AllocatedPrincipal,b.OutstandingPrincipal ORDER BY b.LoanID;
END //

CREATE PROCEDURE sp_lending_own_request(IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_Request BIGINT UNSIGNED)
BEGIN
 DECLARE v_Role VARCHAR(16);
 IF p_Role IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='ROLE_REQUIRED'; END IF;
 CALL sp_require_permission(p_Actor,p_Role,'request.read',p_Request,v_Role);
 IF NOT EXISTS(SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Borrower')
 OR NOT EXISTS(SELECT 1 FROM LoanRequest WHERE RequestID=p_Request AND BorrowerID=p_Actor) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='OWNER_REQUIRED'; END IF;
 SELECT q.RequestID,q.BorrowerID,q.Purpose,q.Principal,q.InstallmentCount,q.RequestState,q.RowVersion,q.SubmittedAt,
  q.FundingDeadlineAt,q.TerminalReason,g.PendingPrincipal,g.AppliedPrincipal,g.ReleasedPrincipal,l.LoanID
 FROM LoanRequest q JOIN v_request_funding_progress g USING(RequestID) LEFT JOIN Loan l USING(RequestID) WHERE q.RequestID=p_Request;
 SELECT EvaluationKind,EvaluatedAt,Result,NoDelinquencyPass,AffordabilityPass,Decision,Reason,DecidedAt
 FROM RequestEvaluation WHERE RequestID=p_Request AND EvaluationKind IN ('Submission','Review') ORDER BY EvaluationID;
 SELECT i.InstallmentNumber,i.DueDate,i.ScheduledPrincipal,b.RemainingPrincipal,
  i.ScheduledPrincipal-b.RemainingPrincipal AS PaidPrincipal FROM Loan l JOIN Installment i USING(LoanID)
 JOIN v_installment_remaining b USING(LoanID,InstallmentNumber) WHERE l.RequestID=p_Request ORDER BY i.InstallmentNumber;
END //
DELIMITER ;
