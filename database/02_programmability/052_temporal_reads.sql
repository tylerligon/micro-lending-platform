-- Internal views and gate. Only the two terminal read procedures receive grants.
-- Request identity and borrower are immutable, and the request delete guard retains
-- every request. A profile is shared by the borrower's requests. Only associate
-- its timeline with requests already covered at the time of the profile version.
CREATE SQL SECURITY DEFINER VIEW v_temporal_changes AS
SELECT f.EventRequestID AS RequestID, f.ProfileUserID,
       f.SourceTable, f.RecordKey, f.HistoryID, f.ValidFrom, f.HistoryOp,
       f.TechnicalAccount, f.VerifiedUserID, f.CorrelationID, f.FieldName, f.OldValue, f.NewValue
FROM v_temporal_fields f
WHERE f.IsChanged=1;

DELIMITER //
CREATE PROCEDURE sp_temporal_scope(OUT p_RoleClass VARCHAR(16), OUT p_Start DATETIME(6))
SQL SECURITY INVOKER
BEGIN
    -- Membership and permission writers acquire the same policy lock.
    CALL sp_lock_policy();
    SELECT r.RoleClass INTO p_RoleClass
    FROM TemporalReaderBinding b
    JOIN `User` u ON u.UserID=b.UserID AND u.AccountStatus='Active'
    JOIN UserRole ur ON ur.UserID=u.UserID AND ur.ActiveMarker=1
    JOIN `Role` r ON r.RoleCode=ur.RoleCode AND r.IsActive=1
    JOIN RolePermission rq ON rq.RoleCode=r.RoleCode AND rq.PermissionCode='request.read' AND rq.ScopeCode='ALL'
    JOIN RolePermission ln ON ln.RoleCode=r.RoleCode AND ln.PermissionCode='loan.read' AND ln.ScopeCode='ALL'
    WHERE b.TechnicalAccount=BINARY USER()
      AND (@ml_temporal_expected_user IS NULL OR b.UserID=@ml_temporal_expected_user)
      AND r.RoleClass IN ('Administrator','Auditor')
    ORDER BY r.RoleClass, r.RoleCode LIMIT 1 FOR SHARE;
    IF p_RoleClass IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Temporal read permission denied';
    END IF;
    SELECT CoverageStart INTO p_Start FROM TemporalCoverage WHERE Singleton=1;
    IF p_Start IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Temporal coverage unavailable';
    END IF;
END //

CREATE PROCEDURE sp_temporal_changes(
    IN p_Request BIGINT UNSIGNED, IN p_Table VARCHAR(32), IN p_Key VARCHAR(128),
    IN p_From DATETIME(6), IN p_Until DATETIME(6), IN p_Technical VARCHAR(288),
    IN p_VerifiedUser BIGINT UNSIGNED
)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Class VARCHAR(16);
    DECLARE v_Start DATETIME(6);
    DECLARE v_Limit BIGINT UNSIGNED DEFAULT 18446744073709551615;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION;
    CALL sp_temporal_scope(v_Class, v_Start);
    -- The web connection opts into a bounded result. This setting conveys no access.
    IF @ml_temporal_row_limit BETWEEN 1 AND 201 THEN
        SET v_Limit=@ml_temporal_row_limit;
    END IF;
    IF p_Request IS NULL AND (p_Table IS NULL OR p_Key IS NULL) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Request or specific table and key required';
    END IF;
    IF p_From<v_Start OR p_Until<=COALESCE(p_From,v_Start) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid window or before temporal coverage';
    END IF;
    SELECT COALESCE(f.RequestID,p_Request) AS RequestID, SourceTable, RecordKey, HistoryID, ValidFrom, HistoryOp,
        TechnicalAccount, VerifiedUserID, BIN_TO_UUID(CorrelationID) AS CorrelationID, FieldName,
        IF(v_Class='Auditor' AND FieldName='TerminalReason', NULL, OldValue) AS OldValue,
        IF(v_Class='Auditor' AND FieldName='TerminalReason', NULL, NewValue) AS NewValue
    FROM v_temporal_changes f
    WHERE (p_Request IS NULL OR f.RequestID=p_Request OR EXISTS (
        SELECT 1 FROM LoanRequestHistory q WHERE q.RequestID=p_Request AND q.BorrowerID=f.ProfileUserID
          AND q.ValidFrom<=f.ValidFrom AND (q.ValidTo IS NULL OR q.ValidTo>f.ValidFrom) AND q.HistoryOp<>'DELETE'))
      AND (p_Table IS NULL OR SourceTable=BINARY p_Table)
      AND (p_Key IS NULL OR RecordKey=BINARY p_Key)
      AND (p_From IS NULL OR ValidFrom>=p_From) AND (p_Until IS NULL OR ValidFrom<p_Until)
      AND (p_Technical IS NULL OR TechnicalAccount=BINARY p_Technical)
      AND (p_VerifiedUser IS NULL OR VerifiedUserID=p_VerifiedUser)
    ORDER BY ValidFrom, SourceTable, HistoryID, FieldName, RequestID
    LIMIT v_Limit;
    COMMIT;
END //

CREATE PROCEDURE sp_temporal_as_of(
    IN p_Request BIGINT UNSIGNED, IN p_Table VARCHAR(32), IN p_Key VARCHAR(128),
    IN p_At DATETIME(6)
)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Class VARCHAR(16);
    DECLARE v_Start DATETIME(6);
    DECLARE v_Limit BIGINT UNSIGNED DEFAULT 18446744073709551615;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION;
    CALL sp_temporal_scope(v_Class, v_Start);
    -- The web connection opts into a bounded result. This setting conveys no access.
    IF @ml_temporal_row_limit BETWEEN 1 AND 201 THEN
        SET v_Limit=@ml_temporal_row_limit;
    END IF;
    IF p_At IS NULL OR p_At<v_Start THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='As-of time required within temporal coverage';
    END IF;
    IF p_Request IS NULL AND (p_Table IS NULL OR p_Key IS NULL) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Request or specific table and key required';
    END IF;
    SELECT COALESCE(f.DirectRequestID, l.RequestID, q.RequestID) AS RequestID,
        f.SourceTable, f.RecordKey, f.HistoryID, f.ValidFrom, f.ValidTo, f.HistoryOp,
        f.TechnicalAccount, f.VerifiedUserID, BIN_TO_UUID(f.CorrelationID) AS CorrelationID,
        f.FieldName, IF(v_Class='Auditor' AND f.FieldName='TerminalReason', NULL, f.NewValue) AS FieldValue
    FROM v_temporal_fields f
    LEFT JOIN LoanHistory l ON l.LoanID=f.ParentLoanID
        AND l.ValidFrom<=p_At AND (l.ValidTo IS NULL OR l.ValidTo>p_At) AND l.HistoryOp<>'DELETE'
    LEFT JOIN LoanRequestHistory q ON q.RequestID=p_Request AND q.BorrowerID=f.ProfileUserID
        AND q.ValidFrom<=p_At AND (q.ValidTo IS NULL OR q.ValidTo>p_At) AND q.HistoryOp<>'DELETE'
    WHERE f.ValidFrom<=p_At AND (f.ValidTo IS NULL OR f.ValidTo>p_At) AND f.HistoryOp<>'DELETE'
      AND (p_Request IS NULL OR p_Request=COALESCE(f.DirectRequestID,l.RequestID,q.RequestID))
      AND (p_Table IS NULL OR f.SourceTable=BINARY p_Table)
      AND (p_Key IS NULL OR f.RecordKey=BINARY p_Key)
    ORDER BY f.SourceTable, f.RecordKey, f.FieldName, RequestID
    LIMIT v_Limit;
    COMMIT;
END //
DELIMITER ;
