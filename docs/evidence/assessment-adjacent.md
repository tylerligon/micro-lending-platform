# December 2 assessment-adjacent integration

The shared checkout starts at `f2b85ac`. The integrated tests ran on disposable MySQL Community 8.0.46, DuckDB 1.4.3 and real headless Chrome 158.0.8127.89. Each database server used a temporary data directory. The application listened on loopback for the browser checks.

The current evaluator run archived `app/`, `build/`, `database/` and `reporting/` from disposable snapshot `75b48fcf58b2431addbefb546508fefc277f5a1a`, tree `914ef06aef0f634dc61c105606357a7e99dd9db5`. The helper created its test tag inside a temporary clone. The shared checkout and its refs were preserved. [Evaluator test](../../tests/release/check_release.py)

## Cross-feature result

Tyler owns FR-08 and AC-04. The test fixture wrote request 202 in `PendingReview` with a completed passing `Submission` evaluation and encrypted, request-bound funding inputs. Browser review and all later actions used their normal application routes. [Seed fixture](../../tests/lending/fixtures.py) · [Integration entry point](../../tests/integration/assessment_adjacent.py)

| Step | Actual result |
| --- | --- |
| Administrator review | Chrome opened the request for funding. A lender claiming the Administrator role received HTTP 403. A separate SQL fixture verified the exact 14-day window, rejection reasons, and denial before successful assessment. |
| Listing and activation | The authorized lender saw request 202 in the fundable list. Chrome posted $350, $100 and $150 across two lenders. The first contribution had no loan ID. At full funding, SQL independently found one loan, 402, three Applied commitments and three $200 installments. After activation an exact retry returned its first receipt. The changed amount returned HTTP 409. |
| Borrower repayment | A Restricted borrower signed in and paid $600. Chrome showed one receipt. SQL found three $200 allocations, zero outstanding principal and state `Repaid`. The same key and amount returned identical receipt bytes. A changed amount, the wrong borrower and a missing CSRF token were denied. |
| Delegated attribution and Audit Trail | Chrome found the repayment and related allocations by request and verified user. The as-of result retained the exact $600 amount. The single correlation tied the repayment and completion events to the technical gateway and borrower 7. The automated completion retained the person as its initiating user. The role-to-asset query succeeded for the Administrator and was denied to the Auditor. |
| Reports | The same payment increased UTC daily repayment detail by $600. The first and second loads used the same ODS, persistent DuckDB and separate MySQL reporting schema. Q4 rose from 0 to 60,000 repayment cents with one activation and 60,000 funded cents. Replaying an unchanged source preserved the published batch ID, cutoff, keys and cents. |

## Executed regressions

Run from the repository root with Python 3.12, the [application dependencies](../../app/requirements.txt) and [reporting dependencies](../../reporting/requirements.txt). Set `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` to MySQL 8 executables. For browser tests, install Playwright and set `NODE_PATH` if needed. Set `CHROMIUM_BIN` to the Chrome or Chromium executable and `DASHBOARD_BROWSER=1` to enable the existing dashboard walkthrough.

| Command | Result |
| --- | --- |
| `python -u tests/integration/assessment_adjacent.py` | Passed review, funding, Restricted borrower repayment, replay, denials, Audit Trail, role assets and three-store reconciliation. |
| `python -u tests/integration/assessment_adjacent.py --upgrade` | Passed on populated `f2b85ac`. Preserved all rows in 33 prior tables apart from additive policy rows, retained the previous temporal query result and reader privileges, and refused the second invocation before DDL. |
| `python -u tests/lending/live.py` | Passed exact-cap and same-reference races on separate connections, both funding/cancellation winners, two injected activation failures, release at expiry, deadline minus one microsecond, Jan 31 schedules, live eligibility and receipt conflicts. |
| `python -u tests/repayments/form_live.py` | Passed ownership, Restricted sign-in, stale metadata, exact replay, and a real browser recovery after a committed payment’s response was dropped. |
| `python -u tests/repayments/live.py` | Passed oldest-first allocation, a killed connection after tentative completion, concurrent posts and exact terminal replay. |
| `python -u tests/audit/live.py --mysql-home /path/to/mysql --browser` | Passed the 200-row visible cap, SQL raw-table denial, binding mismatch, Auditor redaction in changes and as-of modes, and revocation for an already signed-in user. |
| `python -u tests/temporal/run.py --mysql-home /path/to/mysql --with-repayment` | Passed empty and populated typed cutover, denial and redaction, invisible uncommitted release, killed-connection rollback, and restart-persistent attempts. The regression uses a permitted state update because lending now guards commitment amounts and keys. |
| `python -u tests/identity/live.py` | Passed 30-second expiry, proof and field binding, checkout reuse, revoked grants and direct privilege checks. The separate pruner ran without a human actor. |
| `python -u tests/reporting/repayment_flow.py` | Passed the prior settlement, completion and replay regression on the fresh current schema. |
| `python -u tests/reporting/repayment_flow.py --upgrade dashboard` and `--upgrade quarterly` | Both populated upgrades passed. The second also preserved the previous warehouse publication. |
| `python -u tests/entitlements/integration.py` | Passed the expanded regression, including 45 midterm and 87 early checks, the HTTP workflow matrix, migration, concurrent policy edits, denial auditing and observability. |
| `python -u tests/dashboard/live_financial.py` | Passed the financial dashboard in Chrome, including multi-page reconciliation, late writes, refresh, and revocation. |
| `python -m unittest discover -s tests/entitlements -v` and `python docs/diagrams/tools/validate_erd.py` | Passed 9 unit tests and 5,042 design assertions. The design validator covers the original model baseline. |
| `python -u tests/release/check_release.py` | Passed the existing exact-tag regression, negative builds, populated v1-to-v2 migration, interrupted DDL and restore. |
| `python -u tests/release/check_release.py --current` | Passed the current runtime snapshot in a disposable clone. The evaluator verified three stores, registered the new scoped account grant files and checked direct table denials. |

The fresh ODS census was 38 tables, 318 columns, 37 foreign keys, 74 CHECK constraints, 70 procedures, 8 functions, 8 views and 60 triggers. The upgrader preserves existing procedure grantees because MySQL removes routine-specific grants when a procedure is dropped. The populated test exercised the old reader before and after replacement.

## Release boundaries

The actual submission worker and production frozen-input path still need Tyler’s handoff and a rerun from `Submitted`. The proposed delegated identity covers repayment and the role-to-asset read locally. Lending still uses the trusted gateway, and Audit Trail uses exact named-reader bindings. Instructor acceptance of the delegation design, the full role-to-asset and audit mutation inventory, failed-attempt search, final model alignment, the scaled workload and the submission release remain open. The repayment form validates the metadata revision at submission validation. A metadata change committed between validation and posting can leave the in-flight request governed by the earlier revision while MySQL rechecks payment authorization and financial invariants.
