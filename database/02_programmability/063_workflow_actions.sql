DELIMITER //
-- Locate actions outside the review/stalled queue without exposing financial inputs.
CREATE PROCEDURE IF NOT EXISTS sp_delegated_cancel_request_detail(IN p_User BIGINT UNSIGNED,
    IN p_Context VARBINARY(255), IN p_Proof VARBINARY(255), IN p_Request BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Allowed,v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('cancel_request_detail',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;
    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT('cancel_request_detail|',fn_delegation_field(p_Request)),FALSE);
    SET v_Verified=TRUE;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;

    SELECT EXISTS (
        SELECT 1 FROM `User` u JOIN UserRole ur USING(UserID) JOIN `Role` r USING(RoleCode)
        JOIN RolePermission rq ON rq.RoleCode=r.RoleCode AND rq.PermissionCode='request.read' AND rq.ScopeCode='ALL'
        JOIN RolePermission rv ON rv.RoleCode=r.RoleCode AND rv.PermissionCode='reports.review_queue.read' AND rv.ScopeCode='ALL'
        JOIN RolePermission c ON c.RoleCode=r.RoleCode AND c.PermissionCode='request.cancel' AND c.ScopeCode='ALL'
        WHERE u.UserID=@ml_signed_in_user AND u.AccountStatus='Active'
          AND ur.ActiveMarker=1 AND r.IsActive=1 AND r.RoleClass='Administrator'
    ) INTO v_Allowed;
    IF p_Request IS NULL THEN
        SELECT v_Allowed AS CanLookup;
    ELSE
        IF NOT v_Allowed THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied'; END IF;
        SELECT q.RequestID,q.RequestState,q.RowVersion,q.Principal,q.FundingDeadlineAt,
            (SELECT COUNT(*) FROM FundingCommitment f WHERE f.RequestID=q.RequestID
             AND f.CommitmentState='Pending') AS PendingCount,
            (q.RequestState IN ('Draft','Submitted','PendingReview','OpenFunding')
             AND (q.RequestState<>'OpenFunding' OR COALESCE(q.FundingDeadlineAt>fn_temporal_utc(),FALSE))
             AND EXISTS (
                SELECT 1 FROM RequestWorkflowTransition t JOIN RequestWorkflowAction a USING(ActionCode)
                WHERE t.FromState=q.RequestState AND t.IsEnabled=1 AND t.ToState='Cancelled'
                  AND t.ActionCode=IF(q.RequestState='Draft','CancelDraft','CancelRequest')
                  AND a.PermissionCode='request.cancel' AND a.SuccessEventType='RequestCancelled'
             )) AS CanCancel
        FROM LoanRequest q WHERE q.RequestID=p_Request;
        SELECT FormCode,FieldCode,Label,FieldType,IsRequired,MaxLength,MinAmount,MaxAmount,IndicatorCode
        FROM BorrowerFormField WHERE FormCode='cancel' ORDER BY DisplayOrder,FieldCode;
    END IF;
    COMMIT;
    CALL sp_delegation_clear();
END //

CREATE PROCEDURE IF NOT EXISTS sp_due_funding_requests(IN p_After BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_AsOf DATETIME(6) DEFAULT (fn_temporal_utc());
    -- The polling account gets only IDs. The command rechecks all conditions under lock.
    SELECT q.RequestID FROM LoanRequest q
    JOIN RequestWorkflowTransition t ON t.ActionCode='ExpireFunding' AND t.FromState=q.RequestState
    JOIN RequestWorkflowAction a USING(ActionCode)
    WHERE q.RequestState='OpenFunding' AND q.FundingDeadlineAt<=v_AsOf AND q.RequestID>p_After
      AND t.IsEnabled=1 AND a.PermissionCode='funding.expire'
    ORDER BY q.RequestID LIMIT 50;
END //

CREATE PROCEDURE IF NOT EXISTS sp_run_due_funding_request(IN p_Request BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_PreviousContext BINARY(16) DEFAULT @ml_context;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN SET @ml_context=v_PreviousContext; RESIGNAL; END;
    SET @ml_signed_in_user=NULL,@ml_context=NULL,@@session.timestamp=DEFAULT,@@session.time_zone='+00:00';
    SET @ml_context=fn_action_context();
    CALL sp_end_credit_request('ExpireFundingIfDue',p_Request,NULL,NULL);
    SET @ml_context=v_PreviousContext;
END //
DELIMITER ;
