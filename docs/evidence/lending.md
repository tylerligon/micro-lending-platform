# Review, funding and activation

On December 2, 2026, the feature suite ran against MySQL 8.0.46 on a fresh, socket-only instance. The starting checkout was `f2b85ac`. Each test borrower and request was fictional. Review started with a seeded completed Submission evaluation and a request in PendingReview. The fixture encrypts the frozen amounts with a fresh test key and the same field bindings the application authenticates. Tyler owns automatic assessment under AC-04. [Live suite](../../tests/lending/live.py) · [Fixture](../../tests/lending/fixtures.py) · [Run output](lending-output.txt)

## Observed results

| Acceptance cases | Database and caller observations |
| --- | --- |
| AC-05 | An Administrator's approval set the deadline exactly 1,209,600,000,000 microseconds after the decision. Manual rejection retained the reviewer and reason. Ordinary-user approval, stale version, Submitted and automatically rejected targets were denied. |
| AC-06 | In a mixed population, only requests 211 and 212 were listed, in deadline order. The inclusive $300 and six-installment filters returned 212, which already had a pledge from the querying Lender. Draft, PendingReview, expired, restricted, delinquent and Funded requests were excluded. The response allowlist contains ten public fields. Another Borrower could not read the owner's evaluation detail. |
| AC-07 and AC-08 | On $600, $350 and $100 from one Lender left $150 open. A second Lender's $150 created one Loan and three $200 installments. All three commitments became Applied. The first Lender saw two individual receipts, a $450 total and one $600 loan summary. Excess capacity by one cent, self-funding, invalid amounts, invalid states and new contributions after activation were rejected. |
| Live eligibility | SQL recomputed burden and delinquency using all other live obligations and the target's frozen inputs. $33.33 available failed a $100/3 check whose largest installment was $33.34. A failed approval retained the reviewer, flags and encrypted burden without a final decision. A tentative test marker rolled back while the new failed-evaluation transaction committed. An unpaid overdue loan with a stale Current observation blocked review, funding and listing. Clearing another live request restored eligibility. Failed funding preserved prior commitments. Lenders received a generic public eligibility denial. |
| AC-09 | Restricted-owner cancellation released two Pending commitments together. Worker expiry released a partially funded request without a loan. A contribution passed one microsecond before expiry. A separate funding connection waited behind a verified InnoDB lock until the exact deadline and then failed. Cancellation also failed at equality. The original receipt replayed after expiry. |
| AC-07 calendar and cents | The $100/3 schedule was $33.33, $33.33, $33.34. January 31, 2028 led to February 29, March 31 and April 30. A six-month schedule starting January 31, 2029 led to February 28 and March 31, summed to $100 and ended with $16.70. Direct attempts to update or delete an installment failed. |
| AC-10 | A disposable trigger raised an error on schedule row two. A second injection fired at receipt finalization after Applied transitions and the activation audit. Both runs restored the prior financial rows, success audit, temporal rows and quarterly journal. The $350 remained Pending. Retrying the same $250 reference activated the loan once. |
| AC-15 and AC-16, funding side | Exact replays returned the stored receipt bytes, including an earlier Pending receipt after full funding. Changed target, amount and financial action conflicted. Equal amounts under two new references created distinct commitments. Two Lenders racing for the last $250, two new references from the same Lender, and concurrent identical references each produced one activation. The suite also forced both possible winners of cancellation against final funding by holding the first writer at commit and observing the second writer waiting. |
| Database access | The gateway could execute its named procedures. Direct reads of requests and receipts, direct installment updates, internal evaluation calls and worker expiry calls were denied. A prepare followed by rollback could not be finished on the same connection. |

The deadline and anniversary checks replace the clock function **only inside the disposable test database**. The installed function reads MySQL wall time in a UTC session. The failure-injection triggers likewise exist only in the test instance. The repayment-side evidence for AC-15/16 is in the repayment suite. [Posting results](repayment-posting.md)

## Installation and registration

Install `database/02_programmability/036_lending.sql` once after the role, permission and request-workflow seeds and `035_repayments.sql`. The fragment adds 13 procedures, two functions, four triggers, four permissions, five workflow actions and seven transitions. It uses the existing financial tables, temporal capture and quarterly journal. On a populated installation, load historical data before installing the immutable-history guards. The integration manifest and upgrade runner own the global build order. [Lending SQL](../../database/02_programmability/036_lending.sql) · [Grants](../../database/lending_grants.sql)

For the application, install the pinned PyMySQL and cryptography packages. Create two private local MySQL logins, `lending_gateway@localhost` and `lending_expirer@localhost`, and apply the lending grants with the build administrator. The grant fragment names `micro_lending_dev`. Substitute the actual ODS schema when installing elsewhere. Keep the worker and gateway credentials separate. [Application dependencies](../../app/requirements.txt)

Set `LENDING_MYSQL_CNF` to a private INI file with a `[client]` section containing `user`, `password`, `socket` and `database`. For the gateway, inject `LENDING_KEY_ID` and `LENDING_KEY_HEX` for the original frozen inputs. The key is 32 bytes encoded as 64 hex digits. Key IDs use 1–32 ASCII letters, digits, hyphens or underscores. One configured key ID is supported per service instance. Placeholder sample ciphertext fails authentication.

Use `LENDING_WORKER_MYSQL_CNF` for the expiry worker. Run the following command from the checkout to process up to 100 due requests. Each request commits separately in deadline and request-ID order. Running it again drains the next batch. The worker needs only its socket credential.

```sh
python app/lending.py expire-due --limit 100
```

The browser page is `GET /lending`. The router uses `lending.matches(method, path)`, `lending.page()` and `dispatch_lending(Lending.from_env(), method, path, actor, role, data, headers, context=...)`. Supply the authenticated session user, the selected `X-Acting-Role`, the request's 32-hex correlation ID and parsed input. The shared router checks the session and CSRF, and login checks Origin. Each service call uses a new database connection. `LendingError` exposes `code`, `status` and `number`. For contributions the second return value is already serialized JSON text and must be sent verbatim. [Gateway and route hooks](../../app/lending.py) · [Browser page](../../app/lending.html)

| API | Input |
| --- | --- |
| POST /requests/{id}/review | decision (Approve or Reject), reason and expectedVersion |
| POST /requests/{id}/contributions | Decimal string amount and caller-supplied Idempotency-Key header |
| POST /requests/{id}/cancel | reason and expectedVersion |
| GET /fundable-requests | Optional minPrincipal, maxPrincipal and installmentCount |
| GET /me/contributions | Own commitments, per-request totals and one summary per participating loan |
| GET /me/requests/{id} | Owned request, evaluation decisions and reasons, funding totals and schedule |

## Rerun the feature suite

From the checkout, with Python 3.12 and the approved MySQL 8 binaries available, run the commands below. The test bootstraps the database itself, provisions execute-only logins, runs with the actual procedures and removes its temporary datadir. Python 3.12.11, PyMySQL 1.1.2, cryptography 50.0.2 and DuckDB 1.4.3 were used for this run. DuckDB is imported by the existing disposable-server harness.

```sh
python -m pip install -r app/requirements.txt -r reporting/requirements.txt
export MYSQLD_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysqld
export MYSQL_CLIENT_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysql
python -u tests/lending/live.py
```

## Verify Tyler's actual output when AC-04 lands

1. On a new disposable instance, use the real submission coordinator to submit $600 over three installments for an Active Borrower with $200.00 available after external obligations and no other exposure. Use the submission coordinator's actual key ID and key in the lending gateway. Submit a second comparable request for a different Borrower with $199.99 available.
2. Run Tyler's assessment worker for both IDs. Read the actual RequestID and RowVersion for each. Verify one completed Submission evaluation per request, a Pass with PendingReview and a Fail with Rejected. Keep their EvaluationIDs, condition flags and ContextIDs. The seeded suite uses version 2. The live walkthrough must use the version returned by the actual assessment.
3. In an authenticated Administrator session, post the passing request's ID, current version, Approve decision and reason to the review route. Check the new Review evaluation, its deadline and the unchanged Submission evaluation. Attempt the same action on the failing ID and verify it remains Rejected. An authentication failure on its frozen envelopes requires aligning the coordinator key and record bindings before proceeding.
4. In two Lender sessions, post $350.00 and $100.00 under separate keys from the first Lender, then $150.00 from the second. Verify three Applied commitments, one new LoanID and three $200.00 installments. Replay the first key and compare the response bytes. Feed that actual LoanID into the integration session's borrower repayment, dashboard, Audit Trail and quarterly checks. Remove the `seed_pending` call from that particular walkthrough.

## Implementation boundaries

The gateway authenticates AES-256-GCM envelopes bound to the request ID and input field. MySQL recomputes exposure and both conditions while holding the existing policy and borrower locks. One connection carries prepare, decryption and finish. A transaction savepoint invalidates a prepared calculation on commit or rollback. On a failed eligibility check, the routine retains the original time, actor, condition flags and encrypted burden across rollback. It reacquires the parent locks and allocates the next attempt number in a new transaction. The gateway commits that evaluation and its denial together. Technical errors roll back and use the existing failure recorder.

The existing policy mutex serializes marketplace reads and lending writes. The larger marketplace contention benchmark, full RQ-02/RQ-03 reporting filters and cursor paging remain separate work. These routes trust the gateway's authenticated human actor. The database-bound delegation pilot covers repayment and role assets. SQL permits restricted-owner cancellation, while reaching it over HTTP also depends on the common session policy. The gateway surfaces transient database errors to its caller. A funding retry must reuse the original operation reference. Automatic deadlock backoff and the larger report workload remain unverified. Actual assessment inputs, deployed worker scheduling and the final tagged run require integration verification.
