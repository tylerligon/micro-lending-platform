START TRANSACTION;
INSERT INTO Permission (PermissionCode,AdministratorScope,AllowRestricted)
VALUES ('loan.evaluate','ALL',0);
INSERT INTO RolePermission (RoleCode,PermissionCode,ScopeCode)
VALUES ('Administrator','loan.evaluate','ALL');
COMMIT;

DELIMITER //
-- Internal writer. Repayment and credit already serialize against the same policy lock.
CREATE PROCEDURE sp_observe_delinquency(IN p_Loan BIGINT UNSIGNED, IN p_Scheduled BOOLEAN)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Actor BIGINT UNSIGNED DEFAULT (IF(p_Scheduled,NULL,@ml_signed_in_user));
    DECLARE v_Role,v_State,v_Previous,v_Condition VARCHAR(16);
    DECLARE v_Time,v_Last DATETIME(6);
    DECLARE v_Oldest DATE;
    DECLARE v_Outstanding,v_Overdue,v_Principal,v_Scheduled,v_Min DECIMAL(18,2);
    DECLARE v_Term,v_Count INT;
    DECLARE v_Audit BIGINT UNSIGNED;
    DECLARE v_Context BINARY(16);
    DECLARE v_PriorContext LONGBLOB DEFAULT (@ml_context);
    DECLARE v_Reason VARCHAR(40) DEFAULT 'ROLE_REQUIRED';
    DECLARE v_Errno INT;
    DECLARE v_Started,v_Evaluated,v_Changed,v_Failed BOOLEAN DEFAULT FALSE;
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
                BEGIN
                    ROLLBACK;
                    SET @ml_context=v_PriorContext;
                    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Delinquency failure audit unavailable';
                END;
                START TRANSACTION;
                INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,ServiceActor,
                    TechnicalAccount,SubjectType,SubjectKey,ContextID,ReasonCode)
                VALUES (fn_temporal_utc(),IF(v_Failed,'TransactionFailed','AttemptRejected'),
                    IF(v_Failed,'Failed','Denied'),(SELECT UserID FROM `User` WHERE UserID=v_Actor),
                    v_Role,IF(p_Scheduled,'Delinquency',NULL),SESSION_USER(),'Attempt',
                    CONCAT('EvaluateDelinquency/',COALESCE(CAST(p_Loan AS CHAR),'none')),v_Context,v_Reason);
                COMMIT;
            END;
        END IF;
        SET @ml_context=v_PriorContext;
        RESIGNAL;
    END;

    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SET v_Started=TRUE,v_Context=fn_action_context(),@ml_context=v_Context;
    CALL sp_lock_policy();
    IF p_Scheduled THEN
        IF @ml_signed_in_user IS NOT NULL THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
        END IF;
    ELSE
        CALL sp_require_permission(v_Actor,NULL,'loan.evaluate',p_Loan,v_Role);
        IF NOT EXISTS (SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Administrator') THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
        END IF;
    END IF;

    SET v_Reason='UNKNOWN_TARGET';
    SELECT l.LoanState,l.ObservedCondition,l.LastEvaluatedAt,q.Principal,q.InstallmentCount
      INTO v_State,v_Previous,v_Last,v_Principal,v_Term
    FROM Loan l JOIN LoanRequest q USING(RequestID) WHERE l.LoanID=p_Loan FOR UPDATE;
    IF v_State IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Loan unavailable';
    END IF;

    SET v_Time=fn_temporal_utc(),v_Reason='INTEGRITY_FAILURE';
    SELECT COUNT(*),COALESCE(SUM(s.ScheduledPrincipal),0),MIN(b.RemainingPrincipal),
           COALESCE(SUM(b.RemainingPrincipal),0),
           COALESCE(SUM(IF(s.DueDate<DATE(v_Time) AND b.RemainingPrincipal>0,b.RemainingPrincipal,0)),0),
           MIN(IF(s.DueDate<DATE(v_Time) AND b.RemainingPrincipal>0,s.DueDate,NULL))
      INTO v_Count,v_Scheduled,v_Min,v_Outstanding,v_Overdue,v_Oldest
    FROM Installment s JOIN v_installment_remaining b USING(LoanID,InstallmentNumber,DueDate)
    WHERE s.LoanID=p_Loan;
    IF v_Count<>v_Term OR v_Scheduled<>v_Principal OR v_Min<0
       OR (v_State='Repaid')<>(v_Outstanding=0) OR v_Time<v_Last THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Delinquency observation integrity failure';
    END IF;
    SET v_Condition=IF(v_Overdue>0,'Delinquent','Current');
    IF v_State='Active' AND (NOT p_Scheduled OR v_Last<DATE(v_Time)) THEN
        SET v_Evaluated=TRUE,v_Changed=v_Previous<>v_Condition;
        IF v_Changed OR v_Time<>v_Last THEN
            UPDATE Loan SET ObservedCondition=v_Condition,LastEvaluatedAt=v_Time WHERE LoanID=p_Loan;
        END IF;
        IF v_Changed THEN
            INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ServiceActor,InitiatingUserID,
                TechnicalAccount,SubjectType,SubjectKey,ContextID)
            VALUES (v_Time,'DelinquencyChanged','Success','Delinquency',v_Actor,SESSION_USER(),
                'Loan',p_Loan,v_Context);
            SET v_Audit=LAST_INSERT_ID();
            INSERT INTO AuditChange (AuditEventID,FieldName,OldValue,NewValue) VALUES
                (v_Audit,'ObservedCondition',v_Previous,v_Condition),
                (v_Audit,'LastEvaluatedAt',v_Last,v_Time),
                (v_Audit,'OverduePrincipal',NULL,v_Overdue),
                (v_Audit,'OldestOverdueDueDate',NULL,v_Oldest);
        END IF;
        SET v_Last=v_Time;
    END IF;
    COMMIT;
    SET v_Started=FALSE,@ml_context=v_PriorContext;

    SELECT CAST(p_Loan AS CHAR) AS loanID,v_State AS loanState,v_Time AS asOf,v_Last AS lastEvaluatedAt,
        v_Condition AS `condition`,v_Overdue AS overduePrincipal,v_Oldest AS oldestOverdueDueDate,
        COALESCE(DATEDIFF(DATE(v_Time),v_Oldest),0) AS daysPastDue,v_Outstanding AS outstandingPrincipal,
        v_Evaluated AS evaluated,v_Changed AS conditionChanged;
END //

CREATE PROCEDURE sp_evaluate_delinquency(IN p_Loan BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    CALL sp_observe_delinquency(p_Loan,FALSE);
END //

CREATE PROCEDURE sp_due_delinquency_loans(IN p_After BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Today DATE DEFAULT (DATE(fn_temporal_utc()));
    SELECT LoanID FROM Loan
    WHERE LoanID>p_After AND LoanState='Active' AND LastEvaluatedAt<v_Today
    ORDER BY LoanID LIMIT 50;
END //

CREATE PROCEDURE sp_run_due_delinquency(IN p_Loan BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    SET @ml_signed_in_user=NULL,@ml_context=NULL;
    CALL sp_observe_delinquency(p_Loan,TRUE);
END //
DELIMITER ;
