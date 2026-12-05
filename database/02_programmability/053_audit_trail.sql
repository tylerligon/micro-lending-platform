-- Paged web projection over the same typed histories as the named SQL readers.
DELIMITER //
CREATE PROCEDURE sp_delegated_audit_trail_page(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255), IN p_Attempt BINARY(16), IN p_Request BIGINT UNSIGNED, IN p_Table VARCHAR(32),
    IN p_Key VARCHAR(128), IN p_From DATETIME(6), IN p_Until DATETIME(6), IN p_At DATETIME(6),
    IN p_Person BIGINT UNSIGNED, IN p_Technical VARCHAR(288),
    IN p_AfterTime DATETIME(6), IN p_AfterTable VARCHAR(32), IN p_AfterHistory BIGINT UNSIGNED,
    IN p_AfterField VARCHAR(64))
SQL SECURITY DEFINER
audit_page: BEGIN
    DECLARE v_Class VARCHAR(16);
    DECLARE v_Start,v_Now DATETIME(6);
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed(IF(p_Attempt IS NULL,'/audit-trail/search','/audit-trail/attempt'),
            p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,CONCAT_WS('|','audit_trail_page',
        fn_delegation_field(p_Attempt),fn_delegation_field(p_Request),fn_delegation_field(p_Table),
        fn_delegation_field(p_Key),fn_delegation_field(p_From),fn_delegation_field(p_Until),
        fn_delegation_field(p_At),fn_delegation_field(p_Person),fn_delegation_field(p_Technical),
        fn_delegation_field(p_AfterTime),fn_delegation_field(p_AfterTable),fn_delegation_field(p_AfterHistory),
        fn_delegation_field(p_AfterField)),FALSE);
    SET v_Verified=TRUE;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;

    -- Both reads use the same verified identity and consistent entitlement snapshot.
    SELECT r.RoleClass INTO v_Class
    FROM `User` u JOIN UserRole ur ON ur.UserID=u.UserID AND ur.ActiveMarker=1
    JOIN `Role` r ON r.RoleCode=ur.RoleCode AND r.IsActive=1
    JOIN RolePermission rq ON rq.RoleCode=r.RoleCode AND rq.PermissionCode='request.read' AND rq.ScopeCode='ALL'
    JOIN RolePermission ln ON ln.RoleCode=r.RoleCode AND ln.PermissionCode='loan.read' AND ln.ScopeCode='ALL'
    WHERE u.UserID=@ml_signed_in_user AND u.AccountStatus='Active'
      AND r.RoleClass IN ('Administrator','Auditor')
    ORDER BY r.RoleClass,r.RoleCode LIMIT 1;
    IF v_Class IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Temporal read permission denied';
    END IF;
    SELECT CoverageStart INTO v_Start FROM TemporalCoverage WHERE Singleton=1;
    IF v_Start IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Temporal coverage unavailable';
    END IF;
    SET v_Now=fn_temporal_utc();

    SELECT v_Class AS RoleClass,v_Start AS CoverageStart;
    IF p_Attempt IS NOT NULL THEN
        -- References and arbitrary action text may contain private caller input.
        SELECT OccurredAt,Outcome,ReasonCode,ActorUserID,ActingRoleCode,ServiceActor,TechnicalAccount,
            CASE WHEN REGEXP_LIKE(SubjectKey,
                '^(EditDraft|SubmitRequest|PostRepayment|ApproveRequest|RejectRequest|CommitFunding|CancelRequest|ExpireFunding|Credit|AssessRequest|EvaluateDelinquency|AppendNote/(Request|Loan))/([0-9]{1,20}|none)$','c')
                OR SubjectKey IN ('/audit-trail/search','/audit-trail/attempt','/repayments','/login','/role',
                    '/permission','/membership','/workflow','sp_configure_role','sp_configure_permission',
                    'sp_save_profile','sp_update_loan_request','sp_create_loan_request','sp_submit_request')
                THEN SubjectKey ELSE NULL END AS ActionTarget,
            LOWER(HEX(ContextID)) AS ContextID
        FROM AuditEvent WHERE ContextID=p_Attempt AND Outcome IN ('Failed','Denied','Interrupted')
        ORDER BY AuditEventID;
        COMMIT;
        CALL sp_delegation_clear();
        LEAVE audit_page;
    END IF;
    IF p_Request IS NULL AND p_Table IS NULL AND p_Key IS NULL
        AND p_From IS NULL AND p_Until IS NULL AND p_At IS NULL
        AND p_Person IS NULL AND p_Technical IS NULL AND p_AfterTime IS NULL THEN
        COMMIT;
        CALL sp_delegation_clear();
        LEAVE audit_page;
    END IF;
    IF p_Request IS NULL AND (p_Table IS NULL OR p_Key IS NULL) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Request or specific table and key required';
    END IF;
    IF p_From<v_Start OR p_Until<=COALESCE(p_From,v_Start)
       OR (p_At IS NOT NULL AND (p_At<v_Start OR p_At>v_Now OR p_From IS NOT NULL OR p_Until IS NOT NULL)) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid window or outside temporal coverage';
    END IF;

    WITH eligible AS (
        SELECT COALESCE(IF(p_At IS NULL,f.EventRequestID,COALESCE(f.DirectRequestID,l.RequestID)),q.RequestID) AS RequestID,
            f.SourceTable,f.RecordKey,f.HistoryID,f.ValidFrom,f.ValidTo,f.HistoryOp,
            f.TechnicalAccount,f.VerifiedUserID,f.CorrelationID,f.FieldName,f.OldValue,f.NewValue,
            f.FieldName IN ('MonthlyIncomeCipher','ExternalObligationsCipher','SubmittedIncomeCipher',
                'SubmittedObligationsCipher','PlatformBurdenCipher','Reason')
                OR (v_Class='Auditor' AND f.FieldName='TerminalReason') AS Redacted
        FROM v_temporal_fields f
        LEFT JOIN LoanHistory l ON p_At IS NOT NULL AND l.LoanID=f.ParentLoanID
            AND l.ValidFrom<=p_At AND (l.ValidTo IS NULL OR l.ValidTo>p_At) AND l.HistoryOp<>'DELETE'
        LEFT JOIN LoanRequestHistory q ON q.RequestID=p_Request AND q.BorrowerID=f.ProfileUserID
            AND q.ValidFrom<=COALESCE(p_At,f.ValidFrom)
            AND (q.ValidTo IS NULL OR q.ValidTo>COALESCE(p_At,f.ValidFrom)) AND q.HistoryOp<>'DELETE'
        WHERE ((p_At IS NULL AND f.IsChanged=1 AND (p_From IS NULL OR f.ValidFrom>=p_From)
                AND (p_Until IS NULL OR f.ValidFrom<p_Until))
           OR (p_At IS NOT NULL AND f.ValidFrom<=p_At AND (f.ValidTo IS NULL OR f.ValidTo>p_At)
                AND f.HistoryOp<>'DELETE'))
          AND (p_Table IS NULL OR f.SourceTable=BINARY p_Table)
          AND (p_Key IS NULL OR f.RecordKey=BINARY p_Key)
          AND (p_Person IS NULL OR f.VerifiedUserID=p_Person)
          AND (p_Technical IS NULL OR f.TechnicalAccount=BINARY p_Technical)
          AND (p_AfterTime IS NULL
            OR (f.ValidFrom,BINARY f.SourceTable,f.HistoryID,BINARY f.FieldName)>
               (p_AfterTime,BINARY p_AfterTable,p_AfterHistory,BINARY p_AfterField))
    )
    -- Encode free text for the MySQL XML client and preserve the distinction from NULL.
    SELECT RequestID,SourceTable,RecordKey,HistoryID,ValidFrom,ValidTo,HistoryOp,
        TechnicalAccount,VerifiedUserID,BIN_TO_UUID(CorrelationID) AS CorrelationID,FieldName,
        IF(Redacted OR p_At IS NOT NULL,NULL,CONCAT('x',HEX(OldValue))) AS OldValue,
        IF(Redacted,NULL,CONCAT('x',HEX(NewValue))) AS NewValue,Redacted
    FROM eligible
    WHERE p_Request IS NULL OR RequestID=p_Request
    ORDER BY ValidFrom,BINARY SourceTable,HistoryID,BINARY FieldName LIMIT 21;
    COMMIT;
    CALL sp_delegation_clear();
END //
DELIMITER ;
