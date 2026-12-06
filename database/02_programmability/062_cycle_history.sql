-- RQ-08. Resolve an existing financing cycle before matching typed event keys.
INSERT INTO BorrowerFormField (FormCode,FieldCode,Label,FieldType,IsRequired,MaxLength,DisplayOrder,IndicatorCode)
VALUES ('auditFilter','loanID','Loan ID','id',0,20,100,NULL),
       ('auditFilter','eventType','Event type','select',0,NULL,110,'AuditEventType'),
       ('auditFilter','outcome','Outcome','select',0,NULL,120,'AuditOutcome');

INSERT INTO DelegationAsset (PermissionCode,Asset,Operation) VALUES
    ('request.read','AuditEvent','read financing cycle'),('loan.read','AuditEvent','read financing cycle'),
    ('request.read','AuditChange','read financing cycle'),('loan.read','AuditChange','read financing cycle');

DELIMITER //
CREATE PROCEDURE sp_delegated_rq08_history(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255), IN p_Request BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED,
    IN p_From DATETIME(6), IN p_Until DATETIME(6), IN p_EventType VARCHAR(40), IN p_Outcome VARCHAR(12),
    IN p_AfterTime DATETIME(6), IN p_AfterID BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Request,v_Loan BIGINT UNSIGNED;
    DECLARE v_Class VARCHAR(16);
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('/history',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,CONCAT_WS('|','rq08_history',
        fn_delegation_field(p_Request),fn_delegation_field(p_Loan),fn_delegation_field(p_From),
        fn_delegation_field(p_Until),fn_delegation_field(p_EventType),fn_delegation_field(p_Outcome),
        fn_delegation_field(p_AfterTime),fn_delegation_field(p_AfterID)),FALSE);
    SET v_Verified=TRUE;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
    SELECT r.RoleClass INTO v_Class
    FROM `User` u JOIN UserRole ur ON ur.UserID=u.UserID AND ur.ActiveMarker=1
    JOIN `Role` r ON r.RoleCode=ur.RoleCode AND r.IsActive=1
    JOIN RolePermission rq ON rq.RoleCode=r.RoleCode AND rq.PermissionCode='request.read' AND rq.ScopeCode='ALL'
    JOIN RolePermission ln ON ln.RoleCode=r.RoleCode AND ln.PermissionCode='loan.read' AND ln.ScopeCode='ALL'
    WHERE u.UserID=@ml_signed_in_user AND u.AccountStatus='Active' AND r.RoleClass IN ('Administrator','Auditor')
    ORDER BY r.RoleClass,r.RoleCode LIMIT 1;
    IF v_Class IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Temporal read permission denied'; END IF;
    IF (p_Request IS NULL)=(p_Loan IS NULL) OR p_Until<=p_From OR (p_AfterTime IS NULL)<>(p_AfterID IS NULL) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid financing history filters';
    END IF;
    SELECT q.RequestID,l.LoanID INTO v_Request,v_Loan FROM LoanRequest q LEFT JOIN Loan l USING(RequestID)
    WHERE q.RequestID=p_Request OR l.LoanID=p_Loan;

    WITH target_subjects(kind,subject) AS (
        SELECT 'LoanRequest',CAST(v_Request AS CHAR)
        UNION ALL SELECT 'Loan',CAST(v_Loan AS CHAR)
        UNION ALL SELECT 'RequestEvaluation',CAST(EvaluationID AS CHAR) FROM RequestEvaluation WHERE RequestID=v_Request
        UNION ALL SELECT 'FundingCommitment',CAST(CommitmentID AS CHAR) FROM FundingCommitment WHERE RequestID=v_Request
        UNION ALL SELECT 'OversightNote',CAST(NoteID AS CHAR) FROM OversightNote WHERE RequestID=v_Request OR LoanID=v_Loan
        UNION ALL SELECT 'Repayment',CONCAT(LoanID,'/',RepaymentNumber) FROM Repayment WHERE LoanID=v_Loan
        UNION ALL SELECT 'Attempt',CONCAT(action,'/',v_Request) FROM JSON_TABLE(
            '["EditDraft","SubmitRequest","ApproveRequest","RejectRequest","AssessRequest","CommitFunding","CancelRequest","ExpireFunding","Credit","AppendNote/Request"]',
            '$[*]' COLUMNS(action VARCHAR(32) PATH '$')) request_actions
        UNION ALL SELECT 'Attempt',CONCAT(action,'/',v_Loan) FROM JSON_TABLE(
            '["PostRepayment","EvaluateDelinquency","AppendNote/Loan"]',
            '$[*]' COLUMNS(action VARCHAR(32) PATH '$')) loan_actions
    ), event_page AS (
        SELECT a.* FROM AuditEvent a JOIN target_subjects s
            ON a.SubjectType=BINARY s.kind AND a.SubjectKey=BINARY s.subject
        WHERE (p_From IS NULL OR a.OccurredAt>=p_From) AND (p_Until IS NULL OR a.OccurredAt<p_Until)
          AND (p_EventType IS NULL OR a.EventType=BINARY p_EventType) AND (p_Outcome IS NULL OR a.Outcome=BINARY p_Outcome)
          AND (p_AfterTime IS NULL OR (a.OccurredAt,a.AuditEventID)>(p_AfterTime,p_AfterID))
        ORDER BY a.OccurredAt,a.AuditEventID LIMIT 21
    )
    SELECT e.AuditEventID,e.OccurredAt,v_Request AS RequestID,v_Loan AS LoanID,e.EventType,e.Outcome,
        COALESCE(i.Label,CONCAT('Unmapped outcome (',e.Outcome,')')) AS OutcomeLabel,
        e.ReasonCode,e.ActorUserID,e.ActingRoleCode,e.ServiceActor,e.InitiatingUserID,e.TechnicalAccount,
        e.SubjectType,e.SubjectKey,ev.EvaluationKind,ev.Result AS EvaluationResult,ev.Decision,
        COALESCE(fc.Amount,rep.Amount) AS TransactionAmount,LOWER(HEX(e.ContextID)) AS ContextID,e.OperationID,
        IF(v_Class='Administrator',COALESCE(o.OperationReference,e.AttemptedOperationReference),NULL) AS OperationReference,
        COALESCE((SELECT JSON_OBJECTAGG(c.FieldName,JSON_OBJECT('old',c.OldValue,'new',c.NewValue))
          FROM AuditChange c WHERE c.AuditEventID=e.AuditEventID AND (
          (v_Class='Administrator' AND c.FieldName='TerminalReason') OR c.FieldName IN
          ('RequestState','LoanState','CommitmentState','Result','Decision','Principal','Amount','PendingTotal',
           'OutstandingBefore','OutstandingAfter','OverduePrincipal','AllocationCount','InstallmentCount',
           'LoanID','EvaluationID','RequestID','CorrectsNoteID','ObservedCondition','FundingDeadlineAt',
           'Purpose','PolicyCode','OldestOverdueDueDate','ActivatedAt','AppliedAt','CompletedAt','DecidedAt','ReleasedAt','SubmittedAt'))),JSON_OBJECT()) AS Changes
    FROM event_page e LEFT JOIN OperationReceipt o USING(OperationID)
    LEFT JOIN IndicatorValue i ON i.IndicatorCode='AuditOutcome' AND i.ValueCode=e.Outcome
    LEFT JOIN RequestEvaluation ev ON e.SubjectType='RequestEvaluation' AND ev.RequestID=v_Request
        AND e.SubjectKey=BINARY CAST(ev.EvaluationID AS CHAR)
    LEFT JOIN FundingCommitment fc ON e.SubjectType='FundingCommitment' AND fc.RequestID=v_Request
        AND e.SubjectKey=BINARY CAST(fc.CommitmentID AS CHAR)
    LEFT JOIN Repayment rep ON e.SubjectType='Repayment' AND rep.LoanID=v_Loan
        AND e.SubjectKey=BINARY CONCAT(rep.LoanID,'/',rep.RepaymentNumber)
    ORDER BY e.OccurredAt,e.AuditEventID;
    COMMIT;
    CALL sp_delegation_clear();
END //
DELIMITER ;
