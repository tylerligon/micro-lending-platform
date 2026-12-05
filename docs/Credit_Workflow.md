# Review, funding and loan activation

An Administrator reviews a request after automatic assessment passes. Approval
rechecks current exposure and delinquency and opens funding for 14 days. Rejection
records the decision and its reason. A Lender can make multiple commitments using
distinct references. Exact replay returns the original receipt after a new permission
check, even if the loan has already activated. A conflicting reference returns 409.

The final contribution and the activation share one transaction. The exact principal
must be covered before the funding deadline. The transaction applies every pending
commitment, creates the loan and its installment schedule, advances the request to
Funded, and records all audit events. The final installment carries any cent remainder.
Every due date is computed from the original activation date to preserve month-end
anniversaries. The existing repayment command can immediately use the new loan.

## Setup and request contract

The canonical ODS build installs the credit routines and the signed
cancellation and expiry additions. For an existing signed ODS, stop Lending,
take a restorable backup, and run `bash build/upgrade_workflow_actions.sh` with
the installer login, active schema and MySQL socket. It updates the shared
cancellation/expiry routine, adds the signed lookup and scheduled expiry
routines, and installs their grants. Use the broader [candidate upgrade](Operational_Reports.md#upgrade)
for older checkouts that predate signed cancellation.

Enable review and contributions by setting these in the Lending service environment.

- `LENDING_CREDIT_KEYRING` points to a private JSON key ring with this structure:
  `{"current":"key-id","keys":{"key-id":"<base64-encoded 32-byte AES key>"}}`.
  Keep the keys used to encrypt existing submissions available for reads. The current
  key encrypts new eligibility burdens.
- `LENDING_CREDIT_MYSQL_USER` and `LENDING_CREDIT_MYSQL_PASSWORD` identify the private
  MySQL login for the credit procedures. `MYSQL_UNIX_SOCKET` and `ENTITLEMENTS_DATABASE`
  select the same ODS as the main Lending service. The corresponding
  `LENDING_CREDIT_DELEGATION_KEY_HEX` signs the current actor and command.
- Install `tests/assessment/requirements.txt` in the Lending environment for PyMySQL
  and AES-GCM support. Follow the [service deployment guide](Service_Deployment.md)
  for the existing session and service setup.

Use the existing signed-in session and `X-CSRF-Token` header for each POST. The
actor and role come from the authenticated session and current SQL entitlements.

| Lending endpoint | Input | Success |
| --- | --- | --- |
| POST `/requests/{id}/review` | `decision` as `Approve` or `Reject`, `reason`, and integer `expectedVersion` | 200 with request, evaluation, new state and version, plus deadline if approved |
| POST `/requests/{id}/contributions` | `amount` as decimal text and `Idempotency-Key` header | 201 with the stored receipt, remaining capacity, and loan ID upon activation |
| POST `/requests/{id}/cancel` | `reason` and `expectedVersion` as integer or decimal string | 200 with Cancelled state and released commitment count |

Only the owning Borrower or an Administrator can cancel. OpenFunding cancellation
must occur before the deadline. The [review queue](Review_Queue.md#cancel-a-request)
offers a signed Administrator lookup for requests with pending commitments.

## Recurring funding expiry

Configure `LENDING_EXPIRY_MYSQL_USER` and `LENDING_EXPIRY_MYSQL_PASSWORD` on the
Lending process using the evaluator's `funding_expiry_worker` login. The
[worker grants](../database/funding_expiry_grants.sql) permit only its expiry
procedures. On startup, Lending starts a background sweep immediately and
repeats every 60 seconds by default. Use `--funding-expiry-poll-seconds` to
change the interval for a deployment or rehearsal.

The sweep reads due request IDs in batches and rechecks each deadline and the
enabled `ExpireFunding` transition under the same locks as funding. It marks
the request Expired and releases Pending commitments in one transaction.
Repeated sweeps or concurrent worker attempts skip requests already closed.
Stopping Lending pauses the sweep. On restart it catches up on requests still
open past their deadline. New funding is rejected at the exact database deadline
even when the worker is paused or the expiry transition is disabled.

## Lender marketplace

Use the [lender marketplace](Lender_Marketplace.md) to find fundable requests,
submit commitments through the same endpoint, and inspect your own history.

## Transactions and audit

For review and new funding, Lending reserves one socket connection for prepare,
calculate, and finish. Preparation checks permission, request state, version or
receipt, and funding capacity. It locks the policy and relevant rows, then reads
the frozen submission envelopes and current exposure for the target. Lending
authenticates the frozen envelopes and passes their amounts as bound parameters.
SQL calculates eligibility and Lending encrypts the current burden in a new
Review or Funding envelope. The procedures require their active transaction
savepoints. Only the private service can supply this context and its authenticated
decryption. The policy lock serializes loan and account changes, including the
final contribution racing a cancellation.

A failed eligibility check retains its protected evaluation and denial together
before any business write. The lender receives a generic ineligibility response.
A failed write rolls back the financial, state, history and success-audit changes.
The failure path records a separate correlated attempt. History mirrors preserve
the signed-in actor and technical account. Activation events carry the closing
Lender as the initiator. Expiry records the worker account and has no human actor.

## Run the live test

```sh
MYSQLD_BIN=/path/to/mysqld MYSQL_CLIENT_BIN=/path/to/mysql python tests/credit/live.py
```

Use the same test environment as the service suite, with the reporting and
assessment requirements installed. The harness creates a temporary ODS and
Lending process. It submits actual requests with authenticated envelopes and
uses signed-in HTTP calls for review, funding, cancellation and repayment.
See [the executed evidence](evidence/credit-workflow.md).

Run `python tests/workflow_actions/live.py` with the browser dependencies to
exercise the review-queue cancellation form and recurring expiry. See the
[AC-09 execution record](evidence/workflow-actions.md).
