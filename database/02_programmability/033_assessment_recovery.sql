-- Submitted requests with retained evaluations are the durable recovery queue.
CREATE INDEX ix_request_assessment_recovery ON LoanRequest (RequestState, RequestID);

DELIMITER //
CREATE PROCEDURE sp_pending_assessment_requests(
    IN p_After BIGINT UNSIGNED, IN p_Through BIGINT UNSIGNED)
READS SQL DATA SQL SECURITY DEFINER
BEGIN
    DECLARE v_Through BIGINT UNSIGNED DEFAULT p_Through;
    IF v_Through IS NULL THEN
        SELECT COALESCE(MAX(RequestID),0) INTO v_Through FROM LoanRequest;
    END IF;
    SELECT v_Through AS ThroughRequestID;
    -- Let the immediate post-commit worker try first. The fixed upper bound
    -- lets a sweep finish even if more submissions arrive while it runs.
    SELECT q.RequestID
    FROM LoanRequest q JOIN RequestEvaluation e USING (RequestID)
    WHERE q.RequestState='Submitted' AND q.RequestID>p_After AND q.RequestID<=v_Through
      AND e.EvaluationKind='Submission' AND e.AttemptNumber=0 AND e.CompletedAt IS NULL
      AND e.EvaluatedAt<=UTC_TIMESTAMP(6)-INTERVAL 10 SECOND
    ORDER BY q.RequestID LIMIT 20;
END //
DELIMITER ;
