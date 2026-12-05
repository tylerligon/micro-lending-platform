# December 2 operational workflow integration

Verification used temporary MySQL Community 8.0.46 data directories, private Unix sockets, and Chrome over loopback. The existing checkout began at `f2b85ac` with the uncommitted December 2 assessment-adjacent work. The browser fixture starts with a seeded passing Submission evaluation and encrypted request inputs. Tyler owns the automatic assessment worker. [Prior integration](assessment-adjacent.md) · [Fixture](../../tests/lending/fixtures.py)

| Acceptance case | Verified result |
| --- | --- |
| AC-17 | Jan 15 had $0 overdue. Jan 16 had $200 overdue and one day past due. A $250 payment cleared delinquency and left an Active loan with $350 outstanding. Feb 16 had $150 overdue and one day past due. Re-evaluation added no duplicate transition. An injected audit failure rolled back the observation. The installed UTC event ran under `delinquency_worker` and refreshed the outstanding loans. [Delinquency results](delinquency.md) |
| AC-18 | The Administrator's note and same-loan correction both remained readable. Loan 501 stayed at $550.00 outstanding. Cross-target correction, edits, deletes and unauthorized appends were denied. An injected audit-write failure rolled back the note. The HTTP test accepted a 4,000-character note and rejected 4,001 characters. [Oversight results](oversight-notes.md) |
| AC-22 | From January through April, monthly totals were $250/$150/$200/$0 and running totals were $250/$400/$600/$600. Eight allocations reconciled to four repayments and one $600 grand total. The exact queue IDs were 611 (PendingReview) and 612 (unpledged OpenFunding). The Administrator opened frozen review inputs. The Auditor's drill-down was denied. [Operational report results](operational-reports.md) |
| AC-30, downstream | With two overdue loans still recorded as Current, approval and first, additional and final funding were denied against live balances. The block held after clearing one loan. Existing commitments, loan terms and the original Submission evaluations were preserved. After both cleared, approval and funding succeeded once the Administrator explicitly lifted the restriction. Participating lenders saw only their financed loans. The automatic denial on a newly submitted application remains open. [Credit-gate results](delinquency.md) |

Chrome followed the shared console links. A request note appeared in the review queue at the exact recorded time. Review and three commitments funded one $600 loan. The Administrator evaluated it and appended a loan note and correction with the balance still at $600. A participating lender saw the schedule. An unrelated lender received HTTP 404 and a participating lender could not evaluate the loan. The borrower repaid $600 through the existing form. The Auditor's current-month report increased by $600. The sequence passed on a fresh ODS and both populated upgrade paths. [Browser walkthrough](../../tests/integration/assessment_adjacent.cjs)

Upgrading `f2b85ac` preserved rows in 33 prior tables. Upgrading the pre-operations December 2 snapshot preserved rows in 38 prior tables. Existing permission and workflow rows were retained alongside additive entries. Both kept the prior temporal result, reader and posting grants. Both refused a second invocation before DDL. A fresh Chrome run passed sequentially after one parallel Chrome process timed out. [Upgrade and browser harness](../../tests/integration/assessment_adjacent.py)

The current evaluator built all three stores from scratch commit `57f22dbe61ffb86c2283bfb1b0ea0e63a1d227d8`, tree `1f2a8368d83d3dd6a30c004eca2d65064707932f`. Its ODS census recorded 38 tables, 318 columns, 37 foreign keys, 74 CHECK constraints, 82 procedures, 9 functions, 9 views and 62 triggers. The evaluator registered the tagged grant files, checked base-table denials, and installed the UTC event after checking the historical fixture and quarterly publication. [Evaluator test](../../tests/release/check_release.py)

## Rerun

Use the application and reporting requirements, MySQL 8 binaries, and Playwright with `CHROMIUM_BIN`. Set `MYSQLD_BIN`, `MYSQL_CLIENT_BIN` and `NODE_PATH` as needed. Run from the repository root.

| Command | Coverage |
| --- | --- |
| `python -u tests/integration/assessment_adjacent.py --operational` | Combined browser flow on a fresh schema. |
| `python -u tests/integration/assessment_adjacent.py --upgrade --operational` | Populated `f2b85ac` upgrade, row and grant verification, and the combined browser flow. |
| `python -u tests/integration/assessment_adjacent.py --dec2-baseline /path/to/pre-operations-source --operational` | Same verification against a saved source copy of the uncommitted December 2 baseline. |
| `python -u tests/delinquency/live.py`, `python -u tests/oversight/live.py --browser`, `OPERATIONAL_REPORTS_BROWSER=1 python -u tests/reporting/operational_live.py` | Controlled dates, scheduled worker, notes, reports, grants and denials. |
| `python -u tests/integration/assessment_adjacent.py`, `python -u tests/lending/live.py`, `python -u tests/repayments/live.py`, `python -u tests/repayments/form_live.py` | Seeded lending-to-report regression, competing transactions, settlement rollback, and receipt recovery. |
| `python -u tests/audit/live.py --mysql-home /path/to/mysql --browser` | Audit history, attribution, redaction, raw table denial and live revocation. |
| `python -u tests/reporting/repayment_flow.py` and its `--upgrade dashboard` and `--upgrade quarterly` variants | Three-store settlement and replay. Populated upgrades also retain the historical quarterly publication. |
| `python -u tests/release/check_release.py --current` and `python -u tests/release/check_release.py` | Current runtime build and existing exact-tag, interrupted DDL and restore checks. All test refs are in disposable clones. |

The operational endpoints reuse the local console and lending gateway. The daily service has execute permission on its sweep only. Monthly and queue reports read the ODS directly. The three-store quarterly extraction and publication passed separate regressions. AC-04 and the automatic assessment part of AC-30 remain open. Instructor acceptance of deployment and delegation is pending. [Local setup](../../README.md#installments-oversight-notes-and-operational-reports)
