INSERT IGNORE INTO IndicatorValue (IndicatorCode,ValueCode,Label,DisplayOrder) VALUES
 ('ReviewQueueCategory','PendingReview','Awaiting review',10),
 ('ReviewQueueCategory','OpenFunding','Open funding with no commitments',20);

DELIMITER //
-- Private gate for consistent, read-only ODS queries.
CREATE PROCEDURE sp_review_queue_scope(OUT p_CanReview BOOLEAN)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_CanRead BOOLEAN DEFAULT FALSE;
    SELECT COUNT(*)>0,COALESCE(MAX(review.PermissionCode IS NOT NULL AND r.RoleClass='Administrator'),0)
    INTO v_CanRead,p_CanReview
    FROM `User` u JOIN UserRole ur USING(UserID) JOIN `Role` r USING(RoleCode)
    JOIN RolePermission req ON req.RoleCode=r.RoleCode AND req.ScopeCode='ALL' AND req.PermissionCode='request.read'
    JOIN RolePermission queue ON queue.RoleCode=r.RoleCode AND queue.ScopeCode='ALL'
         AND queue.PermissionCode='reports.review_queue.read'
    LEFT JOIN RolePermission review ON review.RoleCode=r.RoleCode AND review.ScopeCode='ALL'
         AND review.PermissionCode='request.review'
    WHERE u.UserID=@ml_signed_in_user AND u.AccountStatus='Active'
      AND ur.ActiveMarker=1 AND r.IsActive=1 AND r.RoleClass IN ('Administrator','Auditor');
    IF NOT v_CanRead THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
END //

CREATE PROCEDURE sp_review_queue_page(IN p_Category VARCHAR(20),
    IN p_From DATETIME(6), IN p_To DATETIME(6), IN p_AfterTime DATETIME(6), IN p_AfterID BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_CanReview BOOLEAN;
    DECLARE v_AsOf DATETIME(6);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
    CALL sp_review_queue_scope(v_CanReview);
    IF p_Category IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM IndicatorValue WHERE IndicatorCode='ReviewQueueCategory' AND IsActive=1
        AND ValueCode=BINARY p_Category AND ValueCode IN ('PendingReview','OpenFunding')
    ) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Unsupported review category';
    END IF;
    SET v_AsOf=UTC_TIMESTAMP(6);
    SELECT v_CanReview AS CanReview,v_AsOf AS AsOfUtc;
    SELECT ValueCode,Label FROM IndicatorValue
    WHERE IndicatorCode='ReviewQueueCategory' AND IsActive=1 AND ValueCode IN ('PendingReview','OpenFunding')
    ORDER BY DisplayOrder,ValueCode;

    WITH queue AS (
        SELECT CAST(q.RequestID AS CHAR) AS RequestID,q.RequestID AS SortID,
            CAST(q.BorrowerID AS CHAR) AS BorrowerID,q.RequestState AS Category,
            COALESCE(c.Label,CONCAT('Unmapped category (',q.RequestState,')')) AS CategoryLabel,
            q.Principal,q.SubmittedAt,a.Result AS AssessmentResult,
            d.DecidedAt AS ApprovedAt,q.FundingDeadlineAt,
            IF(q.RequestState='PendingReview',a.CompletedAt,d.DecidedAt) AS StateEnteredAt
        FROM LoanRequest q
        JOIN RequestEvaluation a ON a.RequestID=q.RequestID AND a.EvaluationKind='Submission' AND a.AttemptNumber=0
        LEFT JOIN IndicatorValue c ON c.IndicatorCode='ReviewQueueCategory' AND c.ValueCode=q.RequestState
        LEFT JOIN RequestEvaluation d ON d.RequestID=q.RequestID AND d.FinalReviewMarker=1 AND d.Decision='Approve'
        WHERE (p_Category IS NULL OR q.RequestState=BINARY p_Category)
          AND (p_From IS NULL OR q.SubmittedAt>=p_From)
          AND (p_To IS NULL OR q.SubmittedAt<=p_To)
          AND ((q.RequestState='PendingReview' AND a.CompletedAt<=v_AsOf)
            OR (q.RequestState='OpenFunding' AND d.DecidedAt<=v_AsOf AND q.FundingDeadlineAt>v_AsOf
              AND NOT EXISTS (SELECT 1 FROM FundingCommitment f
                   WHERE f.RequestID=q.RequestID AND f.CommitmentState='Pending')))
    ), totals AS (
        SELECT COUNT(*) AS TotalRows FROM queue
    ), page AS (
        SELECT * FROM queue
        WHERE p_AfterTime IS NULL OR StateEnteredAt>p_AfterTime
            OR (StateEnteredAt=p_AfterTime AND SortID>p_AfterID)
        ORDER BY StateEnteredAt,SortID LIMIT 21
    )
    SELECT RequestID,BorrowerID,Category,CategoryLabel,Principal,SubmittedAt,AssessmentResult,ApprovedAt,
        FundingDeadlineAt,StateEnteredAt,GREATEST(0,TIMESTAMPDIFF(MINUTE,StateEnteredAt,v_AsOf)) AS MinutesInState,
        GREATEST(0,TIMESTAMPDIFF(SECOND,StateEnteredAt,v_AsOf)) AS ElapsedSeconds,
        totals.TotalRows,(SELECT MAX(n.CreatedAt) FROM OversightNote n WHERE n.RequestID=page.SortID) AS LatestNoteAt
    FROM totals LEFT JOIN page ON TRUE ORDER BY StateEnteredAt,SortID;
    COMMIT;
END //

CREATE PROCEDURE sp_review_request_detail(IN p_Request BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_CanReview BOOLEAN;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
    CALL sp_review_queue_scope(v_CanReview);
    IF NOT v_CanReview THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;

    SELECT CAST(q.RequestID AS CHAR) AS RequestID,CAST(q.BorrowerID AS CHAR) AS BorrowerID,
        CAST(q.RowVersion AS CHAR) AS RowVersion,q.Purpose,q.Principal,q.InstallmentCount,q.PolicyCode,
        q.SubmittedAt,a.CompletedAt,a.Result,a.AffordabilityPass,a.NoDelinquencyPass,
        q.SubmittedIncomeCipher,q.SubmittedObligationsCipher,a.PlatformBurdenCipher,
        LOWER(HEX(a.ContextID)) AS ContextHex
    FROM LoanRequest q JOIN RequestEvaluation a ON a.RequestID=q.RequestID
        AND a.EvaluationKind='Submission' AND a.AttemptNumber=0 AND a.Result='Pass'
    WHERE q.RequestID=p_Request AND q.RequestState='PendingReview';

    SELECT t.ActionCode,t.ToState,s.Description AS ResultLabel
    FROM RequestWorkflowTransition t JOIN RequestWorkflowAction a USING(ActionCode)
    JOIN RequestWorkflowState s ON s.StateCode=t.ToState
    WHERE t.FromState='PendingReview' AND t.IsEnabled=1 AND a.PermissionCode='request.review'
      AND ((t.ActionCode='ApproveRequest' AND t.ToState='OpenFunding')
        OR (t.ActionCode='RejectRequest' AND t.ToState='Rejected'))
    ORDER BY t.ActionCode;
    COMMIT;
END //
DELIMITER ;
