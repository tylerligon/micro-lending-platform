-- The gateway has EXECUTE only on the public sp_dashboard_* DEFINER entry
-- points. Each read entry point expects a fresh connection.
CREATE TABLE DashboardFinancialDay (
    DayUTC DATE PRIMARY KEY,
    ActivationRevision BIGINT UNSIGNED NOT NULL,
    RepaymentRevision BIGINT UNSIGNED NOT NULL
) ENGINE = InnoDB;

CREATE INDEX ix_dashboard_activated ON Loan (ActivatedAt, LoanID);
CREATE INDEX ix_dashboard_posted ON Repayment (PostedAt, LoanID, RepaymentNumber);

DELIMITER //

CREATE PROCEDURE sp_require_dashboard_scope(IN p_Actor BIGINT UNSIGNED)
SQL SECURITY INVOKER
BEGIN
    DECLARE v_Role VARCHAR(16);
    CALL sp_lock_policy();

    -- The existing Administrator/Auditor summary grants both have ALL scope.
    -- Require both on the same active role for the complete four-metric result.
    SELECT r.RoleCode INTO v_Role
    FROM `User` AS u
    JOIN UserRole AS ur ON ur.UserID = u.UserID AND ur.ActiveMarker = 1
    JOIN `Role` AS r ON r.RoleCode = ur.RoleCode AND r.IsActive = 1
    JOIN RolePermission AS request_scope ON request_scope.RoleCode = r.RoleCode
        AND request_scope.PermissionCode = 'request.read' AND request_scope.ScopeCode = 'ALL'
    JOIN RolePermission AS loan_scope ON loan_scope.RoleCode = r.RoleCode
        AND loan_scope.PermissionCode = 'loan.read' AND loan_scope.ScopeCode = 'ALL'
    WHERE u.UserID = p_Actor AND u.AccountStatus = 'Active'
        AND r.RoleClass IN ('Administrator', 'Auditor')
    ORDER BY r.RoleCode
    LIMIT 1 FOR SHARE;

    IF v_Role IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Permission denied';
    END IF;
END //

CREATE PROCEDURE sp_daily_ods_snapshot(
    IN p_Actor BIGINT UNSIGNED,
    IN p_DayUTC DATE,
    IN p_CutoffUTC DATETIME(6),
    IN p_IncludeComparison BOOLEAN
)
SQL SECURITY INVOKER
BEGIN
    DECLARE v_DayStart DATETIME(6);
    DECLARE v_NextMidnight DATETIME(6);
    DECLARE v_RequestsSubmitted BIGINT UNSIGNED;
    DECLARE v_LoansActivated BIGINT UNSIGNED;
    DECLARE v_FundedPrincipal DECIMAL(65,2);
    DECLARE v_RepaymentCount BIGINT UNSIGNED;
    DECLARE v_RepaymentsPosted DECIMAL(65,2);

    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    SET v_DayStart = p_DayUTC;
    SET v_NextMidnight = v_DayStart + INTERVAL 1 DAY;
    IF v_DayStart IS NULL OR v_NextMidnight IS NULL OR p_CutoffUTC IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'UTC day and cutoff are required';
    END IF;

    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION;
    CALL sp_require_dashboard_scope(p_Actor);

    -- The totals and comparison metadata use the same InnoDB read view.
    -- The business-event cutoff is inclusive. The UTC day end is exclusive.
    WITH submitted AS (
        SELECT COUNT(*) AS RequestsSubmitted
        FROM LoanRequest
        WHERE SubmittedAt >= v_DayStart AND SubmittedAt < v_NextMidnight
            AND SubmittedAt <= p_CutoffUTC
    ), activated AS (
        SELECT COUNT(*) AS LoansActivated,
            COALESCE(SUM(q.Principal), 0.00) AS FundedPrincipal
        FROM Loan AS l
        JOIN LoanRequest AS q ON q.RequestID = l.RequestID
        WHERE l.ActivatedAt >= v_DayStart AND l.ActivatedAt < v_NextMidnight
            AND l.ActivatedAt <= p_CutoffUTC
    ), posted AS (
        SELECT COUNT(*) AS RepaymentCount, COALESCE(SUM(Amount), 0.00) AS RepaymentsPosted
        FROM Repayment
        WHERE PostedAt >= v_DayStart AND PostedAt < v_NextMidnight
            AND PostedAt <= p_CutoffUTC
    )
    SELECT submitted.RequestsSubmitted, activated.LoansActivated, activated.FundedPrincipal,
        posted.RepaymentCount, posted.RepaymentsPosted
    INTO v_RequestsSubmitted, v_LoansActivated, v_FundedPrincipal, v_RepaymentCount, v_RepaymentsPosted
    FROM submitted CROSS JOIN activated CROSS JOIN posted;

    SELECT p_DayUTC AS DayUTC, p_CutoffUTC AS CutoffUTC, v_RequestsSubmitted AS RequestsSubmitted,
        v_LoansActivated AS LoansActivated, v_FundedPrincipal AS FundedPrincipal,
        v_RepaymentsPosted AS RepaymentsPosted;
    IF p_IncludeComparison THEN
        SELECT COALESCE(s.Revision, 0) AS Revision,
            COALESCE(f.ActivationRevision, 0) AS ActivationRevision,
            COALESCE(f.RepaymentRevision, 0) AS RepaymentRevision,
            v_RepaymentCount AS RepaymentCount
        FROM (SELECT p_DayUTC AS DayUTC) AS chosen
        LEFT JOIN DashboardSubmissionDay AS s ON s.DayUTC = chosen.DayUTC
        LEFT JOIN DashboardFinancialDay AS f ON f.DayUTC = chosen.DayUTC;
    END IF;
    COMMIT;
END //

-- Preserve the original trusted SQL caller's signature, result and privileges.
CREATE PROCEDURE sp_daily_ods_metrics(
    IN p_Actor BIGINT UNSIGNED, IN p_DayUTC DATE, IN p_CutoffUTC DATETIME(6)
)
SQL SECURITY INVOKER
BEGIN
    CALL sp_daily_ods_snapshot(p_Actor, p_DayUTC, p_CutoffUTC, FALSE);
END //

CREATE PROCEDURE sp_dashboard_summary(IN p_Actor BIGINT UNSIGNED, IN p_DayUTC DATE)
SQL SECURITY DEFINER
BEGIN
    CALL sp_daily_ods_snapshot(p_Actor, p_DayUTC, UTC_TIMESTAMP(6), TRUE);
END //

CREATE PROCEDURE sp_dashboard_requests(
    IN p_Actor BIGINT UNSIGNED, IN p_DayUTC DATE, IN p_CutoffUTC DATETIME(6),
    IN p_Revision BIGINT UNSIGNED, IN p_Offset BIGINT UNSIGNED, IN p_Size INT
)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Revision BIGINT UNSIGNED;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION;
    CALL sp_require_dashboard_scope(p_Actor);
    IF p_DayUTC IS NULL OR p_CutoffUTC IS NULL OR p_Offset IS NULL
        OR p_Size IS NULL OR p_Size NOT BETWEEN 1 AND 20 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Invalid dashboard page';
    END IF;
    SELECT COALESCE(MAX(Revision), 0) INTO v_Revision
    FROM DashboardSubmissionDay WHERE DayUTC = p_DayUTC;
    IF NOT (v_Revision <=> p_Revision) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Dashboard refresh required';
    END IF;

    SELECT RequestID, SubmittedAt
    FROM LoanRequest
    WHERE SubmittedAt >= p_DayUTC AND SubmittedAt < p_DayUTC + INTERVAL 1 DAY
        AND SubmittedAt <= p_CutoffUTC
    ORDER BY SubmittedAt, RequestID
    LIMIT p_Size OFFSET p_Offset;
    COMMIT;
END //

CREATE PROCEDURE sp_dashboard_financial_page(
    IN p_Actor BIGINT UNSIGNED, IN p_DayUTC DATE, IN p_CutoffUTC DATETIME(6),
    IN p_Revision BIGINT UNSIGNED, IN p_Offset BIGINT UNSIGNED, IN p_Size INT,
    IN p_Metric VARBINARY(32)
)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Revision BIGINT UNSIGNED;
    DECLARE v_NextMidnight DATETIME(6);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;
    START TRANSACTION;
    CALL sp_require_dashboard_scope(p_Actor);
    SET v_NextMidnight = p_DayUTC + INTERVAL 1 DAY;
    IF v_NextMidnight IS NULL OR p_CutoffUTC IS NULL OR p_Offset IS NULL
        OR p_Size IS NULL OR p_Size NOT BETWEEN 1 AND 20
        OR p_Metric IS NULL OR p_Metric NOT IN ('loans', 'funded-principal', 'repayments') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Invalid dashboard page';
    END IF;

    -- Keep the revision and the ordered page in the same committed read view.
    SELECT COALESCE(MAX(IF(p_Metric = 'repayments', RepaymentRevision, ActivationRevision)), 0)
    INTO v_Revision
    FROM DashboardFinancialDay WHERE DayUTC = p_DayUTC;
    IF NOT (v_Revision <=> p_Revision) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Dashboard refresh required';
    END IF;

    IF p_Metric = 'repayments' THEN
        SELECT LoanID, RepaymentNumber, PostedAt, Amount
        FROM Repayment
        WHERE PostedAt >= p_DayUTC AND PostedAt < v_NextMidnight AND PostedAt <= p_CutoffUTC
        ORDER BY PostedAt, LoanID, RepaymentNumber
        LIMIT p_Size OFFSET p_Offset;
    ELSEIF p_Metric = 'funded-principal' THEN
        SELECT l.LoanID, l.ActivatedAt, q.Principal
        FROM Loan AS l
        JOIN LoanRequest AS q ON q.RequestID = l.RequestID
        WHERE l.ActivatedAt >= p_DayUTC AND l.ActivatedAt < v_NextMidnight AND l.ActivatedAt <= p_CutoffUTC
        ORDER BY l.ActivatedAt, l.LoanID
        LIMIT p_Size OFFSET p_Offset;
    ELSE
        SELECT LoanID, ActivatedAt
        FROM Loan
        WHERE ActivatedAt >= p_DayUTC AND ActivatedAt < v_NextMidnight AND ActivatedAt <= p_CutoffUTC
        ORDER BY ActivatedAt, LoanID
        LIMIT p_Size OFFSET p_Offset;
    END IF;
    COMMIT;
END //

CREATE PROCEDURE sp_dashboard_touch_financial_days(
    IN p_Activation BOOLEAN, IN p_OldAt DATETIME(6), IN p_NewAt DATETIME(6)
)
SQL SECURITY INVOKER
BEGIN
    -- A same-day correction advances once. A move advances both days.
    INSERT INTO DashboardFinancialDay (DayUTC, ActivationRevision, RepaymentRevision)
    SELECT affected.DayUTC, p_Activation, NOT p_Activation
    FROM (SELECT DATE(p_OldAt) AS DayUTC UNION SELECT DATE(p_NewAt)) AS affected
    WHERE affected.DayUTC IS NOT NULL
    ORDER BY affected.DayUTC
    ON DUPLICATE KEY UPDATE ActivationRevision = ActivationRevision + p_Activation,
        RepaymentRevision = RepaymentRevision + (NOT p_Activation);
END //

CREATE TRIGGER trg_dashboard_loan_insert AFTER INSERT ON Loan
FOR EACH ROW CALL sp_dashboard_touch_financial_days(TRUE, NULL, NEW.ActivatedAt) //

CREATE TRIGGER trg_dashboard_loan_update AFTER UPDATE ON Loan
FOR EACH ROW
BEGIN
    IF NEW.LoanID <> OLD.LoanID OR NEW.RequestID <> OLD.RequestID
        OR NEW.ActivatedAt <> OLD.ActivatedAt THEN
        CALL sp_dashboard_touch_financial_days(TRUE, OLD.ActivatedAt, NEW.ActivatedAt);
    END IF;
END //

CREATE TRIGGER trg_dashboard_loan_delete AFTER DELETE ON Loan
FOR EACH ROW CALL sp_dashboard_touch_financial_days(TRUE, OLD.ActivatedAt, NULL) //

CREATE TRIGGER trg_dashboard_principal_update AFTER UPDATE ON LoanRequest
FOR EACH ROW
BEGIN
    DECLARE v_ActivatedAt DATETIME(6);
    IF NEW.Principal <> OLD.Principal THEN
        -- The FK locks the request on assignment. Use a current read to
        -- account for a loan committed after this writer's earlier snapshot.
        SELECT ActivatedAt INTO v_ActivatedAt
        FROM Loan WHERE RequestID = NEW.RequestID FOR SHARE;
        IF v_ActivatedAt IS NOT NULL THEN
            CALL sp_dashboard_touch_financial_days(TRUE, v_ActivatedAt, NULL);
        END IF;
    END IF;
END //

CREATE TRIGGER trg_dashboard_repayment_insert AFTER INSERT ON Repayment
FOR EACH ROW CALL sp_dashboard_touch_financial_days(FALSE, NULL, NEW.PostedAt) //

CREATE TRIGGER trg_dashboard_repayment_update AFTER UPDATE ON Repayment
FOR EACH ROW
BEGIN
    IF NEW.LoanID <> OLD.LoanID OR NEW.RepaymentNumber <> OLD.RepaymentNumber
        OR NEW.PostedAt <> OLD.PostedAt OR NEW.Amount <> OLD.Amount THEN
        CALL sp_dashboard_touch_financial_days(FALSE, OLD.PostedAt, NEW.PostedAt);
    END IF;
END //

CREATE TRIGGER trg_dashboard_repayment_delete AFTER DELETE ON Repayment
FOR EACH ROW CALL sp_dashboard_touch_financial_days(FALSE, OLD.PostedAt, NULL) //

-- RequestID is immutable and deletes are prohibited by the retention trigger.
-- Invalidate each affected day when the submission time changes.
CREATE TRIGGER trg_submission_day_insert AFTER INSERT ON LoanRequest
FOR EACH ROW
BEGIN
    IF NEW.SubmittedAt IS NOT NULL THEN
        INSERT INTO DashboardSubmissionDay VALUES (DATE(NEW.SubmittedAt), 1)
        ON DUPLICATE KEY UPDATE Revision = Revision + 1;
    END IF;
END //

CREATE TRIGGER trg_submission_day_update AFTER UPDATE ON LoanRequest
FOR EACH ROW
BEGIN
    IF NOT (NEW.SubmittedAt <=> OLD.SubmittedAt) THEN
        IF OLD.SubmittedAt IS NOT NULL THEN
            INSERT INTO DashboardSubmissionDay VALUES (DATE(OLD.SubmittedAt), 1)
            ON DUPLICATE KEY UPDATE Revision = Revision + 1;
        END IF;
        IF NEW.SubmittedAt IS NOT NULL AND NOT (DATE(NEW.SubmittedAt) <=> DATE(OLD.SubmittedAt)) THEN
            INSERT INTO DashboardSubmissionDay VALUES (DATE(NEW.SubmittedAt), 1)
            ON DUPLICATE KEY UPDATE Revision = Revision + 1;
        END IF;
    END IF;
END //

DELIMITER ;
