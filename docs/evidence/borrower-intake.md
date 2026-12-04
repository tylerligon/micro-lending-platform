# Borrower intake browser verification

December 3, 2026. The working changes over `30da79f` ran against disposable
MySQL 8.4.9 and Lending with Chrome 158 and Playwright 1.65.2.
The test used fictional accounts and ephemeral keys.
[Runbook](../Borrower_Intake.md#browser-verification) ·
[Browser checks](../../tests/borrower/browser.cjs) ·
[Database and audit checks](../../tests/borrower/live.py)

| Acceptance coverage | Observed result |
| --- | --- |
| FR-05 through FR-07 / AC-03 | A signed-in borrower saved their profile, reloaded it, created a draft, edited it from $550 to $600, and submitted it through the browser. Another borrower could neither see nor edit the request. A POST without a CSRF token was denied. The request grid loaded 20 rows and then the one remaining row. A fictional legacy profile was updated through the same form. |
| FR-08 / AC-04 | $600 over three months reached PendingReview at $200 monthly income and Rejected at $199.99, with no external obligations or platform burden in those fixtures. Both displayed the committed result. |
| FR-08 / AC-04 recovery | An injected assessment update failure left a committed Submitted request and one unfinished evaluation. The borrower changed their current profile to $199.99, then retried from the browser. The original evaluation passed using the frozen $200 input. One assessment success and a separate durable failure were present. Replaying a completed submission was denied. |
| FR-36 through FR-38 / AC-33 through AC-35 intake coverage | A metadata change shortened the purpose field and retired the six-installment option. The stale form's invalid values failed direct service calls, the refreshed form picked up both changes, and a direct SQL create denied the retired term. An entitled administrator disabled submission through the existing workflow API. The stale action failed and the refreshed browser hid it. Re-enabling the transition restored the control. |
| FR-43 and FR-47 / AC-40 and AC-44 intake coverage | Submission events and temporal versions named the borrower and the intake login. Assessment events named the technical worker. The intake login was denied direct access to the profile ciphertext and could not update the field catalogue. |

The existing credit workflow and independent-service suites passed on MySQL
8.4.9. They cover review, funding, activation, repayment, service restarts,
and quarterly publication. All 13 console and assessment unit tests passed.
The generated temporal SQL and design checks also passed.

A separate upgrade check built the prior `30da79f` manifest, populated it with
the quarterly fixture, and applied the intake fragment. The new ODS census
passed. A before/after comparison found identical rows in LoanRequest,
LoanRequestHistory, RequestEvaluation, RequestEvaluationHistory, Loan,
Repayment, and AuditEvent.
