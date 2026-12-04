# Audit Trail browser verification

The working changes over `de662ce` ran on MySQL 8.4.9, Chrome 158,
and Playwright 1.65.2 against a disposable Lending service and ODS.
The fixture used signed-in API operations to submit, review, fund and
repay a fictional request. A separate fixture used a privileged correction
to produce a value-to-NULL transition.
[Runbook](../Audit_Trail.md#browser-verification) ·
[Browser checks](../../tests/audit_trail/browser.cjs) ·
[Database fixture and audit checks](../../tests/audit_trail/live.py)

| Acceptance coverage | Observed result |
| --- | --- |
| FR-45 / AC-42 search and paging | The browser opened a request timeline with up to 20 rows per page. Next and Previous had no duplicate boundary rows, and a cursor reused with different filters was rejected. Request, source table, composite record key, verified actor, technical account and UTC filters were exercised. |
| FR-43 and FR-45 / AC-40 and AC-42 values and as-of | A window starting at a purpose edit still showed the prior purpose. The edit disappeared when used as the exclusive end. The API preserved changes to and from NULL, and HTML-like text rendered as text. At the effective boundary, as-of detail showed a linked $50 repayment allocation under the correct request. |
| SEC-07 / AC-42 redaction | The Administrator saw the terminal explanation. The Auditor saw its redaction in both the timeline and as-of detail. Financial envelope values were withheld even for the Administrator. |
| FR-46 and FR-47 / AC-43 and AC-44 attribution and grants | Repayment history matched the business-event correlation and identified the Borrower and technical account. The automatic assessment recorded its worker account with no verified person. Signed-out and Borrower calls were denied. Revoking the Auditor's loan-read grant blocked the next page and cleared the previous grid. MySQL retained a separate denied read event and denied direct runtime access to the raw history. |

The borrower repayment, admin review, marketplace, and independent-service
regressions passed. The standalone temporal suite with repayment passed its
named-reader, rollback, clock tie, populated baseline and settlement checks.
