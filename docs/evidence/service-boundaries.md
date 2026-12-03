# Service lifecycle and audit verification

December 3, 2026. This run used the working changes over `e7c56a7` in disposable
instances. The service test ran on Oracle MySQL 8.4.9 and 26.7.0 with
DuckDB 1.4.3 and PyMySQL 1.1.2. Its setup used the canonical ODS manifest, the
quarterly fixtures and least-privilege test accounts.

| Check | Observed result |
| --- | --- |
| Start, stop and restart | Lending, Dashboard and Reporting answered on distinct ports. Lending posted and Reporting read while Dashboard was stopped. Dashboard queried Lending while Reporting was stopped. With Lending stopped, Reporting kept serving the last published data and rejected a new extract. |
| API boundaries | Dashboard signed in through Lending, loaded its daily summary and showed repayment 2 in a page of size one. The dashboard process could not forward repayment commands. Reporting used HTTP with an intentionally unusable ODS database login in its own environment. Unauthenticated load and extract calls returned 401. |
| Authorization and denial | The runtime account could execute posting but was denied a direct Loan update and a raw history read. An Auditor could not post to the loan. The API rejected a payload actor and an overpayment. SQL rejected disagreement between signed-in actor and procedure actor, retained the denial under the signed-in actor, and left repayment history unchanged. |
| Attribution and replay | A restricted borrower settled fictional loan 401 with `$102.04`. One `RepaymentPosted` event and five versions (one payment, three allocations and one settled loan) carried user 1, the private runtime account, database time and one correlation. Exact replay returned the same receipt. A different amount under that reference returned 409. The historical fixture payment retained its null verified actor. |
| Reporting publication | A load before and after settlement raised published repayments from `$23.45` to `$125.49` across the selected quarters. Replay and service restart preserved the batch and totals. |
| Populated upgrade | After replacing the existing routine bodies and restoring runtime grants, the test compared the saved and current payment history rows and found them identical. New writes captured the actor. |

Reproduce the test using the [service runbook](../Service_Deployment.md). The
repayment suite also passed its connection interruption and required-audit
rollback cases. The temporal suite passed protected SQL reads, time boundaries
and restart-persistent rejection capture. The quarterly recovery suite passed
out-of-order journal commits, corrections, publication failure, recovery and
replay. The expanded entitlement suite passed session isolation, revocation,
late-commit refresh, concurrency and telemetry fallback. The assessment and
console unit suites passed, and the generated SQL and ERD validators passed.

The scratch release suite passed on MySQL 8.4.9, exercising tagged source
verification, the evaluator’s offline loader, failure paths and its historical
migration fixture. The final submission tag and partner rehearsal remain
release work. The new service test does not exercise the separate Audit Trail
web screen or the unfinished approval/funding/activation workflows.
