# Financial dashboard drill-down verification

On December 1, 2026, the integrated working tree based on `8fb8b54e7c7ae80ee922c5e77c63d0cc2a3b3f0b` passed the dashboard suites with MySQL Community Server 8.0.46, Chromium 149.0.7827.55 and Python 3.12.11. The financial suite created disposable MySQL schemas on a private Unix socket and separate ephemeral loopback HTTP ports. All facts and accounts were fictional. The browser and HTTP cutoff was fixed in MySQL at 2026-09-12 12:00:00.000000 UTC. [Financial harness](../../tests/dashboard/live_financial.py) · [Browser assertions](../../tests/dashboard/financial_browser.cjs) · [Shared boundary fixture](../../tests/sql/daily_ods_metrics.sql)

## AC-31 and AC-32 results

| Scenario | Observed |
| --- | --- |
| September 12 at noon UTC | Administrator and Auditor each saw 3 submitted requests, 2 activations, $1,200.02 funded and $420.03 repaid. The transitioned request 103 still counted. The funded grid showed loans 502 and 504 at $600.01 each, including the loan with repeat contributions. The repayment grid showed (502,1), (502,2), (501,2) and (504,1). The counted set included exact midnight and the exact cutoff. |
| Adjacent days, cutoff and empty day | SQL checked the previous and following day, next-day midnight and its next microsecond, and the microsecond on each side of noon. SQL results were identical to source rows while the client session used UTC−07:00. September 10 returned zero-valued tiles and empty pages in HTTP and Chromium. |
| Tied activations and funding | Two separate HTTP requests returned 20 and 5 rows per tile. Loan IDs 701–725 were inserted in reverse order at one timestamp. The activation count was 25 and all 25 rows of $600.01 reconciled to $15,000.25. Chromium checked headers, keys, Next and Previous. |
| Tied repayments | Separate HTTP pages returned 20 and 5 rows. The common timestamp and repeated $9.13 amount left both key columns necessary to order the page boundary. Page 1 ended at (723,6) and page 2 began at (723,7). All 25 payments totaled $228.25. Chromium reconciled the displayed cents and ordered keys across both pages. |
| Invalid and mismatched input | SQL rejected oversized or unknown metric selections. HTTP returned 400 for out-of-bounds pages and unexpected filter, operator, sort, actor, cutoff or query-string parameters. Wrong day, unknown handle and a handle from another session returned 409. Failure responses contained only the error envelope. |
| Authorization and revocation | Anonymous HTTP returned 401 and a signed-in Borrower received 403 for a summary. A direct SQL page as the Borrower was denied before it could report an invalid revision. Revoking the Auditor's `loan.read` grant denied the held comparison on page 2 for all three metrics. Chromium received 403 and cleared the summary and grid. Restoration re-enabled the same comparison. Runtime raw reads and execution of the private revision helper failed. |
| Rollback and late commit | A writer staged loan 700 and repayment (723,8) below the same displayed cutoff. A rollback and the held transaction each preserved the original comparison and pages. After commit, all three old financial page requests returned 409. Chromium observed funded page 2 return 409, summary return 200, then funded page 1 return 200. At the same cutoff the figures became 26 loans, $15,600.26 funded and $238.26 repaid. The submitted-request page remained valid for that comparison. |
| Corrections | The canonical run kept the immutable repayment and loan-time guards enabled and verified that both rejected updates. A separate pre-guard schema exercised the dashboard's defensive capture for an amount-only correction, movement between UTC days, a corrected repayment number, deletion and a joined principal change. A change limited to loan monitoring did not invalidate paging. |
| Submitted-request regression | The existing SQL, HTTP and Chromium tests passed, including 20/5 pages and the fixed-cutoff late commit changing request count from 3 to 4. The expanded integration run also passed 45 midterm and 87 early-workflow assertions and its entitlement, migration and console checks. |
| Posted settlement and replay | The integrated procedure run returned a $102.04 settlement on loan 401. The Auditor's daily summary rose from $0.00 to $102.04, detail showed (401,2), and the quarterly reader added exactly 10,204 cents. Replaying the operation preserved the receipt, publication batch and totals. [Integration harness](../../tests/reporting/repayment_flow.py) |

The enumerated AC-31 and AC-32 dashboard fixture cases passed. The release walkthrough still needs the ordinary browser lending steps to originate the loan and post its repayment. AC-44 database-verifiable human delegation and AC-47 scale evidence remain separate.

## Implementation and installation

For a clean build, install [request revision storage](../../database/02_programmability/012_dashboard_submission_storage.sql) immediately before the daily routines. Keep [012_daily_ods_metrics.sql](../../database/02_programmability/012_daily_ods_metrics.sql) in its existing manifest slot after `041_request_delete_guard.sql` and before `013_quarterly_source.sql`. Base tables and the policy-lock routine must already exist. Run the normal empty-store setup and manifest build, then apply [entitlements_console_grants.sql](../../database/entitlements_console_grants.sql) with the runtime account and schema selected for the environment. The incremental privilege is `EXECUTE` on `sp_dashboard_financial_page` for the console gateway. The existing summary and submitted-request routine grants are still required. The dashboard changes add one table with three columns, two indexes, two procedures and seven triggers to the requests-only implementation. Integration owns the incremental upgrade for an existing requests-only schema.

The three new routes are `/dashboard/loans`, `/dashboard/funded-principal` and `/dashboard/repayments`. Each accepts the existing session-bound comparison handle, matching UTC day, zero-based offset and size 1–20. Both activation pages order by `ActivatedAt, LoanID`. Only the funded page returns request principal. Repayments order by `PostedAt, LoanID, RepaymentNumber` and return those fields with the posted amount. Funding commitments and repayment allocations are outside the page queries. Monetary values remain decimal strings in transit. [Service](../../app/admin_console.py) · [Dashboard screen](../../app/dashboard.html)

The summary reads its counts, sums and revisions in one committed InnoDB view. A page reauthorizes against current policy before comparing its grain's revision and reading its rows in one repeatable-read view. Counter updates and source writes commit together, including writes with older event timestamps. The UTC day counter can conservatively require refresh after a change outside the displayed cutoff. After 409 the browser requests a new summary and reopens page one of the same metric. The Administrator/Auditor role class, active account and membership, and both `request.read/ALL` and `loan.read/ALL` on that role are required.

## Reproduce

Run from the repository root. Set `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` to MySQL 8 binaries and resolve the Node `playwright` package through the local module path or `NODE_PATH`. Set `CHROMIUM_BIN` to the Chromium executable if it is outside Playwright's configured installation. Use a Python build with `hashlib.scrypt` support.

```sh
python3 tests/dashboard/live_financial.py
DASHBOARD_BROWSER=1 python3 tests/entitlements/integration.py
python3 -m unittest discover -s tests/entitlements -v
python3 tests/reporting/check_quarterly.py
```

The integrated settlement run used DuckDB and PyMySQL from [the reporting requirements](../../reporting/requirements.txt) in its Python environment.

```sh
python3 -u tests/reporting/repayment_flow.py
```
