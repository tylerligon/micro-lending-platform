# FR-26 operational reports and AC-22

Verified on a fresh, disposable MySQL Community 8.0.46 ODS over a private Unix socket. The browser test used headless Chrome against the shared console on loopback.

## RQ-06 monthly repayment summary

The Administrator and Auditor each read the January through April 2025 interval in two pages. The grand total was $600.00 on both pages.

| UTC month | Posted repayments | Distinct loans | Principal repaid | Average repayment | Running principal |
| --- | ---: | ---: | ---: | ---: | ---: |
| January | 2 | 1 | $250.00 | $125.00 | $250.00 |
| February | 1 | 1 | $150.00 | $150.00 | $400.00 |
| March | 1 | 1 | $200.00 | $200.00 | $600.00 |
| April | 0 | 0 | $0.00 | Not applicable | $600.00 |

The independent source query counted four repayment headers and eight allocations totaling $600.00. The interval excludes repayments one microsecond before January and at the start of May. The SQL reads `Repayment` at its base grain, uses the existing `PostedAt` indexable range predicate, joins a complete UTC month series, and calculates the running total before applying the cursor. The existing quarterly settlement regression separately reconciled the ODS, DuckDB, and reporting database and passed unchanged-source replay.

## RQ-07 review and stalled-funding queue

| Request ID | Fixture state | Queue result |
| --- | --- | --- |
| 611 | PendingReview, assessed Pass | First row. Submission evaluation completion is the state-entry time. The latest note timestamp is visible. |
| 612 | OpenFunding, assessed Pass, no Pending commitment | Second row. Administrator approval is the state-entry time. |
| 613 | OpenFunding with a $100 Pending commitment | Excluded. |
| 614 | Rejected | Excluded. |
| 615 | OpenFunding with an elapsed deadline | Excluded. |
| 616 | Submitted, assessment incomplete | Excluded. |

Both roles returned exactly **611, 612** and the test independently checked the source timestamps. The queue uses a Pending commitment existence check and selects the latest note timestamp without multiplying rows. A request with missing historical state-entry evidence has an unknown elapsed time and sorts after requests with known times. The summary includes stable borrower IDs, assessment outcome, and note time. Only the Administrator drill-down returns the frozen monthly income and external obligations with assessment condition flags. It requires active queue and review permissions and a request currently in the queue.

HTTP reads were denied for anonymous clients, Borrowers, Lenders, role impersonation, and Auditor drill-down. Removing the Auditor queue permission via the entitlement procedure denied a read from the same session while the monthly report still succeeded. Direct SQL denied protected table and internal view reads to the execute-only lending gateway and denied report routine execution to the console account.

The test seeded assessment results and frozen inputs. Approvals, rejection, and the Pending commitment used the lending service procedures. The standalone automatic assessment worker and instructor acceptance of deployment and delegation remain pending.

## Rerun and integration

With the project application and reporting dependencies installed, point `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` to MySQL 8 executables. Run `python -u tests/reporting/operational_live.py`. Set `OPERATIONAL_REPORTS_BROWSER=1` and configure Playwright and `CHROMIUM_BIN` to include the Chrome walkthrough. Run `python -u tests/reporting/repayment_flow.py` for the existing quarterly settlement and replay regression.

The console imports `app/operational_reports.py`. It uses `PAGE` and `handle` for the HTML page, `matches` and `handle` with the authenticated session for the GET data routes, and `operation` for safe route labels. The page is `/operational-reports`, the report GETs are `/reports/monthly` and `/review-queue`, and the private drill-down is `/review-queue/{id}`. Each data call requires the existing `X-Acting-Role` header. Cursors are signed for the authenticated actor, acting role, and filter set. Each page re-evaluates the data at its own UTC cutoff.

Install `database/02_programmability/037_operational_reports.sql` after `036_lending.sql`. Apply `database/operational_report_grants.sql` to the existing `lending_gateway` account. The file grants only the three public routines. The feature uses the existing local gateway connection and lending envelope key settings.

[Focused live test](../../tests/reporting/operational_live.py) · [Fixture](../../tests/reporting/operational_seed.sql) · [Browser check](../../tests/reporting/operational_browser.cjs)
