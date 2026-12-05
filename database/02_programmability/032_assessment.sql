-- FR-08 / AC-04. Trusted assessment service ONLY; never grant to browser accounts.
-- Plaintext arguments must be authenticated decryptions of the matching envelopes.
-- Cipher equality binds the inputs to the snapshot; it does not authenticate plaintext.
-- Internal service actions have no human RolePermission assignments.
INSERT INTO Permission VALUES ('request.assess',NULL,NULL,NULL,NULL,0);
INSERT INTO RequestWorkflowAction VALUES
 ('AssessPass','request.assess','AssessmentCompleted'),
 ('AssessFail','request.assess','AssessmentCompleted');
INSERT INTO RequestWorkflowTransition(ActionCode,FromState,ToState) VALUES
 ('AssessPass','Submitted','PendingReview'),('AssessFail','Submitted','Rejected');
DELIMITER //
-- Internal helper. Call only after rolling back the assessment transaction.
CREATE PROCEDURE sp_record_assessment_failure(IN p_RequestID BIGINT UNSIGNED,
    IN p_ErrorNumber INT, IN p_Reason VARCHAR(40))
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Reason VARCHAR(40);
    DECLARE v_Denied BOOLEAN;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;
    SET v_Reason = CASE p_ErrorNumber
        WHEN 1213 THEN 'DB_DEADLOCK'
        WHEN 1205 THEN 'DB_LOCK_TIMEOUT'
        WHEN 1305 THEN 'INVALID_STATE'
        WHEN 1644 THEN COALESCE(p_Reason, 'INVALID_INPUT')
        ELSE 'DB_ERROR' END;
    SET v_Denied = v_Reason IN ('UNKNOWN_TARGET', 'INVALID_STATE', 'INVALID_INPUT', 'CIPHER_INVALID');
    START TRANSACTION;
    INSERT INTO AuditEvent(EventType, Outcome, ServiceActor, TechnicalAccount,
        SubjectType, SubjectKey, ContextID, ReasonCode)
    VALUES (IF(v_Denied, 'AttemptRejected', 'TransactionFailed'),
        IF(v_Denied, 'Denied', 'Failed'), 'Assessment', SESSION_USER(), 'Attempt',
        CONCAT('AssessRequest/', COALESCE(CAST(p_RequestID AS CHAR), 'none')),
        UUID_TO_BIN(UUID()), v_Reason);
    COMMIT;
END //

-- A trusted worker calls this only when a prepared envelope fails authentication.
CREATE PROCEDURE sp_abort_assessment_cipher()
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Request BIGINT UNSIGNED DEFAULT (@ml_assessment_request);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        SET @ml_assessment_request=NULL;
        RESIGNAL;
    END;
    SET @ml_signed_in_user=NULL,@ml_context=NULL,@@session.timestamp=DEFAULT,@@session.time_zone='+00:00';
    IF v_Request IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Matching prepared assessment required';
    END IF;
    RELEASE SAVEPOINT ml_assessment_ready;
    ROLLBACK;
    SET @ml_assessment_request=NULL;
    CALL sp_record_assessment_failure(v_Request, 1644, 'CIPHER_INVALID');
END //

-- Reserve this connection until finish. No generic SELECT grants are needed.
CREATE PROCEDURE sp_prepare_assessment(IN p_RequestID BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Request BIGINT UNSIGNED DEFAULT NULL;
    DECLARE v_Evaluation BIGINT UNSIGNED DEFAULT NULL;
    DECLARE v_Reason VARCHAR(40) DEFAULT 'INTEGRITY_FAILURE';
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO;
        ROLLBACK;
        SET @ml_assessment_request=NULL;
        BEGIN
            DECLARE CONTINUE HANDLER FOR SQLEXCEPTION SET @ml_audit_failed=1;
            CALL sp_record_assessment_failure(p_RequestID, v_Number, v_Reason);
        END;
        RESIGNAL;
    END;
    SET @ml_signed_in_user=NULL,@ml_context=NULL,@@session.timestamp=DEFAULT,@@session.time_zone='+00:00';
    SET @ml_assessment_request=NULL;
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    CALL sp_lock_policy();
    SELECT RequestID INTO v_Request FROM LoanRequest WHERE RequestID=p_RequestID FOR UPDATE;
    SELECT EvaluationID INTO v_Evaluation FROM RequestEvaluation
      WHERE RequestID=p_RequestID AND EvaluationKind='Submission' AND AttemptNumber=0 FOR UPDATE;
    IF v_Request IS NULL OR v_Evaluation IS NULL THEN
        SET v_Reason = IF(v_Request IS NULL, 'UNKNOWN_TARGET', 'INVALID_STATE');
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Retained submission evaluation required';
    END IF;
    SET @ml_assessment_request=p_RequestID;
    SAVEPOINT ml_assessment_ready;
    SELECT r.SubmittedIncomeCipher, r.SubmittedObligationsCipher, e.PlatformBurdenCipher,
        e.EvaluationID, e.CompletedAt, LOWER(HEX(e.ContextID)) AS ContextHex
      FROM LoanRequest r JOIN RequestEvaluation e USING(RequestID)
      WHERE e.EvaluationID=v_Evaluation;
END //
CREATE PROCEDURE sp_assess_request(IN p_RequestID BIGINT UNSIGNED,
    IN p_IncomeCipher BLOB, IN p_ObligationsCipher BLOB, IN p_BurdenCipher BLOB,
    IN p_Income TEXT, IN p_Obligations TEXT, IN p_Burden TEXT)
SQL SECURITY DEFINER
assessment: BEGIN
    DECLARE v_State VARCHAR(20) DEFAULT NULL;
    DECLARE v_NextState VARCHAR(20) DEFAULT NULL;
    DECLARE v_Event VARCHAR(40);
    DECLARE v_Passed BOOLEAN;
    DECLARE v_Policy VARCHAR(8);
    DECLARE v_Principal DECIMAL(18,2);
    DECLARE v_Term SMALLINT;
    DECLARE v_Evaluation BIGINT UNSIGNED DEFAULT NULL;
    DECLARE v_Context BINARY(16);
    DECLARE v_Completed DATETIME(6);
    DECLARE v_Clear BOOLEAN;
    DECLARE v_Affordable BOOLEAN;
    DECLARE v_Income DECIMAL(18,2);
    DECLARE v_Obligations DECIMAL(18,2);
    DECLARE v_Burden DECIMAL(18,2);
    DECLARE v_Largest DECIMAL(18,2);
    DECLARE v_Reason VARCHAR(1000);
    DECLARE v_Audit BIGINT UNSIGNED;
    DECLARE v_PriorContext BLOB DEFAULT (@ml_context);
    DECLARE v_FailureReason VARCHAR(40) DEFAULT 'INVALID_STATE';
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO;
        ROLLBACK;
        SET @ml_assessment_request=NULL;
        SET @ml_context=v_PriorContext;
        BEGIN
            DECLARE CONTINUE HANDLER FOR SQLEXCEPTION SET @ml_audit_failed=1;
            CALL sp_record_assessment_failure(p_RequestID, v_Number, v_FailureReason);
        END;
        RESIGNAL;
    END;
    SET @ml_signed_in_user=NULL,@ml_context=NULL,@@session.timestamp=DEFAULT,@@session.time_zone='+00:00';
    IF p_RequestID IS NULL OR NOT (p_RequestID <=> @ml_assessment_request) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Matching prepared assessment required';
    END IF;
    RELEASE SAVEPOINT ml_assessment_ready;
    -- Same serialization order as submission; duplicates wait, then read completion.
    CALL sp_lock_policy();
    SELECT RequestState, PolicyCode, Principal, InstallmentCount
      INTO v_State, v_Policy, v_Principal, v_Term
      FROM LoanRequest WHERE RequestID = p_RequestID FOR UPDATE;
    SELECT EvaluationID, ContextID, CompletedAt, NoDelinquencyPass
      INTO v_Evaluation, v_Context, v_Completed, v_Clear
      FROM RequestEvaluation WHERE RequestID = p_RequestID
        AND EvaluationKind = 'Submission' AND AttemptNumber = 0 FOR UPDATE;
    IF v_State IS NULL OR v_Evaluation IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Submitted request and retained evaluation required';
    END IF;
    IF v_Completed IS NOT NULL THEN
        COMMIT;
        SET @ml_assessment_request=NULL;
        -- Replay remains read-only even after the administrator advances the request.
        SELECT EvaluationID, RequestID, Result, AffordabilityPass, NoDelinquencyPass,
            Reason, CompletedAt FROM RequestEvaluation WHERE EvaluationID = v_Evaluation;
        LEAVE assessment;
    END IF;
    IF v_State <> 'Submitted' OR v_Policy IS NULL OR v_Policy <> 'D1' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Assessment requires Submitted under D1';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM LoanRequest r JOIN RequestEvaluation e ON e.RequestID = r.RequestID
        WHERE e.EvaluationID = v_Evaluation AND p_IncomeCipher IS NOT NULL
          AND p_ObligationsCipher IS NOT NULL AND p_BurdenCipher IS NOT NULL
          AND r.SubmittedIncomeCipher = p_IncomeCipher
          AND r.SubmittedObligationsCipher = p_ObligationsCipher
          AND e.PlatformBurdenCipher = p_BurdenCipher) THEN
        SET v_FailureReason = 'CIPHER_INVALID';
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Financial envelopes do not match submission snapshot';
    END IF;
    SET v_FailureReason = 'INVALID_INPUT';
    SET v_Income = fn_money(p_Income), v_Obligations = fn_money(p_Obligations),
        v_Burden = fn_money(p_Burden);
    IF v_Income <= 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Positive retained income required';
    END IF;
    -- BR-13: final installment carries the remainder, not simply rounded average.
    SET v_Largest = v_Principal - FLOOR(v_Principal * 100 / v_Term) * (v_Term - 1) / 100;
    SET v_Affordable = v_Largest + v_Burden + v_Obligations <= v_Income;
    SET v_Reason = CONCAT(IF(v_Affordable, 'AFFORDABILITY_PASS', 'AFFORDABILITY_FAIL'),
        '; ', IF(v_Clear, 'NO_DELINQUENCY', 'DELINQUENCY_PRESENT'));
    SET v_Passed = v_Affordable AND v_Clear;
    SET v_FailureReason = 'INVALID_STATE';
    SELECT t.ToState, a.SuccessEventType INTO v_NextState, v_Event
        FROM RequestWorkflowTransition t JOIN RequestWorkflowAction a USING(ActionCode)
        WHERE t.ActionCode=IF(v_Passed,'AssessPass','AssessFail')
          AND t.FromState=v_State AND t.IsEnabled=1
          AND a.PermissionCode='request.assess';
    -- The rule controls the transition. A bad row must not violate FR-08 or the audit contract.
    IF v_NextState IS NULL OR v_Event <> 'AssessmentCompleted'
       OR (v_Passed AND v_NextState <> 'PendingReview')
       OR (NOT v_Passed AND v_NextState <> 'Rejected') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Assessment transition unavailable';
    END IF;
    SET v_FailureReason = 'INTEGRITY_FAILURE';
    SET v_Completed = UTC_TIMESTAMP(6);
    SET @ml_context=v_Context;
    UPDATE RequestEvaluation SET AffordabilityPass = v_Affordable,
        CompletedAt = v_Completed, Reason = v_Reason WHERE EvaluationID = v_Evaluation;
    UPDATE LoanRequest SET RequestState = v_NextState, RowVersion = RowVersion + 1,
        TerminalReason = IF(NOT v_Passed, v_Reason, NULL) WHERE RequestID = p_RequestID;
    INSERT INTO AuditEvent(EventType, Outcome, ServiceActor, TechnicalAccount,
        SubjectType, SubjectKey, ContextID, ReasonCode)
    VALUES (v_Event, 'Success', 'Assessment', SESSION_USER(),
        'RequestEvaluation', CAST(v_Evaluation AS CHAR), v_Context,
        CASE WHEN NOT v_Clear THEN 'DELINQUENCY_PRESENT'
             WHEN NOT v_Affordable THEN 'AFFORDABILITY_FAIL' ELSE NULL END);
    SET v_Audit = LAST_INSERT_ID();
    INSERT INTO AuditChange(AuditEventID, FieldName, OldValue, NewValue) VALUES
        (v_Audit, 'RequestState', v_State, v_NextState),
        (v_Audit, 'RequestID', NULL, CAST(p_RequestID AS CHAR)),
        (v_Audit, 'AffordabilityPass', NULL, CAST(v_Affordable AS CHAR)),
        (v_Audit, 'NoDelinquencyPass', CAST(v_Clear AS CHAR), CAST(v_Clear AS CHAR)),
        (v_Audit, 'Result', NULL, IF(v_Passed, 'Pass', 'Fail')),
        (v_Audit, 'CompletedAt', NULL, CAST(v_Completed AS CHAR));
    COMMIT;
    SET @ml_context=v_PriorContext;
    SET @ml_assessment_request=NULL;
    SELECT EvaluationID, RequestID, Result, AffordabilityPass, NoDelinquencyPass,
        Reason, CompletedAt FROM RequestEvaluation WHERE EvaluationID = v_Evaluation;
END //
DELIMITER ;
