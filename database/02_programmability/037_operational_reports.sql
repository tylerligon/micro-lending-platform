-- Install after lending. Use the existing trusted lending gateway and entitlement policy.
START TRANSACTION;
INSERT INTO Permission (PermissionCode,AdministratorScope,AuditorScope,AllowRestricted) VALUES
 ('reports.monthly.read','ALL','ALL',0), ('reports.review_queue.read','ALL','ALL',0);
INSERT INTO RolePermission VALUES
 ('Administrator','reports.monthly.read','ALL'), ('Auditor','reports.monthly.read','ALL'),
 ('Administrator','reports.review_queue.read','ALL'), ('Auditor','reports.review_queue.read','ALL');
COMMIT;

CREATE VIEW v_operational_review_queue AS
SELECT q.RequestID, q.BorrowerID, q.RequestState AS Category, q.Principal, q.SubmittedAt,
       decision.DecidedAt AS ApprovedAt, q.FundingDeadlineAt, submission.Result AS AssessmentOutcome,
       CASE q.RequestState WHEN 'PendingReview' THEN submission.CompletedAt
                           ELSE decision.DecidedAt END AS StateEnteredAt
FROM LoanRequest q
LEFT JOIN RequestEvaluation submission ON submission.RequestID=q.RequestID
     AND submission.EvaluationKind='Submission' AND submission.AttemptNumber=0
LEFT JOIN RequestEvaluation decision ON decision.RequestID=q.RequestID
     AND decision.FinalReviewMarker=1 AND decision.Decision='Approve'
WHERE q.RequestState='PendingReview' OR (q.RequestState='OpenFunding' AND NOT EXISTS (
    SELECT 1 FROM FundingCommitment c WHERE c.RequestID=q.RequestID AND c.CommitmentState='Pending'
));

DELIMITER //
CREATE PROCEDURE sp_rq06_monthly(
 IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_First DATE, IN p_Last DATE,
 IN p_After DATE, IN p_Limit INT
)
SQL SECURITY DEFINER
BEGIN
 DECLARE v_Role VARCHAR(16);
 DECLARE v_AsOf DATETIME(6);
 IF p_Role IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='ROLE_REQUIRED'; END IF;
 CALL sp_require_permission(p_Actor,p_Role,'reports.monthly.read',NULL,v_Role);
 IF p_First IS NULL OR p_Last IS NULL OR DAY(p_First)<>1 OR DAY(p_Last)<>1
    OR p_First>p_Last OR p_Limit IS NULL OR p_Limit NOT BETWEEN 1 AND 101 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT';
 END IF;
 SET v_AsOf=fn_lending_now();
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
END //

CREATE PROCEDURE sp_rq07_review_queue(
 IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_Category VARCHAR(20),
 IN p_From DATETIME(6), IN p_Through DATETIME(6), IN p_AfterTime DATETIME(6),
 IN p_AfterID BIGINT UNSIGNED, IN p_Limit INT
)
SQL SECURITY DEFINER
BEGIN
 DECLARE v_Role VARCHAR(16);
 DECLARE v_AsOf DATETIME(6);
 IF p_Role IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='ROLE_REQUIRED'; END IF;
 CALL sp_require_permission(p_Actor,p_Role,'reports.review_queue.read',NULL,v_Role);
 IF (p_Category IS NOT NULL AND BINARY p_Category NOT IN ('PendingReview','OpenFunding'))
    OR p_From>p_Through OR p_Limit IS NULL OR p_Limit NOT BETWEEN 1 AND 101
    OR (p_AfterTime IS NOT NULL AND p_AfterID IS NULL) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INVALID_INPUT';
 END IF;
 SET v_AsOf=fn_lending_now();
 WITH eligible AS (
   SELECT * FROM v_operational_review_queue
   WHERE (Category='PendingReview' OR FundingDeadlineAt>v_AsOf)
     AND (StateEnteredAt IS NULL OR StateEnteredAt<=v_AsOf)
     AND (p_Category IS NULL OR Category=p_Category)
     AND (p_From IS NULL OR SubmittedAt>=p_From)
     AND (p_Through IS NULL OR SubmittedAt<=p_Through)
 ), totals AS (
   SELECT COUNT(*) AS TotalRows FROM eligible
 ), page AS (
   SELECT * FROM eligible
   WHERE p_AfterID IS NULL OR (StateEnteredAt IS NULL AND p_AfterTime IS NOT NULL)
      OR StateEnteredAt>p_AfterTime OR (StateEnteredAt<=>p_AfterTime AND RequestID>p_AfterID)
   ORDER BY StateEnteredAt IS NULL, StateEnteredAt, RequestID LIMIT p_Limit
 )
 SELECT v_AsOf AS AsOf, totals.TotalRows, page.*,
   TIMESTAMPDIFF(SECOND, page.StateEnteredAt, v_AsOf) AS ElapsedSeconds,
   (SELECT MAX(n.CreatedAt) FROM OversightNote n
    WHERE n.RequestID=page.RequestID AND n.CreatedAt<=v_AsOf) AS LatestNoteAt
 FROM totals LEFT JOIN page ON TRUE ORDER BY page.StateEnteredAt IS NULL, page.StateEnteredAt, page.RequestID;
END //

CREATE PROCEDURE sp_rq07_review_inputs(
 IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16), IN p_Request BIGINT UNSIGNED
)
SQL SECURITY DEFINER
BEGIN
 DECLARE v_Role VARCHAR(16);
 DECLARE v_AsOf DATETIME(6);
 IF p_Role IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='ROLE_REQUIRED'; END IF;
 CALL sp_require_permission(p_Actor,p_Role,'reports.review_queue.read',NULL,v_Role);
 IF NOT EXISTS (SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Administrator') THEN
   SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='ROLE_REQUIRED';
 END IF;
 CALL sp_require_permission(p_Actor,p_Role,'request.review',NULL,v_Role);
 SET v_AsOf=fn_lending_now();
 SELECT v_AsOf AS AsOf, q.RequestID, q.Purpose, q.InstallmentCount, q.PolicyCode,
        q.SubmittedIncomeCipher, q.SubmittedObligationsCipher, e.Result AS AssessmentOutcome,
        e.NoDelinquencyPass, e.AffordabilityPass
 FROM v_operational_review_queue visible JOIN LoanRequest q USING(RequestID)
 LEFT JOIN RequestEvaluation e ON e.RequestID=q.RequestID AND e.EvaluationKind='Submission' AND e.AttemptNumber=0
 WHERE visible.RequestID=p_Request AND (visible.Category='PendingReview' OR visible.FundingDeadlineAt>v_AsOf)
   AND (visible.StateEnteredAt IS NULL OR visible.StateEnteredAt<=v_AsOf);
END //
DELIMITER ;
