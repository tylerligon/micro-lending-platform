DELIMITER //
CREATE PROCEDURE sp_marketplace_scope()
SQL SECURITY DEFINER
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM `User` u JOIN UserRole ur USING(UserID) JOIN `Role` r USING(RoleCode)
        JOIN RolePermission rp USING(RoleCode)
        WHERE u.UserID=@ml_signed_in_user AND u.AccountStatus='Active' AND ur.ActiveMarker=1
          AND r.IsActive=1 AND r.RoleClass='Lender'
          AND rp.PermissionCode='funding.commit' AND rp.ScopeCode='ALL'
    ) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
END //

-- Lending opens one read-only snapshot and uses its as-of time across candidate batches.
CREATE PROCEDURE sp_marketplace_candidates(IN p_AsOf DATETIME(6), IN p_Min DECIMAL(18,2),
    IN p_Max DECIMAL(18,2), IN p_Term SMALLINT UNSIGNED,
    IN p_AfterTime DATETIME(6), IN p_AfterID BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_CanCommit,v_CanActivate BOOLEAN;
    CALL sp_marketplace_scope();
    SELECT EXISTS (
        SELECT 1 FROM RequestWorkflowTransition t JOIN RequestWorkflowAction a USING(ActionCode)
        WHERE t.ActionCode='CommitFunding' AND t.FromState='OpenFunding' AND t.ToState='OpenFunding'
          AND t.IsEnabled=1 AND a.PermissionCode='funding.commit' AND a.SuccessEventType='CommitmentAccepted'
    ), EXISTS (
        SELECT 1 FROM RequestWorkflowTransition t JOIN RequestWorkflowAction a USING(ActionCode)
        WHERE t.ActionCode='ActivateFunding' AND t.FromState='OpenFunding' AND t.ToState='Funded'
          AND t.IsEnabled=1 AND a.PermissionCode='funding.commit' AND a.SuccessEventType='LoanActivated'
    ) INTO v_CanCommit,v_CanActivate;

    SELECT v_CanActivate AS CanActivate;

    WITH candidates AS (
        SELECT q.RequestID,u.PublicAlias,q.Purpose,q.Principal,q.InstallmentCount,
            q.Principal-FLOOR(q.Principal*100/q.InstallmentCount)*(q.InstallmentCount-1)/100 AS Largest,
            d.DecidedAt AS ApprovedAt,q.FundingDeadlineAt AS Deadline,
            q.SubmittedIncomeCipher,q.SubmittedObligationsCipher,
            COALESCE((SELECT SUM(f.Amount) FROM FundingCommitment f
                WHERE f.RequestID=q.RequestID AND f.CommitmentState='Pending'),0) AS PendingTotal
        FROM LoanRequest q JOIN `User` u ON u.UserID=q.BorrowerID
        JOIN RequestEvaluation a ON a.RequestID=q.RequestID AND a.EvaluationKind='Submission'
            AND a.AttemptNumber=0 AND a.Result='Pass'
        JOIN RequestEvaluation d ON d.RequestID=q.RequestID AND d.FinalReviewMarker=1 AND d.Decision='Approve'
        WHERE v_CanCommit AND q.RequestState='OpenFunding' AND q.PolicyCode='D1'
          AND u.AccountStatus='Active' AND q.BorrowerID<>@ml_signed_in_user AND q.FundingDeadlineAt>p_AsOf
          AND (p_Min IS NULL OR q.Principal>=p_Min) AND (p_Max IS NULL OR q.Principal<=p_Max)
          AND (p_Term IS NULL OR q.InstallmentCount=p_Term)
          AND (p_AfterTime IS NULL OR q.FundingDeadlineAt>p_AfterTime
            OR (q.FundingDeadlineAt=p_AfterTime AND q.RequestID>p_AfterID))
    )
    SELECT CAST(RequestID AS CHAR) AS RequestID,PublicAlias,Purpose,Principal,InstallmentCount,
        COALESCE(term.Label,CONCAT('Unmapped term (',InstallmentCount,')')) AS TermLabel,
        CAST(Largest AS DECIMAL(18,2)) AS LargestInstallment,ApprovedAt,Deadline,PendingTotal,
        Principal-PendingTotal AS RemainingAmount,
        SubmittedIncomeCipher,SubmittedObligationsCipher
    FROM candidates
    LEFT JOIN IndicatorValue term
        ON term.IndicatorCode='D1Installments' AND term.ValueCode=CAST(InstallmentCount AS CHAR)
    WHERE Principal-PendingTotal>=IF(v_CanActivate,0.01,0.02)
    ORDER BY Deadline,candidates.RequestID LIMIT 50;
END //

CREATE PROCEDURE sp_marketplace_eligible(IN p_Request BIGINT UNSIGNED, IN p_AsOf DATETIME(6),
    IN p_Income TEXT, IN p_Obligations TEXT)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Owner BIGINT UNSIGNED DEFAULT NULL;
    DECLARE v_Burden,v_Largest,v_Income,v_Obligations DECIMAL(18,2);
    DECLARE v_Clear BOOLEAN;
    CALL sp_marketplace_scope();
    SELECT BorrowerID,Principal-FLOOR(Principal*100/InstallmentCount)*(InstallmentCount-1)/100
        INTO v_Owner,v_Largest
    FROM LoanRequest
    WHERE RequestID=p_Request AND RequestState='OpenFunding' AND BorrowerID<>@ml_signed_in_user;
    IF v_Owner IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Request is unavailable';
    END IF;
    SET v_Income=fn_money(p_Income),v_Obligations=fn_money(p_Obligations);
    CALL sp_submission_exposure(v_Owner,p_Request,p_AsOf,v_Burden,v_Clear);
    SELECT v_Clear AND v_Income>0 AND v_Largest+v_Burden+v_Obligations<=v_Income AS Eligible;
END //

CREATE PROCEDURE sp_marketplace_receipts(IN p_Before BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
    CALL sp_marketplace_scope();
    SELECT CAST(f.CommitmentID AS CHAR) AS CommitmentID,CAST(f.RequestID AS CHAR) AS RequestID,
        f.Amount,f.CommitmentState,f.CreatedAt,f.AppliedAt,f.ReleasedAt,
        CAST(IF(f.CommitmentState='Applied',l.LoanID,NULL) AS CHAR) AS LoanID
    FROM OperationReceipt o JOIN FundingCommitment f USING(OperationID)
    LEFT JOIN Loan l USING(RequestID)
    WHERE o.CallerUserID=@ml_signed_in_user AND o.ActionCode='CommitFunding'
      AND (p_Before IS NULL OR f.CommitmentID<p_Before)
    ORDER BY f.CommitmentID DESC LIMIT 21;
    COMMIT;
END //

CREATE PROCEDURE sp_marketplace_options()
SQL SECURITY DEFINER
BEGIN
    CALL sp_marketplace_scope();
    SELECT fn_temporal_utc() AS AsOfUtc;
    SELECT ValueCode,Label FROM IndicatorValue
    WHERE IndicatorCode='D1Installments' ORDER BY DisplayOrder,ValueCode;
END //
DELIMITER ;
