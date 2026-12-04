# Loan review queue

Open `/review-queue` on Lending or follow **Review queue** from the
administration console. Sign in as an Administrator to review a request after
automatic assessment has moved it to PendingReview. An Auditor with current
project-wide request access can read the same queue summary.

## Review a request

1. Filter by category or by the inclusive UTC submission dates. The first page
   starts with the oldest state entry. **Next page** uses the last row's state
   time and request ID to continue.
2. Select **Review** next to an awaiting request. The detail shows the loan
   terms, assessment outcome and checks, and the submitted income, external
   obligations and platform burden. These are the frozen submission inputs.
3. Enter a decision reason and select **Approve request** or **Reject request**.
   Approval rechecks current exposure and delinquency. A successful approval
   opens funding with a deadline exactly 14 days after the recorded decision.
   Rejection closes the request and records its reason. If the version has
   changed or the action is disabled, the screen asks you to reopen the request.

OpenFunding appears in the queue only before its deadline and while the request
has no Pending commitments. That category has no decision action. The queue
shows when the latest oversight note was added. It omits note text and private
financial values.

## Install and run

The [ODS manifest](../database/manifest.txt) installs the
[queue fragment](../database/02_programmability/038_review_queue.sql).
For a populated ODS with the borrower workspace installed, apply that fragment
once as the build administrator and run
[object validation](../database/05_validation/010_object_validation.sql).
The fragment adds three procedures and seeds two category labels. Apply the
[two reader grants](../database/review_queue_grants.sql) to the private
`LENDING_CREDIT_MYSQL_USER`. Use the actual database and login names.

Start Lending with the existing [credit settings](Credit_Workflow.md).
The key ring must include the keys used by borrower intake. Both read procedures
check the signed-in actor's current authorization in the same read snapshot as
the results. The credit login uses procedure grants for the reads. The queue
summary is built from an explicit allowlist, and only an Administrator who has
`request.review/ALL` can read the private detail of a passing PendingReview
request. Lending authenticates its envelopes before returning values. Legacy rows
with unreadable sample envelopes can show their assessment summary and cannot
be decided through this screen.

## HTTP contract

| Route | Behavior |
| --- | --- |
| GET `/admin/review/queue` | Optional `category`, `submittedFrom`, `submittedTo` and `after`. Returns up to 20 rows, filter categories, current access and the next cursor when available. |
| GET `/admin/review/requests/{id}` | Protected detail, frozen inputs and currently enabled decision transitions. IDs and row versions are decimal strings. |
| POST `/requests/{id}/review` | Existing review API. Sends `decision`, `reason` and `expectedVersion` with the session cookie and CSRF token. Decimal version strings and the existing integer form are accepted. |

PendingReview is ordered by assessment completion and OpenFunding by final
approval time. Request ID breaks ties. The server signs the cursor against the
active filters. A new page rechecks access and uses current data. Reopen the first
page to see requests that moved since the last load.

The decision controls come from the enabled request workflow transitions.
The existing review API and transaction procedures perform the final
authorization, state, version and eligibility checks. The database records the
reviewer, technical account, decision time and status change. A confirmed
eligibility failure leaves the request pending and shows the failed condition.
If the write outcome is uncertain, refresh the queue before submitting again.

## Test

Run with Node, Playwright, Chrome or Chromium, Python dependencies from
[assessment](../tests/assessment/requirements.txt) and
[reporting](../reporting/requirements.txt), and MySQL 8 server and client
binaries as used by [borrower intake](Borrower_Intake.md#browser-verification).

```sh
python tests/review/live.py
```

The harness starts disposable MySQL and Lending. It creates requests through the
borrower browser flow and verifies review, access, paging, and database audit.
See the [executed results](evidence/review-queue.md).
