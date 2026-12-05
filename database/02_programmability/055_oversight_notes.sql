START TRANSACTION;
INSERT INTO Permission (PermissionCode,AdministratorScope,AuditorScope,AllowRestricted) VALUES
    ('note.append','ALL',NULL,0), ('note.read','ALL','ALL',0);
INSERT INTO RolePermission (RoleCode,PermissionCode,ScopeCode) VALUES
    ('Administrator','note.append','ALL'), ('Administrator','note.read','ALL'), ('Auditor','note.read','ALL');
COMMIT;

DELIMITER //
CREATE TRIGGER trg_oversight_note_fixed_update BEFORE UPDATE ON OversightNote FOR EACH ROW
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Oversight notes are append-only' //
CREATE TRIGGER trg_oversight_note_fixed_delete BEFORE DELETE ON OversightNote FOR EACH ROW
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Oversight notes are append-only' //

CREATE PROCEDURE sp_append_note(IN p_Request BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED,
    IN p_Text TEXT, IN p_Corrects BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Actor BIGINT UNSIGNED DEFAULT (@ml_signed_in_user);
    DECLARE v_Role VARCHAR(16);
    DECLARE v_Note,v_Audit BIGINT UNSIGNED;
    DECLARE v_Time DATETIME(6);
    DECLARE v_Context BINARY(16);
    DECLARE v_Reason VARCHAR(40) DEFAULT 'ROLE_REQUIRED';
    DECLARE v_Started,v_Failed BOOLEAN DEFAULT FALSE;
    DECLARE v_Errno INT;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        GET STACKED DIAGNOSTICS CONDITION 1 v_Errno=MYSQL_ERRNO;
        IF v_Started THEN
            ROLLBACK;
            SET v_Reason=CASE v_Errno WHEN 1205 THEN 'DB_LOCK_TIMEOUT' WHEN 1213 THEN 'DB_DEADLOCK'
                WHEN 1644 THEN v_Reason ELSE 'DB_ERROR' END;
            SET v_Failed=v_Errno<>1644 OR v_Reason='INTEGRITY_FAILURE';
            BEGIN
                DECLARE EXIT HANDLER FOR SQLEXCEPTION
                    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Oversight note failure audit unavailable';
                CALL sp_record_failure(v_Actor,CONCAT('AppendNote/',
                    IF(p_Request IS NULL,'Loan/','Request/'),
                    COALESCE(CAST(COALESCE(p_Request,p_Loan) AS CHAR),'none')),v_Reason,v_Context,v_Failed);
            END;
        END IF;
        RESIGNAL;
    END;

    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SET v_Started=TRUE,v_Context=fn_action_context();
    CALL sp_require_permission(v_Actor,NULL,'note.append',NULL,v_Role);
    IF NOT EXISTS (SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Administrator') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;

    SET v_Reason='INVALID_INPUT';
    IF (p_Request IS NULL)=(p_Loan IS NULL) OR p_Text IS NULL
        OR CHAR_LENGTH(p_Text)>4000 OR NOT REGEXP_LIKE(p_Text,'[^[:space:]]') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='One oversight target and a nonblank note are required';
    END IF;
    IF NOT fn_lending_text_valid('noteAppend','noteText',p_Text) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Note fails current form definition';
    END IF;
    SET v_Reason='UNKNOWN_TARGET';
    IF (p_Request IS NOT NULL AND NOT EXISTS (SELECT 1 FROM LoanRequest WHERE RequestID=p_Request))
        OR (p_Loan IS NOT NULL AND NOT EXISTS (SELECT 1 FROM Loan WHERE LoanID=p_Loan)) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Oversight target unavailable';
    END IF;

    SET v_Time=fn_temporal_utc(),v_Reason='INVALID_INPUT';
    IF p_Corrects IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM OversightNote
        WHERE NoteID=p_Corrects AND RequestID <=> p_Request AND LoanID <=> p_Loan AND CreatedAt<=v_Time
    ) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Correction must reference an earlier note on the same target';
    END IF;

    SET v_Reason='INTEGRITY_FAILURE';
    INSERT INTO OversightNote (RequestID,LoanID,AdministratorID,CreatedAt,NoteText,CorrectsNoteID)
    VALUES (p_Request,p_Loan,v_Actor,v_Time,p_Text,p_Corrects);
    SET v_Note=LAST_INSERT_ID();
    INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,TechnicalAccount,
        SubjectType,SubjectKey,ContextID)
    VALUES (v_Time,'NoteAppended','Success',v_Actor,v_Role,SESSION_USER(),'OversightNote',v_Note,v_Context);
    SET v_Audit=LAST_INSERT_ID();
    INSERT INTO AuditChange (AuditEventID,FieldName,NewValue)
    VALUES (v_Audit,IF(p_Request IS NULL,'LoanID','RequestID'),COALESCE(p_Request,p_Loan)),
           (v_Audit,'CorrectsNoteID',p_Corrects);
    COMMIT;
    SET v_Started=FALSE;
    SELECT CAST(v_Note AS CHAR) AS noteID,v_Time AS createdAt;
END //

CREATE PROCEDURE sp_oversight_notes(IN p_Request BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED,
    IN p_Before BIGINT UNSIGNED)
SQL SECURITY DEFINER
notes_page: BEGIN
    DECLARE v_CanRead,v_CanAppend BOOLEAN;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
    SELECT COALESCE(MAX(rp.PermissionCode='note.read'),0),
           COALESCE(MAX(rp.PermissionCode='note.append' AND r.RoleClass='Administrator'),0)
      INTO v_CanRead,v_CanAppend
    FROM `User` u JOIN UserRole ur USING(UserID) JOIN `Role` r USING(RoleCode)
    JOIN RolePermission rp USING(RoleCode)
    WHERE u.UserID=@ml_signed_in_user AND u.AccountStatus='Active' AND ur.ActiveMarker=1 AND r.IsActive=1
      AND r.RoleClass IN ('Administrator','Auditor') AND rp.ScopeCode='ALL'
      AND rp.PermissionCode IN ('note.read','note.append');
    IF NOT v_CanRead THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
    SELECT v_CanAppend AS CanAppend;
    IF p_Request IS NULL AND p_Loan IS NULL AND p_Before IS NULL THEN
        COMMIT;
        LEAVE notes_page;
    END IF;
    IF (p_Request IS NULL)=(p_Loan IS NULL) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Exactly one oversight target is required';
    END IF;
    IF (p_Request IS NOT NULL AND NOT EXISTS (SELECT 1 FROM LoanRequest WHERE RequestID=p_Request))
        OR (p_Loan IS NOT NULL AND NOT EXISTS (SELECT 1 FROM Loan WHERE LoanID=p_Loan)) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Oversight target unavailable';
    END IF;

    -- Encode free text for the Lending MySQL XML transport.
    SELECT CAST(n.NoteID AS CHAR) AS noteID,CAST(n.AdministratorID AS CHAR) AS administratorID,
        n.CreatedAt AS createdAt,HEX(n.NoteText) AS noteText,CAST(n.CorrectsNoteID AS CHAR) AS correctsNoteID
    FROM OversightNote n
    WHERE n.RequestID <=> p_Request AND n.LoanID <=> p_Loan AND (p_Before IS NULL OR n.NoteID<p_Before)
    ORDER BY n.NoteID DESC LIMIT 21;
    COMMIT;
END //
DELIMITER ;
