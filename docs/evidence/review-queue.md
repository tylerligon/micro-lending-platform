# Review queue browser verification

December 3, 2026. The working changes over `cc88c09` ran against disposable
MySQL 8.4.9, Lending, Chrome 158 and Playwright 1.65.2.
[Runbook](../Review_Queue.md#test) · [Browser checks](../../tests/review/browser.cjs) ·
[Database and audit checks](../../tests/review/live.py)

| Acceptance coverage | Observed result |
| --- | --- |
| FR-09 / AC-05 and FR-33 / AC-25 slice | A Borrower created and submitted the requests in the application. An Administrator opened one request, saw the frozen inputs after the current profile had changed, approved it, and saw a funding deadline exactly 14 days after the decision. The Administrator rejected another, and MySQL retained the reason. The review API rejected an attempt to approve the automatically failed request. |
| RQ-07 / AC-22 slice | Twenty-one PendingReview requests produced pages of 20 and one with no duplicate IDs. The browser verified category, same-day UTC filtering, an empty date range, and rejection of a cursor reused with other filters. The approved request appeared under OpenFunding and left that category after a Lender made a partial commitment. A database check verified the latest oversight-note timestamp. |
| SEC-01, SEC-07, SEC-09 and SEC-14 | Signed-out and Borrower callers were denied queue access. The Auditor received a summary and had neither review controls nor API access to the private detail or decision. An Administrator with a revoked review grant could still read permitted summaries. The next detail request was denied. Missing CSRF was rejected, and the private credit account had no direct read access to the submission ciphertext column. |
| FR-38 / AC-35 slice | Disabling Approve in workflow metadata rejected the stale browser action. Reopening the detail removed Approve and retained Reject. Re-enabling Approve restored the control. Replaying the committed approval through the API conflicted. |
| FR-43 and FR-47 / AC-40 and AC-44 slices | Approval and rejection each produced one final review evaluation. Audit events and temporal history identified the Administrator and the private credit login. The event timestamp matched the recorded decision time. |

The existing borrower browser, credit workflow, and independent-service suites
passed against disposable MySQL 8.4.9. All 13 console and assessment unit tests
passed. The generated temporal SQL and design checks passed.
