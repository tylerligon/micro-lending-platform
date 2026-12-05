-- Report metadata is shared by fresh builds and the populated rollout.
START TRANSACTION;
INSERT INTO Permission (PermissionCode,AdministratorScope,AuditorScope,AllowRestricted)
VALUES ('reports.monthly.read','ALL','ALL',0), ('reports.review_queue.read','ALL','ALL',0);
INSERT INTO RolePermission (RoleCode,PermissionCode,ScopeCode)
SELECT RoleCode,'reports.monthly.read','ALL' FROM `Role`
WHERE RoleCode IN ('Administrator','Auditor') AND RoleClass IN ('Administrator','Auditor');
INSERT INTO RolePermission (RoleCode,PermissionCode,ScopeCode)
SELECT r.RoleCode,'reports.review_queue.read','ALL' FROM `Role` r JOIN RolePermission p USING(RoleCode)
WHERE r.RoleClass IN ('Administrator','Auditor') AND p.PermissionCode='request.read' AND p.ScopeCode='ALL';
COMMIT;

DELIMITER //
-- Recheck the selected current role inside the same consistent snapshot as all report rows.
CREATE PROCEDURE sp_operational_report_scope(IN p_Role VARCHAR(16), IN p_Permission VARCHAR(64),
 OUT p_Scope VARCHAR(16))
SQL SECURITY DEFINER
BEGIN
 SET p_Scope=NULL;
 SELECT rp.ScopeCode INTO p_Scope
 FROM `User` u JOIN UserRole ur USING(UserID) JOIN `Role` r USING(RoleCode)
 JOIN RolePermission rp USING(RoleCode) JOIN Permission pp USING(PermissionCode)
 WHERE u.UserID=@ml_signed_in_user AND r.RoleCode=BINARY p_Role AND ur.ActiveMarker=1 AND r.IsActive=1
   AND pp.PermissionCode=p_Permission
   AND ((r.RoleClass IN ('Administrator','Auditor') AND rp.ScopeCode='ALL')
     OR (r.RoleClass='Lender' AND rp.ScopeCode='PARTICIPATING')
     OR (r.RoleClass='Borrower' AND rp.ScopeCode='OWN'))
   AND (u.AccountStatus='Active' OR (u.AccountStatus='Restricted' AND pp.AllowRestricted=1
        AND r.RoleClass IN ('Borrower','Lender')));
 IF p_Scope IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied'; END IF;
END //

CREATE PROCEDURE sp_rq06_monthly(
 IN p_Role VARCHAR(16), IN p_First DATE, IN p_Last DATE,
 IN p_After DATE, IN p_Limit INT
)
SQL SECURITY DEFINER
BEGIN
 DECLARE v_AsOf DATETIME(6);
 DECLARE v_Scope VARCHAR(16);
 DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
 SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
 START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
 CALL sp_operational_report_scope(p_Role,'reports.monthly.read',v_Scope);
 IF p_First IS NULL OR p_Last IS NULL OR DAY(p_First)<>1 OR DAY(p_Last)<>1
    OR p_First>p_Last OR p_Limit IS NULL OR p_Limit NOT BETWEEN 1 AND 101 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT';
 END IF;
 SET v_AsOf=fn_temporal_utc();
 WITH RECURSIVE months AS (
   SELECT p_First AS MonthUTC
   UNION ALL
   SELECT MonthUTC + INTERVAL 1 MONTH FROM months WHERE MonthUTC<p_Last
 ), posted AS (
   SELECT CAST(DATE_FORMAT(PostedAt,'%Y-%m-01') AS DATE) AS MonthUTC,
          COUNT(*) AS RepaymentCount, COUNT(DISTINCT LoanID) AS DistinctLoans,
          SUM(Amount) AS TotalPrincipal, ROUND(AVG(Amount),2) AS AverageRepayment
   FROM Repayment
   WHERE PostedAt>=p_First AND PostedAt<=TIMESTAMP(LAST_DAY(p_Last),'23:59:59.999999')
         AND PostedAt<=v_AsOf
   GROUP BY CAST(DATE_FORMAT(PostedAt,'%Y-%m-01') AS DATE)
 ), report AS (
   SELECT m.MonthUTC, COALESCE(p.RepaymentCount,0) AS RepaymentCount,
          COALESCE(p.DistinctLoans,0) AS DistinctLoans,
          COALESCE(p.TotalPrincipal,0.00) AS TotalPrincipal, p.AverageRepayment,
          SUM(COALESCE(p.TotalPrincipal,0.00)) OVER (ORDER BY m.MonthUTC ROWS UNBOUNDED PRECEDING) AS RunningPrincipal
   FROM months m LEFT JOIN posted p USING(MonthUTC)
 ), totals AS (
   SELECT COUNT(*) AS TotalRows, CAST(SUM(RepaymentCount) AS UNSIGNED) AS TotalRepaymentCount,
          SUM(TotalPrincipal) AS GrandTotalPrincipal FROM report
 ), page AS (
   SELECT * FROM report WHERE p_After IS NULL OR MonthUTC>p_After ORDER BY MonthUTC LIMIT p_Limit
 )
 SELECT /*+ SET_VAR(cte_max_recursion_depth=110000) */ v_AsOf AS AsOf, totals.*, page.*
 FROM totals LEFT JOIN page ON TRUE ORDER BY page.MonthUTC;
 COMMIT;
END //

CREATE FUNCTION fn_report_loan_visible(
 p_Scope VARCHAR(16),p_Actor BIGINT UNSIGNED,p_Borrower BIGINT UNSIGNED,p_Request BIGINT UNSIGNED)
RETURNS BOOLEAN NOT DETERMINISTIC READS SQL DATA
RETURN p_Scope='ALL' OR (p_Scope='OWN' AND p_Actor=p_Borrower)
 OR (p_Scope='PARTICIPATING' AND EXISTS(SELECT 1 FROM FundingCommitment c
     JOIN OperationReceipt o USING(OperationID)
     WHERE c.RequestID=p_Request AND c.CommitmentState='Applied' AND o.CallerUserID=p_Actor)) //

CREATE PROCEDURE sp_rq04_worklist(
 IN p_Role VARCHAR(16), IN p_Borrower BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED,
 IN p_From DATE, IN p_To DATE, IN p_AfterDue DATE, IN p_AfterLoan BIGINT UNSIGNED, IN p_AfterNumber INT,
 IN p_Limit INT)
SQL SECURITY DEFINER
BEGIN
 DECLARE v_Scope VARCHAR(16);
 DECLARE v_Time DATETIME(6);
 DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
 SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
 START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
 SET v_Time=fn_temporal_utc();
 CALL sp_operational_report_scope(p_Role,'loan.read',v_Scope);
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
     AND fn_report_loan_visible(v_Scope,@ml_signed_in_user,q.BorrowerID,q.RequestID)
 ), totals AS (
   SELECT COUNT(*) AS InstallmentCount,COALESCE(SUM(RemainingPrincipal),0.00) AS TotalRemaining FROM worklist
 ), page AS (
   SELECT * FROM worklist
   WHERE p_AfterDue IS NULL OR (DueDate,LoanID,InstallmentNumber)>(p_AfterDue,p_AfterLoan,p_AfterNumber)
   ORDER BY DueDate,LoanID,InstallmentNumber LIMIT p_Limit
 )
 SELECT v_Time AS AsOf,totals.*,page.* FROM totals LEFT JOIN page ON TRUE
 ORDER BY page.DueDate,page.LoanID,page.InstallmentNumber;
 COMMIT;
END //

CREATE PROCEDURE sp_rq05_delinquency(
 IN p_Role VARCHAR(16), IN p_Borrower BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED,
 IN p_MinDays INT, IN p_AfterDays INT, IN p_AfterLoan BIGINT UNSIGNED, IN p_Limit INT)
SQL SECURITY DEFINER
BEGIN
 DECLARE v_Scope VARCHAR(16);
 DECLARE v_Time DATETIME(6);
 DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
 SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
 START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
 SET v_Time=fn_temporal_utc();
 CALL sp_operational_report_scope(p_Role,'loan.read',v_Scope);
 IF v_Scope='OWN' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied'; END IF;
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
     AND fn_report_loan_visible(v_Scope,@ml_signed_in_user,q.BorrowerID,q.RequestID)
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
 COMMIT;
END //

CREATE PROCEDURE sp_report_loan_detail(
 IN p_Role VARCHAR(16), IN p_Loan BIGINT UNSIGNED, IN p_Before INT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
 DECLARE v_Scope VARCHAR(16);
 DECLARE v_Time DATETIME(6);
 DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
 SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
 START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
 SET v_Time=fn_temporal_utc();
 CALL sp_operational_report_scope(p_Role,'loan.read',v_Scope);
 IF NOT EXISTS(SELECT 1 FROM Loan l JOIN LoanRequest q USING(RequestID) WHERE l.LoanID=p_Loan
    AND fn_report_loan_visible(v_Scope,@ml_signed_in_user,q.BorrowerID,q.RequestID)) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Loan unavailable';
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
 SELECT RepaymentNumber,PostedAt,Amount FROM Repayment
 WHERE LoanID=p_Loan AND (p_Before IS NULL OR RepaymentNumber<p_Before)
 ORDER BY RepaymentNumber DESC LIMIT 21;
 SELECT RepaymentNumber,InstallmentNumber,AllocatedPrincipal
 FROM RepaymentAllocation JOIN (
   SELECT LoanID,RepaymentNumber FROM Repayment
   WHERE LoanID=p_Loan AND (p_Before IS NULL OR RepaymentNumber<p_Before)
   ORDER BY RepaymentNumber DESC LIMIT 20
 ) visible_payments USING(LoanID,RepaymentNumber)
 ORDER BY RepaymentNumber DESC,InstallmentNumber;
 COMMIT;
END //

CREATE PROCEDURE sp_rq03_participation(IN p_Role VARCHAR(16),
 IN p_Borrower BIGINT UNSIGNED, IN p_Loan BIGINT UNSIGNED, IN p_State VARCHAR(8),
 IN p_From DATE, IN p_To DATE, IN p_BeforeAt DATETIME(6), IN p_Before BIGINT UNSIGNED,
 IN p_BeforeTime DATETIME(6), IN p_BeforeLoan BIGINT UNSIGNED, IN p_Limit INT)
SQL SECURITY DEFINER
BEGIN
 DECLARE v_Scope VARCHAR(16);
 DECLARE v_Time DATETIME(6);
 DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
 SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
 START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
 CALL sp_operational_report_scope(p_Role,'loan.read',v_Scope);
 IF v_Scope<>'PARTICIPATING' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied'; END IF;
 IF p_Limit IS NULL OR p_Limit NOT BETWEEN 1 AND 101 OR p_From>p_To
    OR (p_State IS NOT NULL AND BINARY p_State NOT IN ('Pending','Applied','Released')) THEN
   SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT';
 END IF;
 SET v_Time=fn_temporal_utc();

 WITH own AS (
   SELECT f.CommitmentID,f.RequestID,f.Amount,f.CommitmentState,f.CreatedAt,f.AppliedAt,f.ReleasedAt,
          l.LoanID,q.BorrowerID,q.RequestState
   FROM OperationReceipt o JOIN FundingCommitment f USING(OperationID)
   JOIN LoanRequest q USING(RequestID)
   LEFT JOIN Loan l ON l.RequestID=f.RequestID AND f.CommitmentState='Applied'
   WHERE o.CallerUserID=@ml_signed_in_user AND o.ActionCode='CommitFunding'
 ), matching AS (
   SELECT own.*,SUM(Amount) OVER (PARTITION BY RequestID) AS OwnRequestAmount
   FROM own
 ), filtered AS (
   SELECT * FROM matching
   WHERE (p_Borrower IS NULL OR (LoanID IS NOT NULL AND BorrowerID=p_Borrower))
     AND (p_Loan IS NULL OR LoanID=p_Loan) AND (p_State IS NULL OR CommitmentState=BINARY p_State)
     AND (p_From IS NULL OR CreatedAt>=p_From)
     AND (p_To IS NULL OR CreatedAt<=TIMESTAMP(p_To,'23:59:59.999999'))
 ), totals AS (
   SELECT COUNT(*) AS CommitmentCount,
          COALESCE(SUM(IF(CommitmentState='Pending',Amount,0)),0.00) AS PendingPrincipal,
          COALESCE(SUM(IF(CommitmentState='Applied',Amount,0)),0.00) AS AppliedPrincipal,
          COALESCE(SUM(IF(CommitmentState='Released',Amount,0)),0.00) AS ReleasedPrincipal
   FROM filtered
 ), page AS (
   SELECT * FROM filtered WHERE p_BeforeAt IS NULL OR (CreatedAt,CommitmentID)<(p_BeforeAt,p_Before)
   ORDER BY CreatedAt DESC,CommitmentID DESC LIMIT p_Limit
 )
 SELECT v_Time AS AsOf,totals.*,CommitmentID,RequestID,LoanID,Amount,CommitmentState,CreatedAt,AppliedAt,
        ReleasedAt,OwnRequestAmount,RequestState,
        CASE CommitmentState WHEN 'Applied' THEN AppliedAt WHEN 'Released' THEN ReleasedAt ELSE CreatedAt END AS StateAt
 FROM totals LEFT JOIN page ON TRUE ORDER BY CreatedAt DESC,CommitmentID DESC;

 WITH participating AS (
   SELECT l.LoanID,l.RequestID,q.BorrowerID,l.ActivatedAt,l.LoanState,q.Principal
   FROM Loan l JOIN LoanRequest q USING(RequestID)
   WHERE (p_Loan IS NULL OR l.LoanID=p_Loan) AND (p_Borrower IS NULL OR q.BorrowerID=p_Borrower)
     AND (p_State IS NULL OR BINARY p_State='Applied')
     AND EXISTS (
       SELECT 1 FROM OperationReceipt o JOIN FundingCommitment f USING(OperationID)
       WHERE f.RequestID=q.RequestID AND f.CommitmentState='Applied'
         AND o.CallerUserID=@ml_signed_in_user AND o.ActionCode='CommitFunding'
         AND (p_From IS NULL OR f.CreatedAt>=p_From)
         AND (p_To IS NULL OR f.CreatedAt<=TIMESTAMP(p_To,'23:59:59.999999'))
     )
     AND (p_BeforeTime IS NULL OR (l.ActivatedAt,l.LoanID)<(p_BeforeTime,p_BeforeLoan))
   ORDER BY l.ActivatedAt DESC,l.LoanID DESC LIMIT p_Limit
 )
 SELECT p.LoanID,p.RequestID,p.BorrowerID,p.ActivatedAt,p.LoanState,p.Principal,
        p.Principal-SUM(i.RemainingPrincipal) AS TotalRepaid,
        SUM(i.RemainingPrincipal) AS OutstandingPrincipal,
        SUM(IF(i.DueDate<DATE(v_Time),i.RemainingPrincipal,0)) AS OverduePrincipal,
        MIN(IF(i.DueDate<DATE(v_Time) AND i.RemainingPrincipal>0,i.DueDate,NULL)) AS OldestOverdueDueDate,
        COALESCE(DATEDIFF(DATE(v_Time),
          MIN(IF(i.DueDate<DATE(v_Time) AND i.RemainingPrincipal>0,i.DueDate,NULL))),0) AS DaysPastDue
 FROM participating p JOIN v_installment_remaining i USING(LoanID)
 GROUP BY p.LoanID,p.RequestID,p.BorrowerID,p.ActivatedAt,p.LoanState,p.Principal
 ORDER BY p.ActivatedAt DESC,p.LoanID DESC;
 COMMIT;
END //
DELIMITER ;
