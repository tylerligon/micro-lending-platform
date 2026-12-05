# Automatic assessment (FR-08 / AC-04)

Implemented on `main` over `f2b85ac`, adapting the earlier local assessment
commit `89b8e52`. The December 1 handoff downloaded as `2.md` is older than the
December 2 handoff; their assessment rules agree. The newer shared checkout now
contains the referenced dashboard, quarterly reporting, repayment and history work.
See [audit and test evidence](evidence/automatic-assessment.md).

## Run the checks

From the repository root, with a local MySQL server and the saved `cs437` login:

```sh
python3 -m venv /tmp/cs437-assessment-venv
/tmp/cs437-assessment-venv/bin/pip install -r tests/assessment/requirements.txt
PYTHON_BIN=/tmp/cs437-assessment-venv/bin/python bash build/test_assessment.sh
```

The runner creates `micro_lending_assessment_test` from the complete canonical
manifest, including dashboard/reporting/history triggers and census validation.
It refuses to reuse an existing database, retains failures for inspection, and
drops the database after success. It tests SQL boundaries and actual submitted
requests through the Python worker with authenticated financial envelopes.
The live test creates a random temporary SQL account and removes it afterward.
`MYSQL_BIN`, `MYSQL_LOGIN_PATH`, `MYSQL_SOCKET` and `PYTHON_BIN` support local
configuration (default socket `/tmp/mysql.sock`; login and socket must target the
same server). Runtime credentials and AES keys never enter test output.

Additional commands:

```sh
bash build/test_early_workflows.sh
bash tests/assessment/upgrade.sh
```

The upgrade test builds a separate populated `f2b85ac` database, adds assessment,
checks preservation of requests/evaluations/audit/history counts, and verifies
that a repeated upgrade is refused. It requires that base commit locally.

## Worker contract

Call `app.assessment.assess_request(connection, request_id, decrypt_snapshot)`
after submission commits. This is an internal job entry point; there is no
browser assessment endpoint. Use a dedicated autocommit PyMySQL connection with
SQL parameter tracing disabled. For remote connections require verified TLS.
The caller must not already have a business transaction open.

Construct `decrypt_snapshot` with
`app.financial_envelopes.snapshot_decryptor({key_id: key_bytes})`, using the
service's externally provisioned AES-256 keys. The reader implements the TDD
ML1 envelope and authenticated table/record/field binding. RequestEvaluation
burden binds to `RequestID/Submission/ContextIDhex`, with lowercase hexadecimal,
not the auto-generated EvaluationID. Malformed, unauthenticated, wrong-field,
wrong-request or unknown-key inputs fail closed, leaving Submitted unchanged.

`sp_prepare_assessment` locks the policy, request and original Submission/0
evaluation, then returns their frozen envelopes and context. The worker decrypts
on that same reserved connection. `sp_assess_request` requires that connection's
matching prepared request and live savepoint. It revalidates envelopes, performs
DECIMAL calculations, and commits the result, request transition and audit event
atomically. An intervening commit/rollback loses the savepoint and cannot finish.
The worker rolls back and clears preparation state on decryption/SQL failure.

Grant the assessment account EXECUTE on prepare, finish and
`sp_abort_assessment_cipher`. The account needs no generic SELECT or DML. The optional `database/assessment_grants.sql`
is for the database identity owner after provisioning `assessment_worker`.
The service actions `AssessPass`/`AssessFail` reuse workflow metadata and have no
human RolePermission assignments. The routine calculates the outcome under the fixed
D1 policy, then loads the enabled destination and audit event for that action and
the locked request state. It denies absent or disabled rules and rejects inconsistent
definitions, including any route from a failed assessment to review. The workflow
setter can disable and re-enable assessment without changing the worker or policy.

## Decisions and retry behavior

Assessment uses retained income, external obligations, platform burden and
NoDelinquencyPass. It never reads the current profile or recalculates current
obligations. The formula is largest proposed installment + other platform burden
+ external obligations <= income. The final installment carries rounding cents.
Both condition codes are retained in the existing Reason field; no new policy,
financial history component table or plaintext financial column is introduced.

The existing evaluation ID, snapshot time, context and encrypted burden survive.
CompletedAt records completion; generated Result is Pass only when both flags
pass. Pass moves Submitted to PendingReview; Fail moves it to Rejected and records
TerminalReason. RowVersion increments once. Administrator review remains a
separate Review evaluation and begins at PendingReview.

Success uses AssessmentCompleted with ServiceActor=Assessment and a
RequestEvaluation subject keyed by the original EvaluationID. AuditChange records
the request link, transition, condition flags, result and completion time.
Private amounts are omitted, and history rows share the retained correlation.

Prepare and finish roll back before recording an attempt in a separate
transaction. An envelope authentication failure calls the cipher abort procedure
on the prepared connection. It rolls back, then records CIPHER_INVALID. Attempts
use AssessRequest/<request ID>, a fresh context and the authenticated SQL account.
A business rejection such as insufficient income is a completed assessment.

These outcomes guide a direct worker caller. Lending also polls for pending
committed submissions in bounded batches, as described in the
[Borrower Workspace recovery setup](Borrower_Intake.md#http-and-recovery).

| Outcome or reason | Worker caller action |
| --- | --- |
| Completed Pass or Fail | Use the recorded decision. Fail is a normal business outcome. |
| UNKNOWN_TARGET, INVALID_STATE, INVALID_INPUT, CIPHER_INVALID | Stop retrying this input. Inspect the request state, envelope format or configured key as appropriate. |
| DB_DEADLOCK, DB_LOCK_TIMEOUT | Retry the whole prepare/decrypt/finish on a clean connection with bounded backoff per TDD §6.1. |
| INTEGRITY_FAILURE, DB_ERROR | Stop automatic retry and investigate. |
| Lost connection or commit response | Treat the outcome as unknown. Reconnect and resolve it by replaying the same request ID. |

Database handlers preserve the original SQL error, including native retryable
error numbers. If the database cannot write a failure event, SQL sets
`@ml_audit_failed` and the worker's cipher abort preserves the original decoder
error with the audit error attached. A connection loss can prevent recording the
attempt. A retry returns the original result without
changing completion, versions, history or success count, including concurrent
workers and replay after downstream review. Submission evidence is protected
against changes/deletion once retained; completed assessment facts are immutable.

## Installation and remaining integration

Clean builds use the updated manifest. For an integrated `f2b85ac` database,
stop callers and run `bash build/upgrade_assessment.sh` once. It preserves data,
checks prerequisites and refuses an already-installed assessment. DDL is not
atomic: inspect a partial failure before retrying. No development database was
upgraded automatically during this task.

The [borrower workspace](Borrower_Intake.md) creates authenticated envelopes,
calls assessment immediately after commit and polls for interrupted submissions
with the same worker. The deployment supplies keys and two dedicated SQL accounts.
Placeholder ciphertext is rejected.

The endpoint and crash/restart tests use disposable MySQL and Lending:

```sh
python tests/assessment/live_credit.py
python tests/assessment/live_recovery.py
```

The endpoint test exercises AC-29's concurrent exposure pairs and active-loan
repayment, plus AC-30's stale observations, live delinquency checks and explicit
reactivation. The recovery test kills the Lending process after the HTTP
submission commits. The restarted service recovers the original evaluation
without a borrower retry, after a simulated assessment fault clears.
