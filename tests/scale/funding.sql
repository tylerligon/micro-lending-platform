-- RQ-01 public listing projection for a lender permitted to commit and activate.
-- Fictional borrowers all pass affordability; recheck live delinquency from allocations.
WITH candidates AS (
    SELECT q.RequestID, u.PublicAlias, q.Purpose, q.Principal, q.InstallmentCount,
           CAST(q.Principal - FLOOR(q.Principal * 100 / q.InstallmentCount)
                * (q.InstallmentCount - 1) / 100 AS DECIMAL(18,2)) AS LargestInstallment,
           d.DecidedAt AS ApprovedAt, q.FundingDeadlineAt AS Deadline,
           COALESCE((SELECT SUM(f.Amount) FROM FundingCommitment f
                     WHERE f.RequestID = q.RequestID AND f.CommitmentState = 'Pending'), 0) AS PendingTotal
    FROM LoanRequest q /* access_path */ JOIN `User` u ON u.UserID = q.BorrowerID
    JOIN RequestEvaluation a ON a.RequestID = q.RequestID
        AND a.EvaluationKind = 'Submission' AND a.AttemptNumber = 0 AND a.Result = 'Pass'
    JOIN RequestEvaluation d ON d.RequestID = q.RequestID AND d.FinalReviewMarker = 1 AND d.Decision = 'Approve'
    WHERE q.RequestState = 'OpenFunding' AND q.PolicyCode = 'D1'
      AND q.FundingDeadlineAt > %(as_of)s
      AND q.BorrowerID <> %(actor)s AND u.AccountStatus = 'Active'
      AND q.Principal BETWEEN %(minimum)s AND %(maximum)s AND q.InstallmentCount = %(term)s
      AND (q.FundingDeadlineAt > %(after_time)s
           OR (q.FundingDeadlineAt = %(after_time)s AND q.RequestID > %(after_id)s))
      AND NOT EXISTS (
          SELECT 1 FROM LoanRequest oq JOIN Loan l ON l.RequestID = oq.RequestID
          JOIN Installment i ON i.LoanID = l.LoanID
          WHERE oq.BorrowerID = q.BorrowerID AND l.LoanState = 'Active'
            AND i.DueDate < DATE(%(as_of)s)
            AND i.ScheduledPrincipal > COALESCE((
                SELECT SUM(ra.AllocatedPrincipal) FROM RepaymentAllocation ra
                WHERE ra.LoanID = i.LoanID AND ra.InstallmentNumber = i.InstallmentNumber
            ), 0)
      )
)
SELECT *, Principal - PendingTotal AS RemainingAmount
FROM candidates
WHERE Principal - PendingTotal >= 0.01
ORDER BY Deadline, RequestID
LIMIT 50
