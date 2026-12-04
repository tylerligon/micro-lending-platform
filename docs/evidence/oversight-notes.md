# Oversight notes verification

The AC-18 suite ran against a disposable MySQL 8.4.9 installation with
Chrome 158 and Playwright 1.65.2, using fictional request and loan fixtures.
[Runbook](../Oversight_Notes.md) · [MySQL and HTTP tests](../../tests/oversight_notes/live.py) ·
[Browser tests](../../tests/oversight_notes/browser.cjs)

| Coverage | Observed result |
| --- | --- |
| FR-23 / BR-25 / AC-18 | The Administrator added notes to a request and a loan. A correction on the same loan kept both entries visible and referenced the original. Cross-target and missing-note corrections, missing and double targets, unknown records, and invalid text were rejected. |
| Financial isolation | Before and after rows matched in LoanRequest, Loan, Installment, Repayment, RepaymentAllocation, FundingCommitment, and RequestEvaluation. |
| Authorization and immutability | The Auditor could read history. The Auditor, Borrower and Lender could not write it. The Borrower and Lender could not read it. A revoked Administrator append grant took effect in the existing session. The API rejected missing CSRF, cross-origin writes and supplied actor/time. The Lending account could not read or modify the table directly. Update and delete triggers also rejected privileged SQL. |
| Attribution and audit atomicity | The stored notes and their `NoteAppended` events matched on the authenticated Administrator and UTC timestamp. The events also recorded the Lending runtime account. Audit changes contained only target and correction IDs. An injected audit-write failure rolled back the note and success event and left a separately committed failure linked to the HTTP correlation ID. |
| Browser history and recovery | The browser rendered markup as text, round-tripped 4,000 emoji, and paged through request history without mixing loan notes into it. A simulated lost response after commit required a history refresh before another submission and showed one saved entry. Review and Delinquency linked to the correct target. The review queue picked up the latest request note timestamp. |

A populated upgrade from `ed36c23` passed the new ODS census and preserved a
pre-existing note along with request, loan, installment, repayment, history,
and audit rows. The upgraded Lending runtime appended a correction to that
note, and the Auditor reader returned both.

The Borrower Workspace, Lender Marketplace, Review, Delinquency, Audit Trail,
Borrower Repayment, and independent service suites passed. The 13 console and assessment unit tests, generated
temporal SQL check, and 5,067 baseline design assertions passed.
