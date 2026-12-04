DROP PROCEDURE IF EXISTS sp_borrower_loans;

DELIMITER //
CREATE PROCEDURE sp_borrower_loans(IN p_Loan BIGINT UNSIGNED, IN p_BeforeTime DATETIME(6),
    IN p_BeforeID BIGINT UNSIGNED, IN p_BeforePayment INT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Borrower BIGINT UNSIGNED DEFAULT (@ml_signed_in_user);
    DECLARE v_CanRead,v_CanPost BOOLEAN;
    DECLARE v_AsOf DATETIME(6);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
    SELECT COALESCE(MAX(p.PermissionCode='loan.read'),0),
           COALESCE(MAX(p.PermissionCode='repayment.post'),0)
    INTO v_CanRead,v_CanPost
    FROM `User` u JOIN UserRole ur USING(UserID) JOIN `Role` r USING(RoleCode)
    JOIN RolePermission rp USING(RoleCode) JOIN Permission p USING(PermissionCode)
    WHERE u.UserID=v_Borrower AND ur.ActiveMarker=1 AND r.IsActive=1 AND r.RoleClass='Borrower'
      AND rp.ScopeCode='OWN' AND p.PermissionCode IN ('loan.read','repayment.post')
      AND (u.AccountStatus='Active' OR (u.AccountStatus='Restricted' AND p.AllowRestricted=1));
    IF NOT v_CanRead THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
    SET v_AsOf=fn_temporal_utc();
    SELECT CAST(v_Borrower AS CHAR) AS BorrowerID,v_AsOf AS AsOfUtc;

    IF p_Loan IS NULL THEN
        SELECT CAST(l.LoanID AS CHAR) AS LoanID,CAST(q.RequestID AS CHAR) AS RequestID,
            q.Purpose,q.Principal,l.LoanState,l.ActivatedAt
        FROM LoanRequest q JOIN Loan l USING(RequestID)
        WHERE q.BorrowerID=v_Borrower
          AND (p_BeforeTime IS NULL OR l.ActivatedAt<p_BeforeTime
            OR (l.ActivatedAt=p_BeforeTime AND l.LoanID<p_BeforeID))
        ORDER BY l.ActivatedAt DESC,l.LoanID DESC LIMIT 21;
    ELSE
        IF NOT EXISTS (SELECT 1 FROM Loan l JOIN LoanRequest q USING(RequestID)
                       WHERE l.LoanID=p_Loan AND q.BorrowerID=v_Borrower) THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Loan unavailable';
        END IF;
        SELECT CAST(l.LoanID AS CHAR) AS LoanID,CAST(q.RequestID AS CHAR) AS RequestID,
            q.Purpose,q.Principal,l.LoanState,l.ActivatedAt,l.CompletedAt,l.ObservedCondition,l.LastEvaluatedAt,
            COALESCE(SUM(i.ScheduledPrincipal-i.RemainingPrincipal),0) AS TotalRepaid,
            COALESCE(SUM(i.RemainingPrincipal),0) AS OutstandingPrincipal,
            MIN(CASE WHEN i.RemainingPrincipal>0 THEN i.DueDate END) AS NextUnpaidDueDate,
            COALESCE(SUM(CASE WHEN i.DueDate<DATE(v_AsOf) THEN i.RemainingPrincipal ELSE 0 END),0) AS OverduePrincipal,
            MIN(CASE WHEN i.DueDate<DATE(v_AsOf) AND i.RemainingPrincipal>0 THEN i.DueDate END) AS OldestOverdueDueDate,
            COALESCE(DATEDIFF(DATE(v_AsOf),
                MIN(CASE WHEN i.DueDate<DATE(v_AsOf) AND i.RemainingPrincipal>0 THEN i.DueDate END)),0) AS DaysPastDue,
            v_CanPost AND l.LoanState='Active' AND SUM(i.RemainingPrincipal)>0 AS CanPost
        FROM Loan l JOIN LoanRequest q USING(RequestID)
        LEFT JOIN (
            SELECT s.LoanID,s.DueDate,s.ScheduledPrincipal,b.RemainingPrincipal
            FROM Installment s JOIN v_installment_remaining b USING (LoanID,InstallmentNumber,DueDate)
            WHERE s.LoanID=p_Loan
        ) i USING(LoanID)
        WHERE l.LoanID=p_Loan
        GROUP BY l.LoanID,q.RequestID,q.Purpose,q.Principal,l.LoanState,l.ActivatedAt,l.CompletedAt,
                 l.ObservedCondition,l.LastEvaluatedAt;

        SELECT s.InstallmentNumber,s.DueDate,s.ScheduledPrincipal,
            s.ScheduledPrincipal-b.RemainingPrincipal AS PaidPrincipal,b.RemainingPrincipal
        FROM Installment s JOIN v_installment_remaining b USING (LoanID,InstallmentNumber,DueDate)
        WHERE s.LoanID=p_Loan ORDER BY s.DueDate,s.InstallmentNumber;

        SELECT RepaymentNumber,CAST(OperationID AS CHAR) AS OperationID,Amount,PostedAt
        FROM Repayment WHERE LoanID=p_Loan AND (p_BeforePayment IS NULL OR RepaymentNumber<p_BeforePayment)
        ORDER BY RepaymentNumber DESC LIMIT 11;
    END IF;
    COMMIT;
END //
DELIMITER ;
