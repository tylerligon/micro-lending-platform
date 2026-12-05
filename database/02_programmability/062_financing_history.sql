-- RQ-08 event history uses the signed Lending reader and current database entitlements.
DELIMITER //
CREATE PROCEDURE IF NOT EXISTS sp_delegated_rq08_history(
    IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255), IN p_Proof VARBINARY(255),
    IN p_Role VARCHAR(16), IN p_Request BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED,
    IN p_From DATETIME(6), IN p_To DATETIME(6), IN p_Event VARCHAR(40), IN p_Outcome VARCHAR(12),
    IN p_AfterTime DATETIME(6), IN p_AfterID BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Class VARCHAR(16);
    DECLARE v_Request,v_Loan BIGINT UNSIGNED DEFAULT NULL;
    DECLARE v_AsOf DATETIME(6);
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('/reports/financing-history',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,CONCAT_WS('|','rq08_history',
        fn_delegation_field(p_Role),fn_delegation_field(p_Request),fn_delegation_field(p_Loan),
        fn_delegation_field(p_From),fn_delegation_field(p_To),fn_delegation_field(p_Event),
        fn_delegation_field(p_Outcome),fn_delegation_field(p_AfterTime),fn_delegation_field(p_AfterID)),FALSE);
    SET v_Verified=TRUE;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;

    SELECT r.RoleClass INTO v_Class
    FROM `User` u JOIN UserRole ur ON ur.UserID=u.UserID AND ur.ActiveMarker=1
    JOIN `Role` r ON r.RoleCode=ur.RoleCode AND r.IsActive=1
    JOIN RolePermission rq ON rq.RoleCode=r.RoleCode AND rq.PermissionCode='request.read' AND rq.ScopeCode='ALL'
    JOIN RolePermission ln ON ln.RoleCode=r.RoleCode AND ln.PermissionCode='loan.read' AND ln.ScopeCode='ALL'
    WHERE u.UserID=@ml_signed_in_user AND u.AccountStatus='Active'
      AND r.RoleCode=BINARY p_Role AND r.RoleClass IN ('Administrator','Auditor');
    IF v_Class IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Temporal read permission denied';
    END IF;
    IF (p_Request IS NULL)=(p_Loan IS NULL) OR p_From>p_To
        OR (p_AfterTime IS NULL)<>(p_AfterID IS NULL)
        OR (p_Outcome IS NOT NULL AND BINARY p_Outcome NOT IN ('Success','Denied','Failed','Interrupted')) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid financing history filters';
    END IF;

    SET v_AsOf=fn_temporal_utc();
    IF p_Loan IS NULL THEN
        SELECT q.RequestID,l.LoanID INTO v_Request,v_Loan
        FROM LoanRequest q LEFT JOIN Loan l ON l.RequestID=q.RequestID AND l.ActivatedAt<=v_AsOf
        WHERE q.RequestID=p_Request AND q.CreatedAt<=v_AsOf;
    ELSE
        SELECT RequestID,LoanID INTO v_Request,v_Loan FROM Loan WHERE LoanID=p_Loan AND ActivatedAt<=v_AsOf;
    END IF;
    IF v_Request IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Request is unavailable'; END IF;
    SELECT v_AsOf AS AsOf,v_Request AS RequestID,v_Loan AS LoanID,v_Class AS RoleClass;

    -- Match canonical typed subject keys; generic attempts without a typed target have no financing link.
    WITH subjects AS (
        SELECT 'LoanRequest' AS SubjectType,CAST(v_Request AS CHAR(128)) AS SubjectKey
        UNION ALL SELECT 'Loan',CAST(v_Loan AS CHAR) WHERE v_Loan IS NOT NULL
        UNION ALL SELECT 'RequestEvaluation',CAST(EvaluationID AS CHAR) FROM RequestEvaluation WHERE RequestID=v_Request
        UNION ALL SELECT 'FundingCommitment',CAST(CommitmentID AS CHAR) FROM FundingCommitment WHERE RequestID=v_Request
        UNION ALL SELECT 'Repayment',CONCAT(LoanID,'/',RepaymentNumber) FROM Repayment WHERE LoanID=v_Loan
        UNION ALL SELECT 'OversightNote',CAST(NoteID AS CHAR) FROM OversightNote WHERE RequestID=v_Request OR LoanID=v_Loan
        UNION ALL SELECT 'Attempt',CONCAT(actions.Code,'/',v_Request)
        FROM JSON_TABLE(
            '["AssessRequest","ApproveRequest","RejectRequest","CommitFunding","Credit","CancelRequest","ExpireFunding"]',
            '$[*]' COLUMNS(Code VARCHAR(24) PATH '$')) actions
        UNION ALL SELECT 'Attempt',CONCAT('PostRepayment/',v_Loan) WHERE v_Loan IS NOT NULL
        UNION ALL SELECT 'Attempt',CONCAT('EvaluateDelinquency/',v_Loan) WHERE v_Loan IS NOT NULL
        UNION ALL SELECT 'Attempt',CONCAT('AppendNote/Request/',v_Request)
        UNION ALL SELECT 'Attempt',CONCAT('AppendNote/Loan/',v_Loan) WHERE v_Loan IS NOT NULL
    ), page AS (
        SELECT a.AuditEventID,a.OccurredAt,a.EventType,a.Outcome,a.ActorUserID,a.ActingRoleCode,
            a.ServiceActor,a.InitiatingUserID,a.TechnicalAccount,a.SubjectType,a.SubjectKey,
            LOWER(HEX(a.ContextID)) AS ContextID,a.OperationID,a.AttemptedOperationReference,a.ReasonCode
        FROM subjects s JOIN AuditEvent a ON a.SubjectType=s.SubjectType COLLATE utf8mb4_0900_bin
            AND a.SubjectKey=s.SubjectKey COLLATE utf8mb4_0900_bin
        WHERE a.OccurredAt<=v_AsOf AND (p_From IS NULL OR a.OccurredAt>=p_From)
          AND (p_To IS NULL OR a.OccurredAt<=p_To)
          AND (p_Event IS NULL OR a.EventType=BINARY p_Event)
          AND (p_Outcome IS NULL OR a.Outcome=BINARY p_Outcome)
          AND (p_AfterTime IS NULL OR (a.OccurredAt,a.AuditEventID)>(p_AfterTime,p_AfterID))
        ORDER BY a.OccurredAt,a.AuditEventID LIMIT 21
    )
    SELECT p.AuditEventID,p.OccurredAt,p.EventType,p.Outcome,p.ActorUserID,p.ActingRoleCode,
        p.ServiceActor,p.InitiatingUserID,p.TechnicalAccount,p.SubjectType,p.SubjectKey,p.ContextID,
        p.OperationID,p.ReasonCode,
        IF(v_Class='Administrator',COALESCE(o.OperationReference,p.AttemptedOperationReference),NULL)
            AS OperationReference,
        (v_Class='Auditor' AND COALESCE(o.OperationReference,p.AttemptedOperationReference) IS NOT NULL)
            AS ReferenceRedacted,
        e.EvaluationID,e.Result AS EvaluationResult,e.Decision,
        f.CommitmentID,COALESCE(f.Amount,r.Amount) AS PrincipalAmount,r.RepaymentNumber,
        (SELECT JSON_OBJECTAGG(ra.InstallmentNumber,CAST(ra.AllocatedPrincipal AS CHAR))
         FROM RepaymentAllocation ra WHERE ra.LoanID=r.LoanID AND ra.RepaymentNumber=r.RepaymentNumber)
            AS Allocations,
        (SELECT JSON_OBJECTAGG(c.FieldName,JSON_OBJECT('old',c.OldValue,'new',c.NewValue))
         FROM AuditChange c WHERE c.AuditEventID=p.AuditEventID AND c.FieldName IN
            ('ActivatedAt','AffordabilityPass','AllocationCount','Amount','AppliedAt','CommitmentState','CompletedAt',
             'CorrectsNoteID','DecidedAt','Decision','EvaluationID','FundingDeadlineAt','InstallmentCount',
             'LastEvaluatedAt','LoanID','LoanState','NoDelinquencyPass','ObservedCondition','OldestOverdueDueDate',
             'OutstandingAfter','OutstandingBefore','OverduePrincipal','PendingTotal','PolicyCode',
             'Principal','ReleasedAt','RequestID','RequestState','Result','SubmittedAt')) AS Changes
    FROM page p LEFT JOIN OperationReceipt o USING(OperationID)
    LEFT JOIN RequestEvaluation e ON p.SubjectType='RequestEvaluation' AND p.SubjectKey=CAST(e.EvaluationID AS CHAR)
    LEFT JOIN FundingCommitment f ON p.SubjectType='FundingCommitment' AND p.SubjectKey=CAST(f.CommitmentID AS CHAR)
    LEFT JOIN Repayment r ON p.SubjectType='Repayment' AND r.LoanID=v_Loan
        AND p.SubjectKey=CONCAT(r.LoanID,'/',r.RepaymentNumber)
    ORDER BY p.OccurredAt,p.AuditEventID;
    COMMIT;
    CALL sp_delegation_clear();
END //
DELIMITER ;
