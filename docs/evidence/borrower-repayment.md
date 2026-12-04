# Borrower repayment browser verification

The working changes over `cc91e39` ran on MySQL 8.4.9 with Chrome 158,
Playwright 1.65.2, and independent Lending, Dashboard, and Reporting processes
against a disposable ODS. The test originated the $600 request in the borrower
workspace, approved it from the review queue and funded it in the marketplace.
[Runbook](../Borrower_Repayment.md#browser-verification) ·
[Browser checks](../../tests/borrower_repayment/browser.cjs) ·
[Database, dashboard and reporting checks](../../tests/borrower_repayment/live.py)

| Acceptance coverage | Observed result |
| --- | --- |
| FR-17–21 / AC-11–13 | The Restricted Borrower opened their owned $600 loan. A $250 repayment showed $200 and $50 allocations. The schedule showed remaining principal of $0, $150, and $200, and the loan balance was $350. Payments of $150 and $200 brought the balance to zero and the loan to Repaid without changing any scheduled amounts or due dates. |
| FR-30 / AC-15 | The browser lost the response after the $250 payment committed. Reload restored the original intent. Retrying displayed the same receipt with one recorded payment. An exact retry after settlement still returned that original receipt. A new payment on the Repaid loan was denied. |
| SEC-01, SEC-05 and SEC-14 | The signed-out caller was denied. Another Borrower received the same code for a read of someone else’s loan as for a nonexistent loan and could not post to the target. The form blocked fractional cents. The API denied missing CSRF and an over-balance payment. The runtime login could not read base repayment and allocation tables directly. |
| FR-19, FR-24 and SEC-14 | A separate fixture returned 11 posted repayments over pages of 10 and one. Revoking repayment permission removed the posting capability and denied a replay. Revoking loan-read permission denied the next detail request. |
| FR-28, FR-43, FR-47 / AC-27, AC-40, AC-44 | MySQL recorded one completion event and one success event per payment. Business audit and temporal history identified the signed-in Borrower and technical account. |
| FR-33–35 and FR-39–42 / AC-25 and AC-36–39 browser slice | The Auditor's browser found the same $250 repayment in the dashboard drill-down. A load after the first payment added exactly 25,000 cents to quarterly repayments. A load after settlement added 60,000 cents in total across the three payments. Repeated loads preserved the published rows. |

The borrower intake, admin review, marketplace, and independent-service
regression suites passed on disposable MySQL. All 13 console and assessment
unit tests and the temporal SQL generation and baseline design checks passed.
