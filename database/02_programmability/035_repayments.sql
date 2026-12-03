-- Install once after the reference roles and permissions exist. Runtime receives
-- EXECUTE on sp_post_repayment only. No client DML is needed for this command.
START TRANSACTION;
INSERT INTO Permission (PermissionCode, BorrowerScope, AllowRestricted)
VALUES ('repayment.post', 'OWN', 1);
INSERT INTO RolePermission (RoleCode, PermissionCode, ScopeCode)
VALUES ('Borrower', 'repayment.post', 'OWN');
COMMIT;

DELIMITER //
CREATE TRIGGER trg_installment_fixed_update BEFORE UPDATE ON Installment FOR EACH ROW
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable installment' //
CREATE TRIGGER trg_installment_fixed_delete BEFORE DELETE ON Installment FOR EACH ROW
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable installment' //
CREATE TRIGGER trg_installment_number BEFORE INSERT ON Installment FOR EACH ROW
BEGIN
    IF NEW.InstallmentNumber > (SELECT q.InstallmentCount FROM Loan l JOIN LoanRequest q USING(RequestID)
                                WHERE l.LoanID=NEW.LoanID) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Installment outside agreed term';
    END IF;
END //
CREATE TRIGGER trg_repayment_fixed_update BEFORE UPDATE ON Repayment FOR EACH ROW
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable repayment' //
CREATE TRIGGER trg_repayment_fixed_delete BEFORE DELETE ON Repayment FOR EACH ROW
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable repayment' //
CREATE TRIGGER trg_allocation_fixed_update BEFORE UPDATE ON RepaymentAllocation FOR EACH ROW
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable allocation' //
CREATE TRIGGER trg_allocation_fixed_delete BEFORE DELETE ON RepaymentAllocation FOR EACH ROW
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable allocation' //
CREATE TRIGGER trg_receipt_set_once BEFORE UPDATE ON OperationReceipt FOR EACH ROW
BEGIN
    IF OLD.ReceiptSnapshot IS NOT NULL OR NEW.ReceiptSnapshot IS NULL
       OR OLD.OperationID <> NEW.OperationID OR OLD.CallerUserID <> NEW.CallerUserID
       OR OLD.OperationReference <> NEW.OperationReference OR OLD.ActionCode <> NEW.ActionCode THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable operation receipt';
    END IF;
END //
CREATE TRIGGER trg_receipt_fixed_delete BEFORE DELETE ON OperationReceipt FOR EACH ROW
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable operation receipt' //
CREATE TRIGGER trg_loan_fixed_terms BEFORE UPDATE ON Loan FOR EACH ROW
BEGIN
    IF NEW.RequestID <> OLD.RequestID OR NEW.LoanID <> OLD.LoanID OR NEW.ActivatedAt <> OLD.ActivatedAt
       OR (OLD.LoanState='Repaid' AND (NEW.LoanState <> OLD.LoanState OR NOT (NEW.CompletedAt <=> OLD.CompletedAt))) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Immutable loan terms or completion';
    END IF;
END //

-- Each allocation is visible to its own AFTER trigger. Other repayments on a
-- freshly seeded loan may still lack allocations while a bulk seed is loading.
CREATE TRIGGER trg_allocation_after_insert AFTER INSERT ON RepaymentAllocation FOR EACH ROW
BEGIN
    DECLARE v_Principal, v_Scheduled, v_MinRemaining, v_Remaining, v_Posted DECIMAL(18,2);
    DECLARE v_Count, v_Term, v_Under, v_Over INT;
    DECLARE v_Operation, v_Initiator, v_Audit BIGINT UNSIGNED;
    DECLARE v_Time DATETIME(6);
    DECLARE v_Condition VARCHAR(16);

    SELECT q.Principal,q.InstallmentCount,l.ObservedCondition,r.PostedAt,r.OperationID,o.CallerUserID
      INTO v_Principal,v_Term,v_Condition,v_Time,v_Operation,v_Initiator
    FROM Loan l JOIN LoanRequest q USING(RequestID) JOIN Repayment r USING(LoanID)
    JOIN OperationReceipt o ON o.OperationID=r.OperationID AND o.CallerUserID=q.BorrowerID
                           AND o.ActionCode='PostRepayment'
    WHERE r.LoanID=NEW.LoanID AND r.RepaymentNumber=NEW.RepaymentNumber AND l.LoanState='Active';
    IF v_Operation IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid allocation parent'; END IF;

    SELECT COUNT(*), SUM(i.ScheduledPrincipal), MIN(b.RemainingPrincipal), SUM(b.RemainingPrincipal)
      INTO v_Count,v_Scheduled,v_MinRemaining,v_Remaining
    FROM Installment i JOIN v_installment_remaining b USING(LoanID,InstallmentNumber) WHERE i.LoanID=NEW.LoanID;
    SELECT SUM(p.Amount), SUM(p.Allocated < p.Amount), SUM(p.Allocated > p.Amount)
      INTO v_Posted,v_Under,v_Over FROM (
        SELECT r.Amount, COALESCE(SUM(a.AllocatedPrincipal),0) AS Allocated
        FROM Repayment r LEFT JOIN RepaymentAllocation a USING(LoanID,RepaymentNumber)
        WHERE r.LoanID=NEW.LoanID GROUP BY r.RepaymentNumber,r.Amount
    ) p;
    IF v_MinRemaining < 0 OR v_Over > 0 OR v_Posted > v_Principal THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Allocation exceeds obligation';
    END IF;
    IF v_Count=v_Term AND v_Term IN (3,6) AND v_Scheduled=v_Principal
       AND v_Under=0 AND v_Remaining=0 AND v_Posted=v_Principal THEN
        UPDATE Loan SET LoanState='Repaid', CompletedAt=v_Time, ObservedCondition='Current', LastEvaluatedAt=v_Time
        WHERE LoanID=NEW.LoanID AND LoanState='Active';
        IF ROW_COUNT() <> 1 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid completion'; END IF;
        INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ServiceActor,InitiatingUserID,TechnicalAccount,
                               SubjectType,SubjectKey,ContextID,OperationID)
        VALUES (v_Time,'LoanCompleted','Success','RepaymentCompletion',v_Initiator,SESSION_USER(),
                'Loan',NEW.LoanID,fn_action_context(),v_Operation);
        SET v_Audit=LAST_INSERT_ID();
        INSERT INTO AuditChange (AuditEventID,FieldName,OldValue,NewValue) VALUES
            (v_Audit,'LoanState','Active','Repaid'), (v_Audit,'CompletedAt',NULL,v_Time),
            (v_Audit,'ObservedCondition',v_Condition,'Current');
    END IF;
END //

CREATE PROCEDURE sp_post_repayment(IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16),
    IN p_Loan BIGINT UNSIGNED, IN p_Amount TEXT, IN p_Reference TEXT)
SQL SECURITY DEFINER
posting: BEGIN
    DECLARE v_Context BINARY(16);
    DECLARE v_PreviousContext LONGBLOB DEFAULT @ml_context;
    DECLARE v_Role,v_State,v_Condition,v_NewCondition VARCHAR(16);
    DECLARE v_Request,v_Owner,v_Operation,v_Audit BIGINT UNSIGNED;
    DECLARE v_Term,v_Count,v_Number,v_Installment INT UNSIGNED;
    DECLARE v_Action VARCHAR(20);
    DECLARE v_Snapshot MEDIUMBLOB;
    DECLARE v_Allocations JSON DEFAULT (JSON_ARRAY());
    DECLARE v_Principal,v_Amount,v_Scheduled,v_Before,v_After,v_Posted,v_Left,v_Part,v_Balance DECIMAL(18,2);
    DECLARE v_PreOverdue,v_Overdue DECIMAL(18,2);
    DECLARE v_PreOldest,v_Oldest DATE;
    DECLARE v_Time,v_LastEvaluated DATETIME(6);
    DECLARE v_Zone VARCHAR(64) DEFAULT @@session.time_zone;
    DECLARE v_Reason VARCHAR(40) DEFAULT 'INTEGRITY_FAILURE';
    DECLARE v_Errno INT;
    DECLARE v_Started BOOLEAN DEFAULT FALSE;
    DECLARE v_Reference VARCHAR(64);
    DECLARE v_Done BOOLEAN DEFAULT FALSE;
    DECLARE unpaid CURSOR FOR SELECT InstallmentNumber, RemainingPrincipal FROM v_installment_remaining
        WHERE LoanID=p_Loan AND RemainingPrincipal>0 ORDER BY DueDate,InstallmentNumber;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        GET STACKED DIAGNOSTICS CONDITION 1 v_Errno=MYSQL_ERRNO;
        IF v_Started THEN
            ROLLBACK;
            SET @ml_context=v_PreviousContext;
            SET v_Reason=CASE v_Errno WHEN 1213 THEN 'DB_DEADLOCK' WHEN 1205 THEN 'DB_LOCK_TIMEOUT'
                          WHEN 1644 THEN v_Reason ELSE 'DB_ERROR' END;
            BEGIN
                DECLARE EXIT HANDLER FOR SQLEXCEPTION
                BEGIN
                    ROLLBACK;
                    SET SESSION time_zone=v_Zone;
                    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Repayment failure audit unavailable';
                END;
                START TRANSACTION;
                INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,TechnicalAccount,
                                        SubjectType,SubjectKey,ContextID,AttemptedOperationReference,ReasonCode)
                SELECT SYSDATE(6), IF(f.Failed,'TransactionFailed','AttemptRejected'),IF(f.Failed,'Failed','Denied'),
                       (SELECT UserID FROM `User` WHERE UserID=COALESCE(@ml_signed_in_user,p_Actor)),v_Role,SESSION_USER(),'Attempt',
                       CONCAT('PostRepayment/',COALESCE(CAST(p_Loan AS CHAR),'none')),v_Context,v_Reference,v_Reason
                FROM (SELECT v_Reason IN ('INTEGRITY_FAILURE','DB_DEADLOCK','DB_LOCK_TIMEOUT','DB_ERROR') AS Failed) f;
                COMMIT;
            END;
            SET SESSION time_zone=v_Zone;
        END IF;
        RESIGNAL;
    END;

    -- SET TRANSACTION rejects an enclosing transaction before START could commit it.
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SET v_Started=TRUE, v_Context=UUID_TO_BIN(UUID());
    SET SESSION time_zone='+00:00';
    SET v_Context=fn_action_context();
    SET @ml_context=v_Context;
    SET v_Reason='INVALID_INPUT';
    IF p_Reference IS NULL OR CHAR_LENGTH(p_Reference) NOT BETWEEN 1 AND 64
       OR REGEXP_LIKE(p_Reference,'[^A-Za-z0-9_-]','c') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid operation reference';
    END IF;
    SET v_Reference=p_Reference;
    SET v_Amount=fn_money(p_Amount);
    IF v_Amount<=0 OR REGEXP_LIKE(p_Amount,'[^0-9.]','c') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Positive cent amount required';
    END IF;

    CALL sp_lock_policy();
    SELECT UserID INTO v_Owner FROM `User` WHERE UserID=p_Actor FOR UPDATE;
    SET v_Reason='ROLE_REQUIRED';
    IF v_Owner IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied'; END IF;
    SELECT RequestID INTO v_Request FROM Loan WHERE LoanID=p_Loan;
    SET v_Owner=NULL;
    SELECT BorrowerID,Principal,InstallmentCount INTO v_Owner,v_Principal,v_Term
    FROM LoanRequest WHERE RequestID=v_Request AND BorrowerID=p_Actor FOR UPDATE;
    IF v_Owner IS NULL THEN
        SET v_Reason=IF(v_Request IS NULL,'UNKNOWN_TARGET','OWNER_REQUIRED');
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Loan unavailable';
    END IF;
    -- OWN is request-scoped in the existing permission helper. Pass the origin
    -- RequestID only after resolving and verifying the explicit target LoanID.
    CALL sp_require_permission(p_Actor,p_Role,'repayment.post',v_Request,v_Role);
    IF NOT EXISTS(SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Borrower') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
    SELECT LoanState,ObservedCondition,LastEvaluatedAt INTO v_State,v_Condition,v_LastEvaluated
    FROM Loan WHERE LoanID=p_Loan AND RequestID=v_Request FOR UPDATE;
    SELECT COUNT(*),SUM(ScheduledPrincipal) INTO v_Count,v_Scheduled FROM Installment FORCE INDEX(PRIMARY)
    WHERE LoanID=p_Loan FOR UPDATE;
    SELECT OperationID,ActionCode,ReceiptSnapshot INTO v_Operation,v_Action,v_Snapshot
    FROM OperationReceipt WHERE CallerUserID=p_Actor AND OperationReference=v_Reference FOR UPDATE;
    IF v_Operation IS NOT NULL THEN
        IF v_Action <> 'PostRepayment' OR NOT EXISTS (SELECT 1 FROM Repayment WHERE OperationID=v_Operation
                                                     AND LoanID=p_Loan AND Amount=v_Amount) THEN
            SET v_Reason='OPERATION_CONFLICT';
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Operation reference conflict';
        END IF;
        IF v_Snapshot IS NULL THEN
            SET v_Reason='INTEGRITY_FAILURE';
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Incomplete operation receipt';
        END IF;
        COMMIT;
        SET v_Started=FALSE;
        SET @ml_context=v_PreviousContext;
        SET SESSION time_zone=v_Zone;
        SELECT v_Snapshot AS ReceiptSnapshot;
        LEAVE posting;
    END IF;
    IF v_State <> 'Active' THEN
        SET v_Reason='INVALID_STATE';
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Loan already settled';
    END IF;
    -- SYSDATE in UTC samples the wall clock after waits and ignores client SET timestamp.
    SET v_Time=SYSDATE(6), v_Reason='INTEGRITY_FAILURE';
    SELECT SUM(RemainingPrincipal),COALESCE(SUM(IF(DueDate<DATE(v_Time),RemainingPrincipal,0)),0),
           MIN(IF(DueDate<DATE(v_Time) AND RemainingPrincipal>0,DueDate,NULL))
    INTO v_Before,v_PreOverdue,v_PreOldest FROM v_installment_remaining WHERE LoanID=p_Loan;
    SELECT COALESCE(SUM(Amount),0),COALESCE(MAX(RepaymentNumber),0)+1 INTO v_Posted,v_Number
    FROM Repayment WHERE LoanID=p_Loan;
    IF v_Count<>v_Term OR v_Scheduled<>v_Principal OR v_Before<>v_Principal-v_Posted
       OR EXISTS (SELECT 1 FROM v_installment_remaining WHERE LoanID=p_Loan AND RemainingPrincipal<0) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Repayment reconciliation failed';
    END IF;
    IF v_Amount>v_Before THEN
        SET v_Reason='OVERPAYMENT';
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Payment exceeds outstanding principal';
    END IF;
    INSERT INTO OperationReceipt (CallerUserID,OperationReference,ActionCode) VALUES (p_Actor,v_Reference,'PostRepayment');
    SET v_Operation=LAST_INSERT_ID();
    INSERT INTO Repayment (LoanID,RepaymentNumber,OperationID,Amount,PostedAt) VALUES (p_Loan,v_Number,v_Operation,v_Amount,v_Time);
    SET v_Left=v_Amount;
    OPEN unpaid;
    WHILE v_Left>0 DO
        BEGIN
            DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_Done=TRUE;
            FETCH unpaid INTO v_Installment,v_Balance;
        END;
        IF v_Done THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Insufficient schedule'; END IF;
        SET v_Part=LEAST(v_Left,v_Balance);
        INSERT INTO RepaymentAllocation (LoanID,RepaymentNumber,InstallmentNumber,AllocatedPrincipal)
        VALUES (p_Loan,v_Number,v_Installment,v_Part);
        SET v_Allocations=JSON_ARRAY_APPEND(v_Allocations,'$',JSON_OBJECT('installmentNumber',v_Installment,'amount',CAST(v_Part AS CHAR)));
        SET v_Left=v_Left-v_Part;
    END WHILE;
    CLOSE unpaid;

    SELECT SUM(RemainingPrincipal),COALESCE(SUM(IF(DueDate<DATE(v_Time),RemainingPrincipal,0)),0),
           MIN(IF(DueDate<DATE(v_Time) AND RemainingPrincipal>0,DueDate,NULL))
    INTO v_After,v_Overdue,v_Oldest FROM v_installment_remaining WHERE LoanID=p_Loan;
    SELECT LoanState INTO v_State FROM Loan WHERE LoanID=p_Loan;
    -- Re-read stored rows independently. Every payment must balance. A new
    -- allocation may not skip an older installment that still has a remainder.
    IF v_After<>v_Before-v_Amount OR (v_State='Repaid')<>(v_After=0)
       OR EXISTS (SELECT 1 FROM Repayment r LEFT JOIN RepaymentAllocation a USING(LoanID,RepaymentNumber)
                  WHERE r.LoanID=p_Loan GROUP BY r.RepaymentNumber,r.Amount HAVING COALESCE(SUM(a.AllocatedPrincipal),0)<>r.Amount)
       OR EXISTS (SELECT 1 FROM RepaymentAllocation a JOIN Installment i USING(LoanID,InstallmentNumber)
                  JOIN v_installment_remaining older ON older.LoanID=i.LoanID AND older.DueDate<i.DueDate
                  WHERE a.LoanID=p_Loan AND a.RepaymentNumber=v_Number AND older.RemainingPrincipal>0) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Repayment reconciliation failed';
    END IF;
    IF v_State='Active' THEN
        SET v_NewCondition=IF(v_Overdue>0,'Delinquent','Current');
        UPDATE Loan SET ObservedCondition=v_NewCondition,LastEvaluatedAt=v_Time WHERE LoanID=p_Loan;
        IF v_NewCondition<>v_Condition THEN
            INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ServiceActor,InitiatingUserID,TechnicalAccount,
                                   SubjectType,SubjectKey,ContextID,OperationID)
            VALUES (v_Time,'DelinquencyChanged','Success','Delinquency',p_Actor,SESSION_USER(),'Loan',p_Loan,v_Context,v_Operation);
            SET v_Audit=LAST_INSERT_ID();
            INSERT INTO AuditChange (AuditEventID,FieldName,OldValue,NewValue) VALUES
                (v_Audit,'ObservedCondition',v_Condition,v_NewCondition), (v_Audit,'LastEvaluatedAt',v_LastEvaluated,v_Time),
                (v_Audit,'OldestOverdueDueDate',v_PreOldest,v_Oldest),(v_Audit,'OverduePrincipal',v_PreOverdue,v_Overdue);
        END IF;
    END IF;
    INSERT INTO AuditEvent (OccurredAt,EventType,Outcome,ActorUserID,ActingRoleCode,TechnicalAccount,
                           SubjectType,SubjectKey,ContextID,OperationID)
    VALUES (v_Time,'RepaymentPosted','Success',p_Actor,v_Role,SESSION_USER(),'Repayment',CONCAT(p_Loan,'/',v_Number),v_Context,v_Operation);
    SET v_Audit=LAST_INSERT_ID();
    INSERT INTO AuditChange (AuditEventID,FieldName,NewValue) VALUES
        (v_Audit,'Amount',v_Amount),(v_Audit,'AllocationCount',JSON_LENGTH(v_Allocations)),
        (v_Audit,'OutstandingBefore',v_Before),(v_Audit,'OutstandingAfter',v_After);
    SET v_Snapshot=CONCAT('201',CHAR(10),JSON_OBJECT('operationID',CAST(v_Operation AS CHAR),'loanID',CAST(p_Loan AS CHAR),
        'repaymentNumber',v_Number,'amount',CAST(v_Amount AS CHAR),'allocations',v_Allocations,
        'outstandingAfter',CAST(v_After AS CHAR),'loanState',v_State));
    UPDATE OperationReceipt SET ReceiptSnapshot=v_Snapshot WHERE OperationID=v_Operation;
    COMMIT;
    SET v_Started=FALSE;
    SET @ml_context=v_PreviousContext;
    SET SESSION time_zone=v_Zone;
    SELECT v_Snapshot AS ReceiptSnapshot;
END //
DELIMITER ;
