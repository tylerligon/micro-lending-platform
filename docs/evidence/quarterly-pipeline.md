# Quarterly pipeline verification

On December 1, 2026, the local working tree based on `8fb8b54e7c7ae80ee922c5e77c63d0cc2a3b3f0b` passed the three-store test on macOS arm64 with Python 3.12.11, MySQL Community Server 8.0.46, DuckDB 1.4.3 and PyMySQL 1.1.2. The Auditor and Administrator reporting accounts queried the separate MySQL database directly. Both saw the following simulated principal amounts. [Full command output, rows, IDs and grants](quarterly-pipeline-output.txt)

| Selected UTC quarter | Activated loans | Funded principal | Repaid initially | Repaid after commit | Repaid on replay |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2026-Q1 | 1 | $125.49 | $0.00 | $0.00 | $0.00 |
| 2026-Q2 | 0 | $0.00 | $23.45 | $41.13 | $41.13 |
| 2026-Q3 | 0 | $0.00 | $0.00 | $0.00 | $0.00 |

## Reproduce

These commands ran from the repository root. The MySQL binaries came from the [previously verified MySQL installation](final-review-verification.md#live-mysql). The acceptance program creates its own temporary data directory, socket, schemas, service accounts and warehouse. The host sandbox required approval to initialize MySQL. The normal loader requires only extractor and publisher credentials. [Manual setup and load](../../README.md#quarterly-reporting)

```sh
export MYSQLD_BIN=/tmp/mysql-8.0.46-macos15-arm64/bin/mysqld
export MYSQL_CLIENT_BIN=/tmp/mysql-8.0.46-macos15-arm64/bin/mysql
/opt/homebrew/bin/python3.12 -m venv /private/tmp/cs437-quarterly-env
/private/tmp/cs437-quarterly-env/bin/python -m pip install duckdb==1.4.3 PyMySQL==1.1.2
/private/tmp/cs437-quarterly-env/bin/python -u tests/reporting/live_quarterly.py
```

The ODS was `micro_lending_dev`. The report was `micro_lending_reporting` on the same MySQL server. Each load opened a new process and reopened the same `warehouse.duckdb` file. DuckDB's storage catalog reported persistent column segments for `loan_id`, `event_at` and `principal_cents`. The harness removed the disposable stores on exit. [Test harness](../../tests/reporting/live_quarterly.py) · [Source-to-target mapping and recovery protocol](../Technical_Design_Document.md#83-quarterly-extraction-and-publication)

## AC-36 and AC-38

Two lenders contributed $50.01 and $75.48 to request 201. Loan 401 activated at 23:59:59.999999 UTC on March 31. The first payment posted at midnight on April 1. Both facts predated the journal installation. The first load read them with an empty journal, and counted the loan once. A second ODS transaction committed a receipt, repayment `(401, 2)` for $17.68 and its allocation together. The daily dashboard SQL for Auditor 5 on the same ODS returned April 1 repayments of $23.45 before that transaction and $41.13 afterward.

| Observation | Actual UTC on December 1 | Source cutoff label on April 1 | Published batch |
| --- | --- | --- | --- |
| Initial load started | 18:56:15.021508 | 12:00:00 | `919405b9-e70a-40ee-a6a0-c8f6a6698a8a` |
| Coordinator read the committed $17.68 | 18:56:15.125577 | — | Initial report still visible |
| Retry of verified incremental batch started | 18:56:15.303650 | 13:00:00 | `d1c672ed-cacf-4bb8-9cb1-c45b8bc71993` |
| Replay started | 18:56:15.379177 | 13:00:00 | Same incremental batch |

Non-superuser test sessions used MySQL's fixture clock so the published cutoff labels matched the independent oracle exactly. The coordinator and loader recorded real elapsed sequence on December 1. ODS read-view membership determined which commits were visible. The production command takes its clock label from MySQL.

Both BI accounts had SELECT on `PublishedQuarterly`. Each read the full view projection and received error 1142 on raw ODS repayment reads, raw reporting table reads and reporting table deletes. The unentitled account received 1142 on the view itself. The extractor could read only the journal and two projections. The publisher could read and replace aggregate rows and update the two batch metadata columns. It was denied an ODS repayment read and report-table DDL. The test checked the exact columns available to the extractor and both readers. [SHOW GRANTS and actual denials](quarterly-pipeline-output.txt)

## AC-37 and AC-39

For the fixture windows, the coordinator read keys, business event times and exact cents from the ODS base tables, and captured the visible journal IDs on both sides of the load while commits were held fixed. The extractor used its own consistent read. Its verified DuckDB facts and the coordinator's independent ODS facts each matched the hand-calculated oracle when paired with rows obtained through the reporting accounts. During recovery with a newer commit present, the comparison used the coordinator's retained snapshot for the pending batch. [Original expected results](../../tests/reporting/expected.json) · [Fixture comparator](../../tests/reporting/check_quarterly.py)

| Fault or change exercised | Observed outcome |
| --- | --- |
| DuckDB test index rejected the second repayment | The process exited with a duplicate-key constraint error. Reopening DuckDB showed the initial facts, journal membership and batch. The reader still saw $23.45. Dropping the injected index allowed warehouse verification. |
| MySQL trigger rejected the Q2 insert after replacement began | MySQL returned 1644. DuckDB retained the verified incremental batch with publication pending. A fresh reader saw all three previous quarter rows and the initial batch and cutoff. Removing the trigger and rerunning published that same pending ID at $41.13. |
| Repeat with unchanged input | The warehouse recorded a replay. Both accounts saw the same batch, cutoff and rows. The stored Q2 repayment deltas were +2,345 cents for initialization and +1,768 for the second batch. The replay added zero cents and zero facts. |
| Two transactions overlapped | Connection 55 held change 2 uncommitted. Connection 56 committed changes 3 and 4 together. The first extraction saw IDs `[1, 3, 4]` and Q2 repayments of $46.56. After connection 55 committed, the next extraction saw `[1, 2, 3, 4]`. Its correction moved a payment into Q1, yielding $19.01 in Q1 and $23.11 in Q2. Both loads had the same test clock label. |
| Rolled-back delete, then committed key move | The writer could see change 5 before rollback. Other connections never saw it. The published batch stayed unchanged. Moving repayment 3 to 4 later generated changes 6 and 7 and left exactly keys 1, 2 and 4. |
| Newer source commit during failed publication | Change 8 removed repayment 4. Publication failed. An activation correction then committed as change 9. Recovery published the verified change-8 batch with Q1 funded principal of $125.49. The next load moved that amount and its loan count to Q2. |
| Missing local acknowledgement after MySQL commit | The test recreated the post-commit state by clearing the local published flag. Rerunning verified the existing report and restored the acknowledgement with the same batch ID and rows. |

## Baseline and remaining acceptance work

```sh
/opt/homebrew/bin/python3.12 tests/entitlements/integration.py
/opt/homebrew/bin/python3.12 -m unittest discover -s tests/entitlements -v
/opt/homebrew/bin/python3.12 docs/diagrams/tools/validate_erd.py
/opt/homebrew/bin/python3.12 tests/reporting/check_quarterly.py
```

The MySQL suite ended with `ALL EXPANDED INTEGRATION CHECKS PASSED`. It ran the normal clean build, dashboard SQL and HTTP, 45 midterm checks, 87 early-workflow checks, entitlement and workflow SQL, migration preservation, runtime grant denials, console concurrency and observability. The clean ODS reported 22 tables, 141 columns, 33 FKs, 58 checks, 33 procedures, two functions, six views and eleven triggers. The historical migration fixture now reads the pinned revision's own manifest. The standalone suites passed nine unit tests, 5,030 design assertions including 57 targeted audit regressions, and the fixture checker with eight negative cases. The [earlier dashboard browser evidence](dashboard-screen.md) covers Chromium.

The $17.68 change was a controlled SQL transaction. The remaining user-journey demonstration is to post that repayment as an authenticated borrower through the finished application, verify the receipt and allocation, then refresh the dashboard and quarterly report. Correction and deletion scenarios used fixture-owner access to exercise extraction. The run used small fictional data, a single local server with separate databases, and SQL BI accounts. Scaled performance, delegated human identity and exact-release-tag verification retain their own acceptance cases.
