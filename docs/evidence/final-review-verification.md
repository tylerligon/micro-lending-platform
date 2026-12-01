# December 1 acceptance verification

The later [dashboard screen run](dashboard-screen.md) verifies the service, GUI and paging implementation. The results and hashes below describe the earlier SQL-only dashboard revision.

Run on December 1, 2026 (America/New_York) on macOS 15.6.1, Apple Silicon. Tested local HEAD `2d54c0038c4d2c231dab7a4771b35f4fc7502b80` with the working-tree files below. The local `origin/main` ref still pointed to `0e5679bf206367e19c4a519204e483129d113948`, the pinned source for the [November 30 review](baseline-verification.md). The December run has no release tag.

| Working-tree test input | Git state | SHA-256 |
| --- | --- | --- |
| [ERD validator](../diagrams/tools/validate_erd.py) | Modified | `e54bcf97d09ae0f925eb14095577faec54f9fc104bd0c902af548a502142afba` |
| [Integration harness](../../tests/entitlements/integration.py) | Modified | `80b1c18d27bbb401a340198d5400c577b7d608795762a73f450606c4cb461ea0` |
| [Daily metrics routine](../../database/02_programmability/012_daily_ods_metrics.sql) | Untracked | `a6c0b23381234653c024700d03bfcc04a941abbe828f6a6031b3fdad79556127` |
| [Daily metrics fixture](../../tests/sql/daily_ods_metrics.sql) | Untracked | `c1fd169328d2517c4eff277a9a3f9e9cf5c224646c9d3ae98f17f0d835e8e624` |
| [Quarterly checker](../../tests/reporting/check_quarterly.py) | Untracked | `82dad4f04ec615ec5eb8ebf330edc6216585ab7fece9b19d53b2fa58d050f7fa` |
| [Quarterly source fixture](../../tests/reporting/fixture.json) | Untracked | `e40b3e351509a2ba6afcb590a7c4c5e3192570850e0845d161f39768029b23d9` |
| [Quarterly expected snapshots](../../tests/reporting/expected.json) | Untracked | `1db1f038430fae9ce37ab3144709eec5ecf42fca2e342488640871823cfa1b63` |

The testing index was modified. The reporting README and this evidence record were untracked documentation.

## Live MySQL

The Oracle MySQL Community Server 8.0.46 macOS ARM archive matched its published MD5 `aefb850c25a2c703a63554283fb94cae`. Both the client and server reported 8.0.46. The command used Python 3.12.14 with OpenSSL 3.5.8. The archives for 8.0.46 and 8.4.11 both reached a server initialization SIGSEGV under the workspace sandbox. The 8.0.46 harness ran with scoped approval. It initialized its own temporary data directory, bound its own loopback port, and stopped and removed its instance on exit. The dashboard schema and routine were installed explicitly by the harness. [Official MySQL archive](https://dev.mysql.com/downloads/mysql/8.0.html)

From the repository root, with `mysql_home` set to the extracted archive and `verification_python` to the Python 3.12.14 executable:

```sh
"$mysql_home/bin/mysql" --no-defaults --version
"$mysql_home/bin/mysqld" --no-defaults --version
MYSQLD_BIN="$mysql_home/bin/mysqld" MYSQL_CLIENT_BIN="$mysql_home/bin/mysql" \
  "$verification_python" tests/entitlements/integration.py
```

The final run exited 0. Selected actual output:

```text
MySQL server 8.0.46
PASS FR-34 / AC-31 dashboard SQL: UTC boundaries, exact cents, cutoff, event grain and scope
DayUTC  CutoffUTC                    RequestsSubmitted  LoansActivated  FundedPrincipal  RepaymentsPosted
2026-09-12  2026-09-12 12:00:00.000000  3  2  1200.02  420.03 (Administrator)
2026-09-12  2026-09-12 12:00:00.000000  3  2  1200.02  420.03 (Auditor)
Dashboard denial: Borrower and Auditor after each grant revocation returned 1644 (45000), no rows
PASS late-commit diagnostic at fixed cutoff: displayed count 3 with keys 103, 104, 109; fresh SQL detail keys 103, 104, 109, 111; refreshed count 4
PASS 45 midterm checks, entitlement SQL and table-driven workflow regressions
PASS 87 early-workflow checks
PASS upgrade preserves users, requests, memberships and audit history; upgraded commands work
PASS runtime cannot write base users, read raw audit or execute internal lock helper
PASS console runtime denied EXECUTE on the private dashboard routine (1370 / 42000)
PASS real connection failure, local fallback alert, recovery write and protected monitoring
PASS PDF metrics, trace links and measured remediation: p50 207.97 -> 19.82 ms; p95 211.88 -> 46.42 ms
PASS two HTTP sessions, independent audit actors, concurrent edits, revocation, last-admin race, logout, denial deduplication, audit fallback and redaction
ALL EXPANDED INTEGRATION CHECKS PASSED
```

The core schema reported 20 tables, 136 columns, 33 foreign keys, 58 checks, 28 procedures, two functions, four views and two triggers. The timing sample is from the small observability fixture. AC-31 remains partial pending the dashboard service, GUI and screen evidence.

## Late commit and future drill-down

The [harness diagnostic](../../tests/entitlements/integration.py#L100-L138) started an independent writer transaction with RequestID 111 and a submission event at 11:30 UTC. The noon dashboard and diagnostic detail excluded it while the transaction was open. Once the writer committed, a fresh detail query at the same noon business cutoff returned four keys. Refreshing the summary returned four. The detail query used the fixture coordinator solely to measure event membership.

The aggregate already reads its four measures from one committed MySQL read view. A repeat call gets a new read view, and `SubmittedAt` records business time. The schema has no commit watermark or reusable dashboard snapshot. Before exposing drill-down, the service must bind the metric and every detail page to the same authorized snapshot or materialized safe rows. The context must bind the actor, current entitlement, day, cutoff, filter and order. Reauthorize before selection on every page, and use a bounded page and a stable ordering with a unique tie-breaker. If the matching snapshot is unavailable, expired or invalidated, the service must require a refresh and the GUI must refresh both summary and detail. Reusing the timestamp or comparing totals alone cannot establish matching membership. AC-32 remains open pending this service and GUI behavior, including the concurrent-write acceptance test.

## Unit, design, and reporting checks

```sh
"$verification_python" -m unittest discover -s tests/entitlements -v
"$verification_python" docs/diagrams/tools/validate_erd.py
"$verification_python" tests/reporting/check_quarterly.py
python3 tests/reporting/check_quarterly.py tests/reporting/expected.json
```

- Console unit tests exited 0. The runner reported `Ran 9 tests` and `OK`.
- The design validator exited 0 with `PASS: 5023 design assertions` and `Including 57 targeted audit-contract regression cases.` The FRD 1.3 check compares the ordered canonical inventories, including FR-01 through FR-48 and AC-01 through AC-47. Two in-memory negative checks verified removal of either canonical end row fails validation. The 15-entity ERD and TDD remain the earlier design baseline.
- Both reporting checker modes exited 0 with `PASS initial, incremental, and replay snapshots (exact cents, distinct fact keys, one row per quarter)`. Q2 incremental deltas were `+0 +0 +1768` and all replay deltas were zero. The fixture run printed eight rejection passes. They cover extra activation, quarter and snapshot fields, missing repayment event time, a Boolean count, a one-cent error, a duplicate repayment and a duplicate quarter.
- AC-38 and AC-39 still need production-shaped extracts from the live ODS and warehouse at a shared publication cutoff, a separate reporting database, entitled and denied reads, and failure and recovery with the prior snapshot visible.
