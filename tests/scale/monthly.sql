-- RQ-06 shared report semantics, including UTC cutoff, zero months, running sums and grand totals.
WITH RECURSIVE months AS (
    SELECT CAST(%(first)s AS DATE) AS MonthUTC
    UNION ALL
    SELECT MonthUTC + INTERVAL 1 MONTH FROM months WHERE MonthUTC < %(last)s
), posted AS (
    SELECT CAST(DATE_FORMAT(PostedAt, '%%Y-%%m-01') AS DATE) AS MonthUTC,
           COUNT(*) AS RepaymentCount, COUNT(DISTINCT LoanID) AS DistinctLoans,
           SUM(Amount) AS TotalPrincipal, ROUND(AVG(Amount), 2) AS AverageRepayment
    FROM Repayment
    WHERE PostedAt >= %(first)s AND PostedAt < LAST_DAY(%(last)s) + INTERVAL 1 DAY
      AND PostedAt <= %(as_of)s
    GROUP BY MonthUTC
), report AS (
    SELECT m.MonthUTC, COALESCE(p.RepaymentCount, 0) AS RepaymentCount,
           COALESCE(p.DistinctLoans, 0) AS DistinctLoans,
           COALESCE(p.TotalPrincipal, 0.00) AS TotalPrincipal, p.AverageRepayment,
           SUM(COALESCE(p.TotalPrincipal, 0.00)) OVER (ORDER BY m.MonthUTC) AS RunningPrincipal
    FROM months m LEFT JOIN posted p USING (MonthUTC)
)
SELECT *, SUM(RepaymentCount) OVER () AS TotalRepaymentCount,
          SUM(TotalPrincipal) OVER () AS GrandTotalPrincipal
FROM report
ORDER BY MonthUTC
