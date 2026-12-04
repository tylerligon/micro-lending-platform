# Delinquency verification

The changes over `d397230` ran on MySQL 8.4.9 with Chrome 158 and Playwright
1.65.2. The suite used a disposable ODS and a controlled UTC clock. It seeded
two fictional schedules and then ran real commands from the worker,
Administrator and Borrower accounts.
[Runbook](../Delinquency.md#install-and-verify) ·
[Worker and transaction tests](../../tests/delinquency/live.py) ·
[Browser tests](../../tests/delinquency/browser.cjs)

| Acceptance coverage | Observed result |
| --- | --- |
| FR-22 / AC-17 UTC boundary | On Jan 15 the first $200 installment was due and the loan remained Current. At Jan 16 00:00 UTC it was $200 overdue and one day past due. A second daily sweep on the same UTC date skipped already evaluated loans. |
| FR-22 / AC-17 scheduled recovery | A forced audit failure rolled back the loan observation, temporal version and transition event. A separate failed-attempt event persisted. The worker continued to the other loan and recovered the failed loan on a later sweep. Two concurrent one-shot workers recorded one daily observation for the remaining Active loan. |
| FR-19, FR-22 / AC-17 and AC-30 repayment slice | The Restricted Borrower's $250 payment cleared delinquency on loan 701 with $350 outstanding. Loan 702 stayed Delinquent and the account stayed Restricted. Final payment settled loan 701 and the next daily sweep skipped it. Schedule rows were preserved. |
| FR-22 / AC-17 on-demand | On Feb 16 the Administrator's browser reported $150 overdue from Feb 15, one day past due. Rechecking two seconds later advanced LastEvaluatedAt with no duplicate condition-change event. The settled loan returned Current with its original observation time. |
| FR-28, FR-43, FR-47 / AC-40 and AC-44 slice | The scheduled transition and temporal version identified the technical worker. The manual transition identified the Administrator as initiator and the Lending runtime as technical account. Access checks rejected Auditor requests, missing CSRF, supplied actor/time, a nonexistent loan, a revoked grant and cross-account SQL execution. |

The credit workflow, borrower repayment, Audit Trail, and independent-service
suites also passed on disposable MySQL. All 13 console and assessment unit
tests, the generated temporal SQL check, and the baseline design validator
passed.

A populated upgrade from `d397230` passed the updated ODS census and
restored the Lending grant for the replaced borrower loan reader. Before and
after rows matched in LoanRequest, Loan, LoanHistory, Installment,
InstallmentHistory, Repayment and AuditEvent.
