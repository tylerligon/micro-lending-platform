-- Release-owned form definitions. Only the build administrator can publish these rows.
CREATE TABLE BorrowerFormField (
    FormCode VARCHAR(16) NOT NULL,
    FieldCode VARCHAR(32) NOT NULL,
    Label VARCHAR(80) NOT NULL,
    FieldType ENUM('text','money','select') NOT NULL,
    IsRequired BOOLEAN NOT NULL,
    MaxLength SMALLINT UNSIGNED,
    MinAmount DECIMAL(18,2),
    MaxAmount DECIMAL(18,2),
    IndicatorCode VARCHAR(32),
    DisplayOrder SMALLINT UNSIGNED NOT NULL,
    PRIMARY KEY (FormCode, FieldCode)
) ENGINE=InnoDB;

CREATE TABLE IndicatorValue (
    IndicatorCode VARCHAR(32) COLLATE utf8mb4_0900_bin NOT NULL,
    ValueCode VARCHAR(16) COLLATE utf8mb4_0900_bin NOT NULL,
    Label VARCHAR(80) NOT NULL,
    DisplayOrder SMALLINT UNSIGNED NOT NULL,
    IsActive BOOLEAN NOT NULL DEFAULT TRUE,
    PRIMARY KEY (IndicatorCode, ValueCode),
    CHECK (IndicatorCode <> 'D1Installments' OR ValueCode IN ('3','6'))
) ENGINE=InnoDB;

INSERT INTO BorrowerFormField VALUES
 ('profile','monthlyIncome','Monthly income','money',1,NULL,0.01,9999999999999999.99,NULL,10),
 ('profile','externalObligations','Monthly obligations outside this platform','money',1,NULL,0,9999999999999999.99,NULL,20),
 ('draft','purpose','Purpose','text',1,1000,NULL,NULL,NULL,10),
 ('draft','principal','Requested principal','money',1,NULL,100,2000,NULL,20),
 ('draft','installmentCount','Installment count','select',1,NULL,NULL,NULL,'D1Installments',30);
INSERT INTO IndicatorValue VALUES
 ('D1Installments','3','3 monthly installments',10,1),
 ('D1Installments','6','6 monthly installments',20,1);

DELIMITER //
-- Membership gates new selections. A retired term remains readable on older requests.
CREATE TRIGGER trg_borrower_term_insert BEFORE INSERT ON LoanRequest FOR EACH ROW
BEGIN
    IF NOT EXISTS (SELECT 1 FROM IndicatorValue WHERE IndicatorCode='D1Installments'
                   AND ValueCode=CAST(NEW.InstallmentCount AS CHAR) AND IsActive=1) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Installment option unavailable';
    END IF;
END //
CREATE TRIGGER trg_borrower_term_update BEFORE UPDATE ON LoanRequest FOR EACH ROW
BEGIN
    IF NEW.InstallmentCount<>OLD.InstallmentCount AND NOT EXISTS (
        SELECT 1 FROM IndicatorValue WHERE IndicatorCode='D1Installments'
        AND ValueCode=CAST(NEW.InstallmentCount AS CHAR) AND IsActive=1) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Installment option unavailable';
    END IF;
END //

CREATE PROCEDURE sp_borrower_workspace(IN p_Request BIGINT UNSIGNED, IN p_Before BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Actor BIGINT UNSIGNED DEFAULT (@ml_signed_in_user);
    DECLARE v_Status VARCHAR(16);
    DECLARE v_Profile BOOLEAN DEFAULT FALSE;
    DECLARE v_Requests BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
    SELECT u.AccountStatus,
        MAX(rp.PermissionCode='profile.edit' AND rp.ScopeCode='SELF'),
        MAX(rp.PermissionCode='request.read' AND rp.ScopeCode='OWN')
    INTO v_Status,v_Profile,v_Requests
    FROM `User` u JOIN UserRole ur USING(UserID) JOIN `Role` r USING(RoleCode)
    JOIN RolePermission rp USING(RoleCode) JOIN Permission p USING(PermissionCode)
    WHERE u.UserID=v_Actor AND ur.ActiveMarker=1 AND r.IsActive=1 AND r.RoleClass='Borrower'
      AND (u.AccountStatus='Active' OR (u.AccountStatus='Restricted' AND p.AllowRestricted=1))
    GROUP BY u.AccountStatus;
    IF v_Status IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied'; END IF;

    SELECT * FROM BorrowerFormField ORDER BY FormCode,DisplayOrder,FieldCode;
    SELECT i.IndicatorCode,i.ValueCode,i.Label FROM IndicatorValue i
    WHERE i.IsActive=1 ORDER BY i.IndicatorCode,i.DisplayOrder,i.ValueCode;
    SELECT DISTINCT t.ActionCode,t.FromState FROM RequestWorkflowTransition t
    JOIN RequestWorkflowAction a USING(ActionCode) JOIN RolePermission rp USING(PermissionCode)
    JOIN UserRole ur USING(RoleCode) JOIN `Role` r USING(RoleCode)
    JOIN Permission p USING(PermissionCode)
    WHERE t.IsEnabled=1 AND r.RoleClass='Borrower' AND r.IsActive=1
      AND (v_Status='Active' OR (v_Status='Restricted' AND p.AllowRestricted=1))
      AND ur.UserID=v_Actor AND ur.ActiveMarker=1
      AND ((t.ActionCode='CreateDraft' AND rp.ScopeCode='SELF')
        OR (t.ActionCode IN ('EditDraft','SubmitRequest','CancelDraft','CancelRequest') AND rp.ScopeCode='OWN'));
    SELECT v_Profile AS CanSaveProfile, v_Requests AS CanReadRequests,
        b.RowVersion,b.MonthlyIncomeCipher,b.ExternalObligationsCipher,
        v_Requests AND v_Status='Active' AND EXISTS (
            SELECT 1 FROM RolePermission rp JOIN UserRole ur USING(RoleCode) JOIN `Role` r USING(RoleCode)
            JOIN RequestWorkflowAction a USING(PermissionCode)
            WHERE a.ActionCode='SubmitRequest' AND rp.ScopeCode='OWN' AND r.RoleClass='Borrower'
              AND r.IsActive=1 AND ur.UserID=v_Actor AND ur.ActiveMarker=1
        ) AS CanResume
    FROM (SELECT 1) AS gate LEFT JOIN BorrowerProfile b ON v_Profile AND b.UserID=v_Actor;
    SELECT q.RequestID,q.Purpose,q.Principal,q.InstallmentCount,i.Label AS TermLabel,q.RequestState,
        s.Description AS StateLabel,q.RowVersion,q.SubmittedAt,e.EvaluationID,e.Result,e.AffordabilityPass,
        e.NoDelinquencyPass,e.CompletedAt
    FROM LoanRequest q JOIN RequestWorkflowState s ON s.StateCode=q.RequestState
    LEFT JOIN IndicatorValue i ON i.IndicatorCode='D1Installments' AND i.ValueCode=CAST(q.InstallmentCount AS CHAR)
    LEFT JOIN RequestEvaluation e ON e.RequestID=q.RequestID AND e.EvaluationKind='Submission' AND e.AttemptNumber=0
    WHERE v_Requests AND q.BorrowerID=v_Actor AND (p_Request IS NULL OR q.RequestID=p_Request)
      AND (p_Before IS NULL OR q.RequestID<p_Before)
    ORDER BY q.RequestID DESC LIMIT 21;
    COMMIT;
END //

CREATE PROCEDURE sp_borrower_resume_assessment(IN p_Request BIGINT UNSIGNED, IN p_Version BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Role VARCHAR(16);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    START TRANSACTION;
    CALL sp_require_permission(@ml_signed_in_user,NULL,'request.submit',p_Request,v_Role);
    IF NOT EXISTS (SELECT 1 FROM LoanRequest q JOIN RequestEvaluation e USING(RequestID)
        WHERE q.RequestID=p_Request AND q.BorrowerID=@ml_signed_in_user
          AND q.RequestState='Submitted' AND e.EvaluationKind='Submission' AND e.AttemptNumber=0
          AND e.CompletedAt IS NULL AND (p_Version=q.RowVersion OR CAST(p_Version AS DECIMAL(20,0))+1=q.RowVersion)) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Stale request version';
    END IF;
    COMMIT;
END //
DELIMITER ;
