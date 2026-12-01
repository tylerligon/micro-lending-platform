# Integrated repayment and release verification

December 1, 2026. The input was the shared working checkout based on `8fb8b54e7c7ae80ee922c5e77c63d0cc2a3b3f0b`, including its uncommitted quarterly pipeline. The project branch was seven commits ahead of its locally recorded upstream. Tyler’s automatic assessment is a separate deliverable.

## Reproduce the checks

The local [Git bundle](../../../CS437-integration.bundle) contains the full history and the annotated tag `scratch-integrated-wave`. Its SHA-256 is `db592cf64700ce2687e67111cf1db7a1064e06b0023c0a14951df9610167060a`. The tag object is `3f7ee1bede6430da40c978b866ae5fb61e9f0911`. It resolves to commit `c2b3ca20c0a4e65f808bc8181fb387132834a413`, tree `98c24ec87f06b4ca373e8f08dbd2f45a69a4908a`. All 158 paths in that tree matched the shared checkout byte-for-byte, including executable modes, before the results were recorded. The four workstream chats had finished. The tag exists in the scratch repository and the bundle.

From the directory containing the workbook and bundle, use the following commands. Set up the disposable server and evaluator environment as documented in the [evaluator guide](../Evaluator_Build.md) before running the last command.

```sh
git clone --branch scratch-integrated-wave ./CS437-integration.bundle cs437-verified
cd cs437-verified
git bundle verify ../CS437-integration.bundle
bash build/evaluate_release.sh scratch-integrated-wave ../evaluator-output c2b3ca20c0a4e65f808bc8181fb387132834a413
```

From the integrated checkout, use MySQL Community Server and client 8.0.46, Python 3.12 with the dependencies in `reporting/requirements.txt`, and Node with Playwright and Chromium. Set `MYSQLD_BIN`, `MYSQL_CLIENT_BIN`, `NODE_PATH` and `CHROMIUM_BIN` as described in the dashboard and reporting instructions. All live test programs create disposable instances.

```sh
python -m unittest discover -s tests/entitlements -v
python docs/diagrams/tools/validate_erd.py
python tests/reporting/check_quarterly.py
DASHBOARD_BROWSER=1 python -u tests/entitlements/integration.py
python -u tests/dashboard/live_financial.py
python -u tests/repayments/live.py
python tests/temporal/generate.py --check
python -u tests/temporal/run.py --mysql-home /private/tmp/mysql-8.0.46-macos15-arm64 --with-repayment
python -u tests/reporting/live_quarterly.py
python -u tests/reporting/repayment_flow.py
python -u tests/reporting/repayment_flow.py --upgrade dashboard
python -u tests/reporting/repayment_flow.py --upgrade quarterly
python -u tests/release/check_release.py
```

For the tagged run, the launcher resolves the tag and reads the committed tree. The evaluator checks the seeded demo ODS, the persistent warehouse and the reporting database. [Evaluator instructions](../Evaluator_Build.md)

## Baseline and corrections

The pre-integration run passed 45 midterm checks, 87 early-workflow checks, nine console unit tests, 5,030 design assertions and eight reporting-fixture negative tests. The live three-store suite passed late-commit, correction, failed publication, recovery and replay cases. Its $17.68 payment was fixture-owner SQL. The requests-only dashboard supported one drill-down.

The first combined run settled loan 401 and published the correct amount, but the five temporal rows and two success events did not have one correlation. The posting command now propagates its chosen context to child triggers and restores the previous session context. The generated temporal SQL also needed an explicit character set for MySQL 8 stored-routine parameters with a collation.

The old reporting correction fixture updated facts that the final posting guards make immutable. The regression now installs the source up to the historical seed marker, before the financial and temporal cutover. Its two concurrent writers affect different dashboard revision days so the later journal IDs can commit first. The current-schema settlement and contention suites keep all guards enabled. [Correction fixture](../../tests/reporting/live_quarterly.py) · [Integrated settlement](../../tests/reporting/repayment_flow.py)

## Acceptance boundaries

The exact-tag build passed on December 1 at 22:00:55 UTC. Build ID `574ee3f836094fc0b57836936cec5039` records MySQL 8.0.46, DuckDB 1.4.3, Python 3.12.11 and PyMySQL 1.1.2. The clean build found 33 ODS tables, 287 columns, 34 foreign keys, 67 checks, 48 procedures, four functions, eight views and 53 triggers. The first warehouse load saw two loans and four repayments. Both reporting roles returned the same four quarters. Two temporal reader identities and the repayment gateway could execute their designated procedures and were denied direct access to LoanHistory. [Build record](integrated-build-record.json) · [Source hashes](integrated-source-register.json)

All 13 commands above exited zero, including nine console unit tests, 5,042 design assertions, the quarterly oracle and its eight negative cases, 45 midterm checks and 87 early-workflow checks. The shared dashboard test covered submitted requests. The financial dashboard test exercised the other three measures in SQL, HTTP and Chromium. Expected denials, rollbacks and injected evaluator failures count as passes when they produced the specified result. The release failure matrix uses additional disposable tags for its historical and deliberately damaged fixtures. [Full command output](integrated-wave-output.txt)

The fresh integrated run posted repayment 2 against loan 401. Its $102.04 settled three installments with $18.38, $41.83 and $41.83. One repayment version, three allocation versions, the new loan version and the two success events all carried `CCB1B234EDD211F1B97EE0FC4D8CD68E`. The Auditor's daily repayment tile moved from $0.00 to $102.04 and its detail identified the same composite repayment key.

| UTC source cutoff on December 1 | Publication batch | ODS and warehouse journal IDs | Q4 repaid cents for both BI readers |
| --- | --- | --- | ---: |
| 22:01:45.796490 | `b394653b-7637-4a5b-ac9b-b2dbc09866ba` | 1, 2 | 0 |
| 22:01:45.894542 | `84b327c3-5fea-4cb0-b41a-befed03a46a1` | 1, 2, 3 | 10,204 |
| Replay at the second cutoff | `84b327c3-5fea-4cb0-b41a-befed03a46a1` | 1, 2, 3 | 10,204 |

The same settlement and replay passed after two populated upgrades from `8fb8b54`. The requests-only predecessor retained its 21 prior tables' data. The predecessor with the quarterly journal retained 22 prior tables' data, plus its warehouse checkpoint and existing publication. Both upgrades matched eight sets of baseline keys and rejected a second invocation before DDL. [Integration regression](../../tests/reporting/repayment_flow.py)

| Cases | Evidence |
| --- | --- |
| AC-11–14, AC-27 | $250 split $200/$50. A further $150 and $200 settled the loan once. The kill occurred after a tentative final allocation, completion and audit. A fresh connection found the prior $400 intact. The runtime can execute the posting procedure. [Posting results](repayment-posting.md) |
| AC-15–16 | Repayment replay, conflicting reference reuse and the $300/$300 race against $350 passed. Funding receipts and funding/cancellation races require the later funding command. |
| AC-31–32 | All four dashboard metrics reconciled. The two activation measures counted loans once despite repeated contributions. Tied rows paged 20/5. Revoked access produced 403 and late commits required a refresh. [Browser/HTTP/SQL results](dashboard-financial-drilldowns.md) |
| AC-36–39 | Independent base-table reads, warehouse facts/journal membership and both BI readers reconciled. The new settlement entered the report through the borrower SQL command. The recovery suite also checked a retained prior publication, failed warehouse writes, out-of-order commit and replay. [Reporting results](quarterly-pipeline.md) |
| AC-40–43 | Eight mirrors matched 64 source columns and 44 historical fixture rows. Half-open as-of boundaries, value-to-NULL, scoped/redacted readers, rollback and restart-persistent failed attempts passed. The complete mutation inventory, all lending write paths, Audit Trail screen and service-wide failure handling remain open. [Temporal results](temporal-history.md) |
| AC-26, AC-46 | A scratch-tag evaluator built three stores. Negative cases cover tag, SHA, script, tools, configuration, connection, occupied targets, SQL and validation failures. A historical tagged v1→v2 ODS upgrade exercised partial DDL and backup recovery. The combined wave adds populated cutover from the requests-only ODS. [Evaluator matrix](evaluator-build.md) |
| Later waves | Verified human delegation, borrower UI, funding/activation, remaining operational reports, metadata-driven forms, three updated models, the 100,000-row performance run and the final partner rehearsal remain open. [Completion plan](../Final_Completion_Plan.md) |

