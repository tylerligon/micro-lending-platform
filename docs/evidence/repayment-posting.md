# Repayment posting on seeded active loans

On December 1, 2026, the full borrower database command passed on MySQL Community Server 8.0.46. One $250 payment on a $600 loan produced allocations of $200 and $50. Two further payments of $150 and $200 settled it. The final allocation changed the loan and wrote one completion audit. Replaying either the first or last receipt after settlement preserved the original response bytes and all committed financial rows. [Executed output](repayment-posting-output.txt) · [SQL implementation](../../database/02_programmability/035_repayments.sql) · [Executable assertions](../../tests/repayments/live.py)

## Reproduce and install

Run from the repository root with Python 3.12 and the packages pinned in `reporting/requirements.txt`. The focused test reuses the quarterly harness’s private MySQL bootstrap. The run used the following binaries and environment. The harness creates a new data directory, a unique Unix socket, two disposable schemas and a local command account. TCP is disabled. All stores are removed when the test finishes.

```sh
export MYSQLD_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysqld
export MYSQL_CLIENT_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysql
/private/tmp/cs437-quarterly-env/bin/python -B -u tests/repayments/live.py
```

The run exited 0. It used the shared working tree based on `8fb8b54e7c7ae80ee922c5e77c63d0cc2a3b3f0b`. The tested fragment SHA-256 was `3b49514a21e38f6eb7b087dd3a7b5422b36cb6aad7a3662dbfc61b3f3aea2fb7`. The seed and harness are [seed.sql](../../tests/repayments/seed.sql) and [live.py](../../tests/repayments/live.py).

1. Build the ODS using the existing manifest through the reference, permission and request-workflow seeds. Install `database/02_programmability/035_repayments.sql` **once**, immediately after `database/04_seed/016_request_workflow.sql` and before the temporal capture, attribute and read fragments (050, 051, 052), temporal baseline and final validation. The suite passed first as a standalone addition and again in this integrated manifest order. For the populated-upgrade test, import the existing historical midterm fixture immediately before 035, then continue with temporal installation and baseline. This DDL adds one procedure and eleven triggers, plus one Permission and one RolePermission row. A deployment interrupted during DDL needs the integration release runner’s partial-install handling.
2. Provision the service account privately. Grant only the posting procedure to the borrower gateway. The harness used the equivalent grant with the local test username `repayment_runtime`. MySQL reported USAGE and this one EXECUTE grant. [Gateway grant](../../database/repayment_grants.sql)
3. For this acceptance run, load the focused seed on the disposable ODS. Loan 4101 and loan 4102 share borrower 71. Loan 4103 belongs to borrower 72. Loan 4104 has six installments with an uneven final cent distribution. Loan and request IDs deliberately differ.

```sql
GRANT EXECUTE ON PROCEDURE micro_lending_dev.sp_post_repayment TO 'repay_gateway'@'localhost';
```

## Borrower UI contract

Use a dedicated gateway connection in autocommit mode. Bind the actor and selected role from the authenticated session, the loan ID from the selected owned loan, the amount as a decimal string and the client-generated operation reference. For example, the harness’s first call is equivalent to the following SQL.

```sql
CALL sp_post_repayment(71, 'Borrower', 4101, '250.00', 'pay-1');
```

The single result row has one binary column named `ReceiptSnapshot`. Split once at LF. The first line is the original HTTP status, 201. The remaining UTF-8 JSON body contains string `operationID`, string `loanID`, integer `repaymentNumber`, two-place string `amount`, ordered `allocations` with integer `installmentNumber` and two-place string `amount`, two-place string `outstandingAfter`, and `loanState`. Return the saved bytes, drain the CALL result sets, then release the connection. The stored amount and loan ID identify the intent independently of the rendered body. On unknown commit delivery, retry the same actor, role, target, amount and reference on a new connection. An exact retry rechecks present authority and returns the stored status/body even after settlement.

Operation references are case-sensitive and contain 1–64 ASCII letters, digits, underscores or hyphens. The database assigns posting time after acquiring its business locks, using UTC and the MySQL wall clock. The run used the normal `SYSDATE()` behavior and verifies that changing the session’s timezone or `timestamp` cannot backdate a payment. Keep that behavior when configuring the server. An optional 16-byte `@ml_context` carries the request correlation ID. A call without it generates one. Child triggers using `fn_action_context()` share that ID. On the integrated schema, the final LoanHistory, RepaymentHistory and RepaymentAllocationHistory records and both business-success events all had the same context. The previous session context and time zone are restored. An enclosing database transaction is rejected before any implicit commit.

| Command outcome | Gateway handling |
| --- | --- |
| `Loan unavailable` | Return the same 404 for a missing loan and another borrower’s loan. |
| `Permission denied` | Return 403. A revoked permission or inactive account also loses replay access. |
| Malformed amount or reference | Return a validation error. Keep raw SQL and parameters out of the response. |
| `Payment exceeds outstanding principal`, `Loan already settled`, `Operation reference conflict` | Return a business conflict. The full attempted amount is rejected. |
| InnoDB 1205 or 1213 | Apply the bounded service retry policy with the same intent and reference. |
| Disconnect before receiving a receipt | Treat delivery as unknown. Reissue the same authorized call to resolve it. |

**Identity boundary.** MySQL verified the selected role’s current `repayment.post` permission, account status and ownership of the target at every call, including replay. An Active or Restricted Borrower can repay. The protected helper takes the origin RequestID for its OWN test. The public command always takes a LoanID. Audit events use the database session’s technical account. The service account supplies the human actor ID. The same test account posted for two different fictional borrowers when it supplied each borrower’s own ID. FR-47 database-verifiable human delegation, connection-bound proof and browser authentication remain separate acceptance work. The correlation ID serves tracing only.

## Transaction and acceptance results

The procedure starts a READ COMMITTED transaction and takes the existing policy mutex, then locks the caller, owned request, loan and schedule. The caller lock and the unique caller/reference key serialize replay across both action kinds. The policy mutex also serializes other policy-aware commands, so the overlap test establishes correctness under contention and makes no throughput claim.

Money is validated before casting and stays in exact two-place DECIMAL values. A cursor reads unpaid installments by due date and number and issues single-row allocation inserts. The trigger checks schedule count and total, per-installment limits, every payment's allocation sum and principal equality before its conditional Active-to-Repaid update. It takes the initiating borrower and posting time from persisted parent rows. The procedure independently rechecks the stored balances, payment allocation totals and oldest-first order before saving the receipt and committing. For a still-active loan it recomputes delinquency from unpaid installments due before the posting UTC date. The completion trigger records the final condition change in its completion event.

| Acceptance scope | Actual observation |
| --- | --- |
| AC-11 | One $250 repayment produced $200 and $50 allocations. Independent SQL read remainders of $0, $150 and $200 and $350 outstanding. The schedule matched its original rows at the end of the suite. |
| AC-12 | Zero, negative, fractional-cent, malformed and oversized payments were rejected. A $600.01 payment on $600 had zero effect. Wrong-owner and missing targets gave identical public errors. The command rejected a supplied posting time and a new payment on a settled loan. Separate raw integrity probes rejected a cross-loan FK, over-credit to one payment and over-credit to one installment. |
| AC-13 and AC-27 | $150 and then $200 yielded $600 paid and $0 outstanding. There were three RepaymentPosted events, one LoanCompleted and one earlier DelinquencyChanged. The completion used the final payment time, initiating borrower and operation context. Attempts by the privileged test coordinator to alter loan terms, completion time, schedule, posted payment, allocation and finalized receipt failed. A second loan belonging to the same borrower retained its $600 balance. |
| AC-14 | A test-only AFTER trigger signaled that the final allocation, Repaid state and LoanCompleted event already existed inside the posting transaction. A coordinator then killed connection 34 before commit. The caller received a lost-connection error. A fresh connection matched the entire committed before-state for loans, schedules, receipts, payments, allocations, the quarterly journal, success events and audit changes. The earlier $400 remained. A second test injected a RepaymentPosted audit failure after completion and verified rollback plus one separately committed TransactionFailed event. |
| AC-15, repayment | Exact retries returned byte-identical receipts. Changing amount, owned target or action under the same key produced a conflict. Revoking permission or deactivating the owner blocked replay. Separate callers could reuse a reference. The populated historical fixture replayed its original receipt and accepted a new one-cent payment. |
| AC-16, repayment | Both physical posting connections were observed waiting inside InnoDB. Identical requests produced one effect and one posting audit. Different amounts under one key produced one success and one conflict. Two $300 payments with separate keys against $350 produced one success, one overpayment denial and $50 outstanding. |
| Additional checks | A six-installment $100 loan settled to the cent. Paying the only overdue installment on a different loan cleared delinquency with $400 still outstanding. Raw private data, receipts and audit reads, direct mutations and helper execution were denied to the gateway account. |

## Integration decisions and remaining evidence

The posting guard rejects raw UPDATE and DELETE on repayment, including when the coordinator is privileged. The existing quarterly recovery harness deliberately updates, renumbers and deletes repayment rows and changes activation time to exercise the change journal. Preserve those correction tests on a disposable pre-guard fixture or another explicitly isolated journal test schema. Use the protected CALL on the fully integrated schema for the business acceptance run. [Quarterly correction checks](../../tests/reporting/live_quarterly.py)

This run starts at seeded activation. Funding-side AC-15/16 races, actual activation, the borrower browser flow, session delegation, scheduled and on-demand delinquency, full role-scoped FR-19 reports and release-tag reproduction require their respective integration runs. The kill test records the interruption in its observer output. A separately deployed recovery worker that writes an InterruptionObserved audit after checking the authoritative receipt is still open. The combined dashboard, temporal history and warehouse/BI walkthrough has its own integration evidence owner.
