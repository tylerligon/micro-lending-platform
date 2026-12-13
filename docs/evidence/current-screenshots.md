# Current application screens

These captures show the running Micro-Lending Platform at `e626ef5e8d0d84d094e8fc7cd19f6279565038d9` on December 12, 2026. The exact-commit evaluator built a fresh, private MySQL 8.0.46 database, DuckDB 1.4.3 warehouse, and MySQL reporting schema from the fictional classroom seed. Lending, Dashboard, and Reporting ran separately on loopback. Chromium used a separate browser context for each role. All visible accounts, financial figures, and records are fictional.

The walkthrough created and submitted request **107** for **$505.00**, passed automatic assessment, approved the request, and activated loan **503** through a confirmed lender contribution. Repayment **503/1** posted **$125.00**, allocated it to the first installment, and left **$380.00** outstanding. The dashboard and operational reports were checked against those same browser actions. The delinquency and notes views use the existing seeded loan **501**.

| Area | Capture | What to look for |
| --- | --- | --- |
| Borrower workspace | [Intake and request list](screenshots/current/01-borrower-intake.png) | Saved profile, draft form, and request 107 awaiting review |
| Administration | [Review queue](screenshots/current/02-administrator-review-queue.png), [Role and permission controls](screenshots/current/03a-role-permission-controls.png), [Workflow controls](screenshots/current/03-entitlement-administration.png) | Assessment and review, role/membership inputs, and the enabled rules table |
| Lender | [Marketplace](screenshots/current/04-lender-marketplace.png), [Funded loans](screenshots/current/06-lender-funded-loans.png), [Loan schedule](screenshots/current/07-lender-loan-schedule.png) | Fundable request 107, applied commitments, and the lender-scoped schedule, repayment, and allocation for loan 503 |
| Borrower repayment | [Repayment receipt and schedule](screenshots/current/05-borrower-repayment.png) | Confirmed $125.00 receipt, allocation, and refreshed $380.00 outstanding balance |
| Dashboard | [Submitted requests](screenshots/current/08-dashboard-requests.png), [Activated loans](screenshots/current/09-dashboard-activations.png), [Funded principal](screenshots/current/10-dashboard-funded-principal.png), [Posted repayments](screenshots/current/11-dashboard-repayments.png) | Four populated drill-downs for the same UTC day and result cutoff |
| Audit Trail | [Typed attribute history](screenshots/current/12-audit-typed-history.png), [Actor and correlation columns](screenshots/current/12a-audit-correlation.png), [Financing cycle events](screenshots/current/13-audit-financing-cycle.png) | Browser results for receipt 503/1 and the eight recorded financing events for request 107 |
| Oversight | [Delinquency evaluation](screenshots/current/14-administrator-delinquency.png), [Oversight notes](screenshots/current/15-oversight-notes.png) | Current condition for loan 501 and the appended classroom follow-up note |
| Operational reports | [Monthly repayment summary](screenshots/current/16-operational-monthly-report.png), [Installment worklist](screenshots/current/17-lender-installment-worklist.png), [Delinquency exceptions](screenshots/current/18-lender-delinquency-exceptions.png) | $125.00 December repayment summary, unpaid installments on loan 503, and the loan 501 delinquency exception |

The Reporting service exposes a published API and read-only database view. The authorized quarterly API check confirmed that loading the new events changed 2026-Q4 from zero activations, zero funded cents, and 45,000 repaid cents to one activation, 50,500 funded cents, and 57,500 repaid cents. [Service deployment](../Service_Deployment.md) · [Evaluator build](../Evaluator_Build.md)

The early request-paging screenshots remain linked from the [December 1 dashboard evidence](dashboard-screen.md). The [financial drill-down evidence](dashboard-financial-drilldowns.md) documents the separate multi-page and concurrent-update checks.
