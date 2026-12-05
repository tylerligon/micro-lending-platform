# Audit Trail

The console links to `/audit`. The page uses the existing console login and session. Its two protected reads are `POST /audit/changes` and `POST /audit/as-of`, with the session's CSRF header. The sign-in shell carries no history data.

Enter a request ID to include its related records, or choose a source table and enter a key. Use slash-separated keys for installment (`loan/number`), repayment (`loan/number`), and repayment allocation (`loan/repayment/installment`). Changes can be narrowed by inclusive From, exclusive Until, exact technical account, and verified user ID. Use UTC for all times. A change row links to that source record as of its exact version timestamp.

## Installation

1. Build the ODS with the current manifest. The current `database/02_programmability/052_temporal_reads.sql` defines the two reader routines, their internal scope gate, and their internal view. On an already migrated ODS, install these updated definitions through the shared upgrade and verify the two reader `EXECUTE` grants afterward. Retain existing `TemporalCoverage`, history, and reader bindings.
2. Create a separate MySQL account for each intended reader. As the installer, bind the account's exact `USER()` string to the applicable application user in `TemporalReaderBinding`. Grant `EXECUTE` only on `sp_temporal_changes` and `sp_temporal_as_of` as shown in `database/temporal_reader_grants.sql`. Its schema, names, and user IDs are fixture examples. The active Administrator or Auditor membership must already grant both `request.read/ALL` and `loan.read/ALL` on the same role.
3. Create distinct named MySQL login paths for those reader accounts using the private prompt in `mysql_config_editor`. Set `AUDIT_READER_LOGIN_PATHS='{"5":"audit-admin","6":"audit-auditor"}'` with the actual application user IDs and local login path names, and start the shared console normally. The console's ordinary MySQL login path handles authentication and session checks. The reader connection opens only for a configured signed-in user and MySQL checks its binding against that user again on each call.

MySQL applies the visibility rules before returning values. Protected assessment inputs and evaluation reason values remain withheld. Auditor terminal reasons return NULL. For a browser read, the procedure returns at most 201 sorted attribute rows. The page shows the first 200 and asks the reader to narrow the query when a 201st row exists. Existing direct procedure calls keep their signatures and result contract. The cap bounds transfer and rendering. AC-47 covers any separate scale benchmark.

## Reproduce

Run from the repository root with Python 3.12, MySQL 8, Node, and a resolvable Playwright package. Use the Playwright-installed Chromium or set `CHROMIUM_BIN` to a compatible executable. Set `AUDIT_SCREEN_DIR` to an existing directory to save browser screenshots.

```sh
python -B -u tests/audit/live.py --mysql-home /path/to/mysql --browser
```

The Audit Trail suite creates a socket-only MySQL server and a loopback console. It loads the fictional pre-cutover fixture, then runs the manifest's financial and temporal SQL. It posts a real $200 final repayment against loan 502, linked to request 102. The expected keys are `Loan 502`, `Repayment 502/3`, and `RepaymentAllocation 502/3/3`. They share a correlation with the loan completion and posting events. The suite reads those two success events independently in the test fixture. [Chromium repayment timeline](audit-trail-repayment.png) The page displays typed attribute history. The separate RQ-08 event report, failed-attempt search, and temporal verified-human attribution across all write paths remain outside this delivery.

## December 2 verification

The disposable run exited zero on MySQL 8.0.46 and real headless Chromium. Both readers were denied direct access to `LoanHistory`. HTTP denied anonymous sessions, invalid CSRF, a Borrower and an Auditor login bound to the wrong application user. Two identical broad queries returned the same first 200 rows, with one additional row fetched by MySQL to signal truncation. The Administrator saw `NULL → reason → NULL` in the exact UTC windows and at the as-of boundaries. The Auditor saw redacted values in both modes. An already signed-in Auditor received HTTP 403 from both routes after the live grant was revoked.
