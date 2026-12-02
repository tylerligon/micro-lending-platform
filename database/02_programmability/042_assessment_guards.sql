-- BR-06/21: the submission evidence cannot be rewritten by later operations.
DELIMITER //
CREATE TRIGGER trg_submission_evaluation_frozen BEFORE UPDATE ON RequestEvaluation
FOR EACH ROW
BEGIN
 IF OLD.EvaluationKind = 'Submission' AND (
    NOT (NEW.RequestID <=> OLD.RequestID) OR NOT (NEW.EvaluationID <=> OLD.EvaluationID)
    OR NOT (NEW.EvaluationKind <=> OLD.EvaluationKind)
    OR NOT (NEW.AttemptNumber <=> OLD.AttemptNumber)
    OR NOT (NEW.EvaluatedAt <=> OLD.EvaluatedAt)
    OR NOT (NEW.PlatformBurdenCipher <=> OLD.PlatformBurdenCipher)
    OR NOT (NEW.NoDelinquencyPass <=> OLD.NoDelinquencyPass)
    OR NOT (NEW.ContextID <=> OLD.ContextID)
    OR NEW.AdministratorID IS NOT NULL OR NEW.Decision IS NOT NULL OR NEW.DecidedAt IS NOT NULL
    OR (OLD.CompletedAt IS NOT NULL AND (
        NOT (NEW.CompletedAt <=> OLD.CompletedAt)
        OR NOT (NEW.AffordabilityPass <=> OLD.AffordabilityPass)
        OR NOT (BINARY NEW.Reason <=> BINARY OLD.Reason)))) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Retained submission assessment is immutable';
 END IF;
 IF NEW.EvaluationKind = 'Submission' AND NEW.CompletedAt IS NOT NULL
    AND (NEW.AffordabilityPass IS NULL OR NEW.Reason IS NULL OR TRIM(NEW.Reason) = '') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Completed assessment requires condition and reasons';
 END IF;
END //
CREATE TRIGGER trg_submission_evaluation_retained BEFORE DELETE ON RequestEvaluation
FOR EACH ROW
BEGIN
 IF OLD.EvaluationKind = 'Submission' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Submission assessment history must be retained';
 END IF;
END //
DELIMITER ;
