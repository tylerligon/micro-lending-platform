-- RQ-05 project-wide exception summary. Drill-down and role checks are outside the measured SELECT.
WITH balances AS (
    SELECT l.LoanID, q.BorrowerID, l.LastEvaluatedAt,
           SUM(i.RemainingPrincipal) AS OutstandingPrincipal,
           SUM(CASE WHEN i.DueDate < %(as_of)s THEN i.RemainingPrincipal ELSE 0 END) AS OverduePrincipal,
           SUM(i.DueDate < %(as_of)s AND i.RemainingPrincipal > 0) AS OverdueInstallments,
           MIN(CASE WHEN i.DueDate < %(as_of)s AND i.RemainingPrincipal > 0 THEN i.DueDate END) AS OldestDueDate
    FROM Loan l JOIN LoanRequest q USING (RequestID) JOIN v_installment_remaining i USING (LoanID)
    WHERE l.LoanState = 'Active'
    GROUP BY l.LoanID, q.BorrowerID, l.LastEvaluatedAt
), exceptions AS (
    SELECT *, DATEDIFF(%(as_of)s, OldestDueDate) AS DaysPastDue
    FROM balances
    WHERE OverduePrincipal > 0 AND DATEDIFF(%(as_of)s, OldestDueDate) >= %(min_days)s
)
SELECT *, COUNT(*) OVER () AS TotalLoans, SUM(OverduePrincipal) OVER () AS TotalOverduePrincipal
FROM exceptions
ORDER BY DaysPastDue DESC, LoanID
