-- Private INVOKER routines. The gateway has EXECUTE only on the two public
-- DEFINER entry points below. All callers enter on a fresh connection.
CREATE TABLE DashboardSubmissionDay (
    DayUTC DATE PRIMARY KEY,
    Revision BIGINT UNSIGNED NOT NULL
) ENGINE = InnoDB;

CREATE INDEX ix_dashboard_submitted ON LoanRequest (SubmittedAt, RequestID);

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
    OUT p_Revision BIGINT UNSIGNED
)
SQL SECURITY INVOKER
BEGIN
    DECLARE v_DayStart DATETIME(6);
    DECLARE v_NextMidnight DATETIME(6);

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
    -- Plain reads here and below share one InnoDB read view.
    SELECT COALESCE(MAX(Revision), 0) INTO p_Revision
    FROM DashboardSubmissionDay WHERE DayUTC = p_DayUTC;

    -- One statement gives all four measures the same committed read view.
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
        SELECT COALESCE(SUM(Amount), 0.00) AS RepaymentsPosted
        FROM Repayment
        WHERE PostedAt >= v_DayStart AND PostedAt < v_NextMidnight
            AND PostedAt <= p_CutoffUTC
    )
    SELECT p_DayUTC AS DayUTC, p_CutoffUTC AS CutoffUTC, submitted.RequestsSubmitted,
        activated.LoansActivated, activated.FundedPrincipal, posted.RepaymentsPosted
    FROM submitted CROSS JOIN activated CROSS JOIN posted;

    COMMIT;
END //

-- Preserve the original trusted SQL caller's signature, result and privileges.
CREATE PROCEDURE sp_daily_ods_metrics(
    IN p_Actor BIGINT UNSIGNED, IN p_DayUTC DATE, IN p_CutoffUTC DATETIME(6)
)
SQL SECURITY INVOKER
BEGIN
    DECLARE v_Revision BIGINT UNSIGNED;
    CALL sp_daily_ods_snapshot(p_Actor, p_DayUTC, p_CutoffUTC, v_Revision);
END //

CREATE PROCEDURE sp_dashboard_summary(IN p_Actor BIGINT UNSIGNED, IN p_DayUTC DATE)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Revision BIGINT UNSIGNED;
    CALL sp_daily_ods_snapshot(p_Actor, p_DayUTC, UTC_TIMESTAMP(6), v_Revision);
    SELECT v_Revision AS Revision;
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
