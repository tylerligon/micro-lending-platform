-- Install after the entitlement routines and role seeds. Existing notes are retained.
START TRANSACTION;
INSERT INTO Permission (PermissionCode,AdministratorScope,AuditorScope,AllowRestricted)
VALUES ('note.append','ALL',NULL,0), ('note.read','ALL','ALL',0);
INSERT INTO RolePermission (RoleCode,PermissionCode,ScopeCode)
VALUES ('Administrator','note.append','ALL'),
       ('Administrator','note.read','ALL'),
       ('Auditor','note.read','ALL');
COMMIT;

DELIMITER //
CREATE TRIGGER trg_oversight_note_no_update BEFORE UPDATE ON OversightNote FOR EACH ROW
SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Oversight notes are append-only' //

CREATE TRIGGER trg_oversight_note_no_delete BEFORE DELETE ON OversightNote FOR EACH ROW
SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Oversight notes are append-only' //

CREATE PROCEDURE sp_append_note(
    IN p_Actor BIGINT UNSIGNED, IN p_Request BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED,
    IN p_Text LONGTEXT, IN p_Corrects BIGINT UNSIGNED
)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Role VARCHAR(16);
    DECLARE v_Note, v_Target, v_Audit BIGINT UNSIGNED;
    DECLARE v_Created DATETIME(6);
    DECLARE v_Context BINARY(16);
    DECLARE v_Action VARCHAR(64) DEFAULT 'POST /notes';
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        DECLARE v_Reason VARCHAR(40);
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO, v_Message=MESSAGE_TEXT;
        ROLLBACK;
        SET v_Reason=CASE
            WHEN v_Number=1213 THEN 'DB_DEADLOCK'
            WHEN v_Number=1205 THEN 'DB_LOCK_TIMEOUT'
            WHEN v_Number=1644 AND v_Message='Permission denied' THEN 'ROLE_REQUIRED'
            WHEN v_Number=1644 AND v_Message='Unknown note target' THEN 'UNKNOWN_TARGET'
            WHEN v_Number=1644 THEN 'INVALID_INPUT'
            ELSE 'DB_ERROR'
        END;
        BEGIN
            DECLARE CONTINUE HANDLER FOR SQLEXCEPTION SET @ml_audit_failed=1;
            CALL sp_record_failure(p_Actor,v_Action,v_Reason,COALESCE(v_Context,fn_action_context()),v_Number<>1644);
        END;
        RESIGNAL;
    END;

    START TRANSACTION;
    SET v_Context=fn_action_context();
    IF p_Request IS NOT NULL AND p_Loan IS NULL THEN
        SET v_Action=CONCAT(v_Action,' request:',p_Request);
    ELSEIF p_Loan IS NOT NULL AND p_Request IS NULL THEN
        SET v_Action=CONCAT(v_Action,' loan:',p_Loan);
    END IF;
    CALL sp_require_permission(p_Actor,NULL,'note.append',NULL,v_Role);

    IF (p_Request IS NULL)=(p_Loan IS NULL) OR p_Text IS NULL OR CHAR_LENGTH(p_Text)>4000
        OR NOT REGEXP_LIKE(p_Text,'[^[:space:]]') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid note';
    END IF;
    IF p_Request IS NOT NULL THEN
        SELECT RequestID INTO v_Target FROM LoanRequest WHERE RequestID=p_Request FOR SHARE;
    ELSE
        SELECT LoanID INTO v_Target FROM Loan WHERE LoanID=p_Loan FOR SHARE;
    END IF;
    IF v_Target IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Unknown note target';
    END IF;
    -- The original row must already exist. Null-safe comparison distinguishes
    -- a loan note from a request note even when their numeric target IDs match.
    IF p_Corrects IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM OversightNote
        WHERE NoteID=p_Corrects AND RequestID<=>p_Request AND LoanID<=>p_Loan
    ) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Correction must reference a prior note on the same target';
    END IF;

    SET v_Created=UTC_TIMESTAMP(6);
    INSERT INTO OversightNote (RequestID,LoanID,AdministratorID,CreatedAt,NoteText,CorrectsNoteID)
    VALUES (p_Request,p_Loan,p_Actor,v_Created,p_Text,p_Corrects);
    SET v_Note=LAST_INSERT_ID();
    INSERT INTO AuditEvent (EventType,Outcome,ActorUserID,ActingRoleCode,TechnicalAccount,SubjectType,SubjectKey,ContextID)
    VALUES ('NoteAppended','Success',p_Actor,v_Role,SESSION_USER(),'OversightNote',v_Note,v_Context);
    SET v_Audit=LAST_INSERT_ID();
    IF p_Request IS NOT NULL THEN
        INSERT INTO AuditChange VALUES (v_Audit,'RequestID',NULL,p_Request);
    ELSE
        INSERT INTO AuditChange VALUES (v_Audit,'LoanID',NULL,p_Loan);
    END IF;
    IF p_Corrects IS NOT NULL THEN
        INSERT INTO AuditChange VALUES (v_Audit,'CorrectsNoteID',NULL,p_Corrects);
    END IF;
    COMMIT;

    SELECT v_Note AS NoteID, DATE_FORMAT(v_Created,'%Y-%m-%dT%H:%i:%s.%fZ') AS CreatedAt;
END //

CREATE PROCEDURE sp_read_notes(
    IN p_Actor BIGINT UNSIGNED, IN p_Request BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED,
    IN p_After BIGINT UNSIGNED
)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Role VARCHAR(16);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    START TRANSACTION;
    CALL sp_require_permission(p_Actor,NULL,'note.read',NULL,v_Role);
    IF (p_Request IS NULL)=(p_Loan IS NULL) OR p_After IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid note history target or cursor';
    END IF;
    SELECT EXISTS (
        SELECT 1 FROM UserRole ur JOIN `Role` r USING (RoleCode)
        JOIN RolePermission rp USING (RoleCode)
        WHERE ur.UserID=p_Actor AND ur.ActiveMarker=1 AND r.IsActive=1
          AND r.RoleClass='Administrator' AND rp.PermissionCode='note.append' AND rp.ScopeCode='ALL'
    ) AS CanAppend;
    SELECT NoteID,RequestID,LoanID,AdministratorID,CorrectsNoteID,
           DATE_FORMAT(CreatedAt,'%Y-%m-%dT%H:%i:%s.%fZ') AS CreatedAt,
           HEX(NoteText) AS NoteTextHex
    FROM OversightNote
    WHERE NoteID>p_After AND (RequestID=p_Request OR LoanID=p_Loan)
    ORDER BY NoteID
    LIMIT 51;
    COMMIT;
END //
DELIMITER ;
