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
-- Reserve this connection until finish. No generic SELECT grants are needed.
CREATE PROCEDURE sp_prepare_assessment(IN p_RequestID BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Request BIGINT UNSIGNED DEFAULT NULL;
    DECLARE v_Evaluation BIGINT UNSIGNED DEFAULT NULL;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        SET @ml_assessment_request=NULL;
        RESIGNAL;
    END;
    SET @ml_assessment_request=NULL;
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    CALL sp_lock_policy();
    SELECT RequestID INTO v_Request FROM LoanRequest WHERE RequestID=p_RequestID FOR UPDATE;
    SELECT EvaluationID INTO v_Evaluation FROM RequestEvaluation
      WHERE RequestID=p_RequestID AND EvaluationKind='Submission' AND AttemptNumber=0 FOR UPDATE;
    IF v_Request IS NULL OR v_Evaluation IS NULL THEN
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
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        SET @ml_assessment_request=NULL;
        SET @ml_context=v_PriorContext;
        -- A failure event is a separate transaction, never partial success evidence.
        BEGIN
            DECLARE CONTINUE HANDLER FOR SQLEXCEPTION SET @ml_audit_failed = 1;
            START TRANSACTION;
            INSERT INTO AuditEvent(EventType, Outcome, ServiceActor, TechnicalAccount,
                SubjectType, SubjectKey, ContextID, ReasonCode)
            VALUES ('TransactionFailed', 'Failed', 'Assessment', SESSION_USER(),
                'Attempt', 'sp_assess_request', UUID_TO_BIN(UUID()), 'DB_ERROR');
            COMMIT;
        END;
        RESIGNAL;
    END;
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
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Financial envelopes do not match submission snapshot';
    END IF;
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
    SET v_State = IF(v_Affordable AND v_Clear, 'PendingReview', 'Rejected');
    IF NOT EXISTS (SELECT 1 FROM RequestWorkflowTransition t
        JOIN RequestWorkflowAction a USING(ActionCode)
        WHERE t.ActionCode=IF(v_State='PendingReview','AssessPass','AssessFail')
          AND t.FromState='Submitted' AND t.ToState=v_State AND t.IsEnabled=1
          AND a.SuccessEventType='AssessmentCompleted' AND a.PermissionCode='request.assess') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Assessment transition unavailable';
    END IF;
    SET v_Completed = UTC_TIMESTAMP(6);
    SET @ml_context=v_Context;
    UPDATE RequestEvaluation SET AffordabilityPass = v_Affordable,
        CompletedAt = v_Completed, Reason = v_Reason WHERE EvaluationID = v_Evaluation;
    UPDATE LoanRequest SET RequestState = v_State, RowVersion = RowVersion + 1,
        TerminalReason = IF(v_State = 'Rejected', v_Reason, NULL) WHERE RequestID = p_RequestID;
    INSERT INTO AuditEvent(EventType, Outcome, ServiceActor, TechnicalAccount,
        SubjectType, SubjectKey, ContextID, ReasonCode)
    VALUES ('AssessmentCompleted', 'Success', 'Assessment', SESSION_USER(),
        'LoanRequest', CAST(p_RequestID AS CHAR), v_Context,
        CASE WHEN NOT v_Clear THEN 'DELINQUENCY_PRESENT'
             WHEN NOT v_Affordable THEN 'AFFORDABILITY_FAIL' ELSE NULL END);
    SET v_Audit = LAST_INSERT_ID();
    INSERT INTO AuditChange(AuditEventID, FieldName, OldValue, NewValue) VALUES
        (v_Audit, 'RequestState', 'Submitted', v_State),
        (v_Audit, 'EvaluationID', NULL, CAST(v_Evaluation AS CHAR)),
        (v_Audit, 'AffordabilityPass', NULL, CAST(v_Affordable AS CHAR)),
        (v_Audit, 'NoDelinquencyPass', CAST(v_Clear AS CHAR), CAST(v_Clear AS CHAR)),
        (v_Audit, 'Result', NULL, IF(v_State = 'PendingReview', 'Pass', 'Fail')),
        (v_Audit, 'CompletedAt', NULL, CAST(v_Completed AS CHAR)),
        (v_Audit, 'TerminalReason', NULL, IF(v_State = 'Rejected', v_Reason, NULL));
    COMMIT;
    SET @ml_context=v_PriorContext;
    SET @ml_assessment_request=NULL;
    SELECT EvaluationID, RequestID, Result, AffordabilityPass, NoDelinquencyPass,
        Reason, CompletedAt FROM RequestEvaluation WHERE EvaluationID = v_Evaluation;
END //
DELIMITER ;
