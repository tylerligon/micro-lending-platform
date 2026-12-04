# Lender marketplace

Open `/marketplace` on Lending and sign in as an active Lender. Filter by
principal or installment count. Use **Fund** to choose a request, enter a
positive simulated contribution, and submit. The receipt confirms what
committed, the remaining capacity at submission, or the newly activated loan.
A Lender can contribute again while the request remains fundable.
**Your contributions** shows only the signed-in Lender's commitment rows
and their current Pending, Applied or Released state.

## Marketplace and funding rules

The list shows approved OpenFunding requests for other active borrowers. A
request must have an unexpired deadline, available capacity and current
affordability and delinquency eligibility. Requests with existing contributions,
including the viewer's own, remain listed when eligible. Results are ordered by
deadline and RequestID and returned in pages of up to 20. A signed cursor is
bound to the active filters. Each page uses a fresh database read snapshot.

Lending scans ordered candidate batches within one read-only MySQL snapshot.
It authenticates the frozen financial envelopes internally and asks SQL to
calculate eligibility using the existing current-exposure procedure. It adds
only eligible, publicly projected rows to the browser page. The list excludes
borrower IDs, private financial fields, evaluation reasons, and other lenders'
individual contributions. Unreadable envelopes cause that listing request to
fail closed. For the demo use submissions created with the configured key ring.

The term choices come from the indicator catalogue. The CommitFunding
transition controls listing availability. When activation is disabled, a
contribution must leave at least one cent available. The existing funding API
rechecks workflow, current entitlements, deadline, capacity, and eligibility
under the write transaction. Browsing does not reserve capacity.

## Receipts and retries

The browser creates an idempotency reference when a Lender submits a new
contribution. If it cannot confirm the outcome, it keeps the amount and
reference in that tab's session storage and offers **Retry same contribution**.
Reloading the tab restores the pending intent for that Lender. The retry uses
the identical amount and reference. An exact retry returns the original
receipt even if the request later activates. A subsequent contribution is a
new intent with a new reference. The commitment history shows current state,
so a historical Pending receipt can correspond to a commitment now Applied.

| Route | Behavior |
| --- | --- |
| GET `/fundable-requests` | Optional `minPrincipal`, `maxPrincipal`, `installmentCount`, and `after`. Returns the RQ-01 projection, term choices, current activation availability, cutoff and cursor. |
| GET `/lender/contributions` | Optional `before` CommitmentID. Returns up to 20 of the caller's own commitment rows, newest ID first, with dates and the linked loan ID when applied. |
| POST `/requests/{id}/contributions` | Existing funding API accepts decimal `amount` with the authenticated session, CSRF token, and `Idempotency-Key`. |

The contribution history covers the commitment portion of RQ-03. Its
loan-level balances, schedule drill-down and filtered totals remain separate
reporting work.

## Install and test

The [ODS manifest](../database/manifest.txt) installs the
[marketplace SQL fragment](../database/02_programmability/039_lender_marketplace.sql).
For an ODS at the review-queue revision, apply the fragment once with the build
administrator, then run [object validation](../database/05_validation/010_object_validation.sql).
Apply the [marketplace grants](../database/lender_marketplace_grants.sql) to the
existing private `LENDING_CREDIT_MYSQL_USER`. Use the actual schema and account
names. Lending uses the same [credit configuration](Credit_Workflow.md) and
requires keys that can read submissions created by borrower intake.

With the MySQL 8 binaries and browser environment from the
[borrower test setup](Borrower_Intake.md#browser-verification), run:

```sh
python tests/marketplace/live.py
```

The harness creates a disposable ODS and starts Lending. It checks the browser
flow, server eligibility, receipt ownership, activation and database audit.
See the [executed results](evidence/lender-marketplace.md).
