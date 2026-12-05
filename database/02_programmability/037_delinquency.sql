-- FR-22 and the scoped current-state reports. Install after lending.
START TRANSACTION;
INSERT INTO Permission (PermissionCode,AdministratorScope,AllowRestricted) VALUES ('loan.evaluate','ALL',0);
INSERT INTO RolePermission VALUES ('Administrator','loan.evaluate','ALL');
COMMIT;

DELIMITER //
-- The caller owns a READ COMMITTED transaction. Use the same parent lock order
-- as repayment and lending, then sample UTC after lock waits.
CREATE PROCEDURE sp_delinquency_observe(
 IN p_Loan BIGINT UNSIGNED, IN p_Initiator BIGINT UNSIGNED, IN p_Role VARCHAR(16),
 IN p_Daily BOOLEAN, IN p_Context BINARY(16), IN p_Account VARCHAR(288),
 OUT p_AsOf DATETIME(6), OUT p_Condition VARCHAR(16), OUT p_Overdue DECIMAL(18,2),
 OUT p_Oldest DATE, OUT p_Observed BOOLEAN)
BEGIN
 DECLARE v_Request,v_Owner,v_Audit BIGINT UNSIGNED;
 DECLARE v_Last DATETIME(6);
 DECLARE v_State,v_Previous,v_Selected VARCHAR(16);
 SET p_Observed=FALSE;
 CALL sp_lock_policy();
 SELECT l.RequestID,q.BorrowerID INTO v_Request,v_Owner
 FROM Loan l JOIN LoanRequest q USING(RequestID) WHERE l.LoanID=p_Loan;
 IF v_Owner IS NOT NULL THEN CALL sp_lock_users(COALESCE(p_Initiator,v_Owner),v_Owner); END IF;
 IF NOT p_Daily THEN
  IF p_Role IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='ROLE_REQUIRED'; END IF;
  CALL sp_require_permission(p_Initiator,p_Role,'loan.evaluate',NULL,v_Selected);
 END IF;
 IF v_Request IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='UNKNOWN_TARGET'; END IF;
 SELECT RequestID INTO v_Request FROM LoanRequest WHERE RequestID=v_Request FOR UPDATE;
 SELECT LoanState,ObservedCondition,LastEvaluatedAt INTO v_State,v_Previous,v_Last
 FROM Loan WHERE LoanID=p_Loan FOR UPDATE;
 SET p_AsOf=fn_lending_now();
 SELECT COALESCE(SUM(RemainingPrincipal),0),MIN(DueDate) INTO p_Overdue,p_Oldest
 FROM v_installment_remaining WHERE LoanID=p_Loan AND DueDate<DATE(p_AsOf) AND RemainingPrincipal>0;
 SET p_Condition=IF(p_Overdue>0,'Delinquent','Current');
 IF v_State='Active' AND p_AsOf>=v_Last AND (NOT p_Daily OR v_Last<DATE(p_AsOf)) THEN
  UPDATE Loan SET ObservedCondition=p_Condition,LastEvaluatedAt=p_AsOf WHERE LoanID=p_Loan;
  SET p_Observed=TRUE;
  IF p_Condition<>v_Previous THEN
   INSERT INTO AuditEvent(OccurredAt,EventType,Outcome,ServiceActor,InitiatingUserID,TechnicalAccount,
                          SubjectType,SubjectKey,ContextID)
   VALUES(p_AsOf,'DelinquencyChanged','Success','Delinquency',p_Initiator,p_Account,'Loan',p_Loan,p_Context);
   SET v_Audit=LAST_INSERT_ID();
   INSERT INTO AuditChange VALUES (v_Audit,'ObservedCondition',v_Previous,p_Condition),
    (v_Audit,'LastEvaluatedAt',v_Last,p_AsOf),
    (v_Audit,'OldestOverdueDueDate',NULL,p_Oldest),
    (v_Audit,'OverduePrincipal',IF(v_Previous='Current',0,NULL),p_Overdue);
  END IF;
 END IF;
END //

CREATE PROCEDURE sp_evaluate_delinquency(
 IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_Loan BIGINT UNSIGNED)
BEGIN
 DECLARE v_Time DATETIME(6);
 DECLARE v_Condition VARCHAR(16);
 DECLARE v_Overdue DECIMAL(18,2);
 DECLARE v_Oldest DATE;
 DECLARE v_Observed BOOLEAN;
 DECLARE v_Started BOOLEAN DEFAULT FALSE;
 DECLARE EXIT HANDLER FOR SQLEXCEPTION
 BEGIN
  IF v_Started THEN ROLLBACK; END IF;
  RESIGNAL;
 END;
 SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
 START TRANSACTION;
 SET v_Started=TRUE;
 CALL sp_delinquency_observe(p_Loan,p_Actor,p_Role,FALSE,fn_action_context(),SESSION_USER(),
                            v_Time,v_Condition,v_Overdue,v_Oldest,v_Observed);
 COMMIT;
 SET v_Started=FALSE;
 SELECT p_Loan AS LoanID,v_Time AS AsOf,v_Condition AS ConditionCode,v_Overdue AS OverduePrincipal,
        v_Oldest AS OldestOverdueDueDate,COALESCE(DATEDIFF(DATE(v_Time),v_Oldest),0) AS DaysPastDue;
END //

-- Bounded by the loans present when this sweep starts. Each candidate commits
-- independently. A failed candidate remains due for the next sweep.
CREATE PROCEDURE sp_evaluate_due_delinquency(IN p_EventDefiner VARCHAR(288))
BEGIN
 DECLARE v_Loan,v_Last,v_Max BIGINT UNSIGNED DEFAULT 0;
 DECLARE v_Checked,v_Failed INT UNSIGNED DEFAULT 0;
 DECLARE v_Account VARCHAR(288) DEFAULT SESSION_USER();
 DECLARE v_Day DATE;
 DECLARE v_Zone VARCHAR(64) DEFAULT @@session.time_zone;
 DECLARE v_Started BOOLEAN DEFAULT FALSE;
 DECLARE EXIT HANDLER FOR SQLEXCEPTION
 BEGIN
  IF v_Started THEN ROLLBACK; END IF;
  SET SESSION time_zone=v_Zone;
  RESIGNAL;
 END;
 -- In an event, SESSION_USER is the scheduler daemon. CURRENT_USER is sampled
 -- by the event itself before entering this definer routine.
 IF v_Account='event_scheduler@localhost' THEN
  IF NOT (BINARY p_EventDefiner <=> 'delinquency_worker@localhost') THEN
   SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='ROLE_REQUIRED';
  END IF;
  SET v_Account=p_EventDefiner;
 END IF;
 -- SET TRANSACTION rejects an enclosing transaction before START can commit it.
 SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
 START TRANSACTION;
 SET v_Started=TRUE;
 SET SESSION time_zone='+00:00';
 SELECT COALESCE(MAX(LoanID),0) INTO v_Max FROM Loan;
 COMMIT;
 SET v_Started=FALSE;
 sweep: LOOP
  SET v_Day=DATE(fn_lending_now());
  SELECT MIN(LoanID) INTO v_Loan FROM Loan
  WHERE LoanID>v_Last AND LoanID<=v_Max AND LoanState='Active' AND LastEvaluatedAt<v_Day;
  IF v_Loan IS NULL THEN LEAVE sweep; END IF;
  SET v_Last=v_Loan;
  BEGIN
   DECLARE v_Context BINARY(16) DEFAULT (UUID_TO_BIN(UUID()));
   DECLARE v_Time DATETIME(6);
   DECLARE v_Condition VARCHAR(16);
   DECLARE v_Overdue DECIMAL(18,2);
   DECLARE v_Oldest DATE;
   DECLARE v_Observed BOOLEAN;
   DECLARE EXIT HANDLER FOR SQLEXCEPTION
   BEGIN
    DECLARE v_Errno INT;
    GET STACKED DIAGNOSTICS CONDITION 1 v_Errno=MYSQL_ERRNO;
    ROLLBACK;
    SET v_Failed=v_Failed+1;
    START TRANSACTION;
    SET v_Started=TRUE;
    INSERT INTO AuditEvent(OccurredAt,EventType,Outcome,TechnicalAccount,SubjectType,SubjectKey,ContextID,ReasonCode)
    VALUES(fn_lending_now(),'TransactionFailed','Failed',v_Account,'Attempt',CONCAT('EvaluateDelinquency/',v_Loan),
           v_Context,CASE v_Errno WHEN 1205 THEN 'DB_LOCK_TIMEOUT' WHEN 1213 THEN 'DB_DEADLOCK'
                                WHEN 1644 THEN 'INTEGRITY_FAILURE' ELSE 'DB_ERROR' END);
    COMMIT;
    SET v_Started=FALSE;
   END;
   SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
   START TRANSACTION;
   SET v_Started=TRUE;
   CALL sp_delinquency_observe(v_Loan,NULL,NULL,TRUE,v_Context,v_Account,
                              v_Time,v_Condition,v_Overdue,v_Oldest,v_Observed);
   COMMIT;
   SET v_Started=FALSE,v_Checked=v_Checked+v_Observed;
  END;
 END LOOP;
 SET SESSION time_zone=v_Zone;
 SELECT v_Checked AS Evaluated,v_Failed AS Failed;
END //

-- Report authorization uses the same read snapshot as the result and totals.
CREATE PROCEDURE sp_delinquency_scope(
 IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_AllowOwner BOOLEAN,
 OUT p_Scope VARCHAR(16))
BEGIN
 SET p_Scope=NULL;
 SELECT rp.ScopeCode INTO p_Scope
 FROM `User` u JOIN UserRole ur USING(UserID) JOIN `Role` r USING(RoleCode)
 JOIN RolePermission rp USING(RoleCode) JOIN Permission pp USING(PermissionCode)
 WHERE u.UserID=p_Actor AND r.RoleCode=BINARY p_Role AND ur.ActiveMarker=1 AND r.IsActive=1
 AND pp.PermissionCode='loan.read'
 AND ((r.RoleClass IN ('Administrator','Auditor') AND rp.ScopeCode='ALL')
   OR (r.RoleClass='Lender' AND rp.ScopeCode='PARTICIPATING')
   OR (p_AllowOwner AND r.RoleClass='Borrower' AND rp.ScopeCode='OWN'))
 AND (u.AccountStatus='Active' OR (u.AccountStatus='Restricted' AND pp.AllowRestricted=1
      AND r.RoleClass IN ('Borrower','Lender')));
 IF p_Scope IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='ROLE_REQUIRED'; END IF;
END //

CREATE FUNCTION fn_delinquency_visible(
 p_Scope VARCHAR(16),p_Actor BIGINT UNSIGNED,p_Borrower BIGINT UNSIGNED,p_Request BIGINT UNSIGNED)
RETURNS BOOLEAN NOT DETERMINISTIC READS SQL DATA
RETURN p_Scope='ALL' OR (p_Scope='OWN' AND p_Actor=p_Borrower)
 OR (p_Scope='PARTICIPATING' AND EXISTS(SELECT 1 FROM FundingCommitment c
     JOIN OperationReceipt o USING(OperationID)
     WHERE c.RequestID=p_Request AND c.CommitmentState='Applied' AND o.CallerUserID=p_Actor)) //

CREATE PROCEDURE sp_rq04_worklist(
 IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_Borrower BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED,
 IN p_From DATE, IN p_To DATE, IN p_AfterDue DATE, IN p_AfterLoan BIGINT UNSIGNED, IN p_AfterNumber INT,
 IN p_Limit INT)
BEGIN
 DECLARE v_Scope VARCHAR(16);
 DECLARE v_Time DATETIME(6) DEFAULT fn_lending_now();
 CALL sp_delinquency_scope(p_Actor,p_Role,TRUE,v_Scope);
 IF p_Limit IS NULL OR p_Limit NOT BETWEEN 1 AND 101 OR p_From>p_To THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT';
 END IF;
 WITH worklist AS (
   SELECT q.BorrowerID,l.LoanID,i.InstallmentNumber,i.DueDate,i.ScheduledPrincipal,
          i.ScheduledPrincipal-b.RemainingPrincipal AS AllocatedPrincipal,b.RemainingPrincipal,
          CASE WHEN i.DueDate<DATE(v_Time) THEN 'Overdue'
               WHEN i.DueDate=DATE(v_Time) THEN 'DueToday' ELSE 'Upcoming' END AS DueStatus
   FROM Loan l JOIN LoanRequest q USING(RequestID) JOIN Installment i USING(LoanID)
   JOIN v_installment_remaining b USING(LoanID,InstallmentNumber)
   WHERE l.LoanState='Active' AND b.RemainingPrincipal>0
     AND (p_Borrower IS NULL OR q.BorrowerID=p_Borrower) AND (p_Loan IS NULL OR l.LoanID=p_Loan)
     AND (p_From IS NULL OR i.DueDate>=p_From) AND (p_To IS NULL OR i.DueDate<=p_To)
     AND fn_delinquency_visible(v_Scope,p_Actor,q.BorrowerID,q.RequestID)
 ), totals AS (
   SELECT COUNT(*) AS InstallmentCount,COALESCE(SUM(RemainingPrincipal),0.00) AS TotalRemaining FROM worklist
 ), page AS (
   SELECT * FROM worklist
   WHERE p_AfterDue IS NULL OR (DueDate,LoanID,InstallmentNumber)>(p_AfterDue,p_AfterLoan,p_AfterNumber)
   ORDER BY DueDate,LoanID,InstallmentNumber LIMIT p_Limit
 )
 SELECT v_Time AS AsOf,totals.*,page.* FROM totals LEFT JOIN page ON TRUE
 ORDER BY page.DueDate,page.LoanID,page.InstallmentNumber;
END //

CREATE PROCEDURE sp_rq05_delinquency(
 IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_Borrower BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED,
 IN p_MinDays INT, IN p_AfterDays INT, IN p_AfterLoan BIGINT UNSIGNED, IN p_Limit INT)
BEGIN
 DECLARE v_Scope VARCHAR(16);
 DECLARE v_Time DATETIME(6) DEFAULT fn_lending_now();
 CALL sp_delinquency_scope(p_Actor,p_Role,FALSE,v_Scope);
 IF p_Limit IS NULL OR p_Limit NOT BETWEEN 1 AND 101 OR p_MinDays<0 THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT';
 END IF;
 WITH delinquent AS (
   SELECT q.BorrowerID,l.LoanID,l.LastEvaluatedAt,SUM(i.RemainingPrincipal) AS OutstandingPrincipal,
          SUM(IF(i.DueDate<DATE(v_Time),i.RemainingPrincipal,0)) AS OverduePrincipal,
          CAST(SUM(i.DueDate<DATE(v_Time)) AS UNSIGNED) AS OverdueInstallmentCount,
          MIN(IF(i.DueDate<DATE(v_Time),i.DueDate,NULL)) AS OldestOverdueDueDate,
          DATEDIFF(DATE(v_Time),MIN(i.DueDate)) AS DaysPastDue
   FROM Loan l JOIN LoanRequest q USING(RequestID) JOIN v_installment_remaining i USING(LoanID)
   WHERE l.LoanState='Active' AND i.RemainingPrincipal>0
     AND (p_Borrower IS NULL OR q.BorrowerID=p_Borrower) AND (p_Loan IS NULL OR l.LoanID=p_Loan)
     AND fn_delinquency_visible(v_Scope,p_Actor,q.BorrowerID,q.RequestID)
   GROUP BY l.LoanID,q.BorrowerID,l.LastEvaluatedAt
   HAVING DaysPastDue>=GREATEST(COALESCE(p_MinDays,1),1)
 ), totals AS (
   SELECT COUNT(*) AS LoanCount,COALESCE(SUM(OverduePrincipal),0.00) AS TotalOverdue FROM delinquent
 ), page AS (
   SELECT * FROM delinquent
   WHERE p_AfterDays IS NULL OR DaysPastDue<p_AfterDays OR (DaysPastDue=p_AfterDays AND LoanID>p_AfterLoan)
   ORDER BY DaysPastDue DESC,LoanID LIMIT p_Limit
 )
 SELECT v_Time AS AsOf,totals.*,page.* FROM totals LEFT JOIN page ON TRUE ORDER BY page.DaysPastDue DESC,page.LoanID;
END //

CREATE PROCEDURE sp_delinquency_loan(
 IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_Loan BIGINT UNSIGNED)
BEGIN
 DECLARE v_Scope VARCHAR(16);
 DECLARE v_Time DATETIME(6) DEFAULT fn_lending_now();
 CALL sp_delinquency_scope(p_Actor,p_Role,TRUE,v_Scope);
 IF NOT EXISTS(SELECT 1 FROM Loan l JOIN LoanRequest q USING(RequestID) WHERE l.LoanID=p_Loan
    AND fn_delinquency_visible(v_Scope,p_Actor,q.BorrowerID,q.RequestID)) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='UNKNOWN_TARGET';
 END IF;
 SELECT v_Time AS AsOf,q.BorrowerID,l.LoanID,l.LoanState,l.ActivatedAt,l.CompletedAt,l.LastEvaluatedAt,
        q.Principal,q.Principal-SUM(i.RemainingPrincipal) AS TotalRepaid,
        SUM(i.RemainingPrincipal) AS OutstandingPrincipal,
        MIN(IF(i.RemainingPrincipal>0,i.DueDate,NULL)) AS NextUnpaidDueDate,
        SUM(IF(i.DueDate<DATE(v_Time) AND i.RemainingPrincipal>0,i.RemainingPrincipal,0)) AS OverduePrincipal,
        MIN(IF(i.DueDate<DATE(v_Time) AND i.RemainingPrincipal>0,i.DueDate,NULL)) AS OldestOverdueDueDate,
        COALESCE(DATEDIFF(DATE(v_Time),MIN(IF(i.DueDate<DATE(v_Time) AND i.RemainingPrincipal>0,i.DueDate,NULL))),0) AS DaysPastDue
 FROM Loan l JOIN LoanRequest q USING(RequestID) JOIN v_installment_remaining i USING(LoanID)
 WHERE l.LoanID=p_Loan GROUP BY q.BorrowerID,l.LoanID,l.LoanState,l.ActivatedAt,l.CompletedAt,l.LastEvaluatedAt,q.Principal;
 SELECT i.InstallmentNumber,i.DueDate,i.ScheduledPrincipal,
        i.ScheduledPrincipal-b.RemainingPrincipal AS AllocatedPrincipal,b.RemainingPrincipal
 FROM Installment i JOIN v_installment_remaining b USING(LoanID,InstallmentNumber)
 WHERE i.LoanID=p_Loan ORDER BY i.DueDate,i.InstallmentNumber;
 SELECT RepaymentNumber,PostedAt,Amount FROM Repayment WHERE LoanID=p_Loan ORDER BY PostedAt,RepaymentNumber;
 SELECT RepaymentNumber,InstallmentNumber,AllocatedPrincipal
 FROM RepaymentAllocation WHERE LoanID=p_Loan ORDER BY RepaymentNumber,InstallmentNumber;
END //
DELIMITER ;
