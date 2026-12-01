# Track D evaluator and migration verification

Executed December 1, 2026 on macOS arm64 with Python 3.12.11, MySQL Community client/server 8.0.46, DuckDB 1.4.3 and PyMySQL 1.1.2. The harness used a new socket-only MySQL server, a private data/output directory and a scratch Git clone. It ran with scoped host execution because the native MySQL build crashed during initialization in the workspace sandbox. [Evaluator instructions](../Evaluator_Build.md) · [Harness](../../tests/release/check_release.py) · [Sanitized transcript](evaluator-build-output.txt)

## What ran

```bash
MYSQLD_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysqld \
MYSQL_CLIENT_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysql \
/private/tmp/cs437-quarterly-env/bin/python tests/release/check_release.py
```

The exact-tag case used the annotated scratch tag `scratch-release`, resolved to `200766097b77e11736296f30f43d5678f0ef3aa1`. Its parent was the committed dashboard baseline `8fb8b54e7c7ae80ee922c5e77c63d0cc2a3b3f0b`. The test copied the then-working-tree quarterly source DDL, reporting DDL/grants, loader and direct dependencies, added the quarterly source to the scratch manifest, and copied the release tooling. It committed that snapshot in the scratch clone. The transcript lists the input paths. During evaluation, the harness then poisoned the scratch checkout's schema and loader and added an untracked SQL file. The tag build used the committed blob hashes and passed. The project repository received no tags, commits or published artifacts from this run.

| Case | Observed result |
| --- | --- |
| Exact annotated tag and supplied full SHA | ODS, persisted warehouse and the separate MySQL report all verified. File step count matched `build_admin.BuildStep`. Three successful store versions pointed to the scratch commit. |
| Tag/commit, tagged file, tool, configuration, order | Missing tag, branch name, bare commit, SHA mismatch, missing grants file, bad manifest start, missing login configuration, missing Python and missing MySQL client stopped before any database writes. |
| Connectivity and occupied targets | Stale Unix socket returned MySQL 2002. Pre-existing ODS, reporting and admin schemas each retained their sentinel row. The existing service account and existing warehouse output were preserved. A second build on the completed server left its seven ODS users and original run record intact. |
| Inline seed marker | A scratch tag placed a probe immediately after the manifest marker. The probe successfully found seven seeded users before the following install step. |
| Partway SQL failure | MySQL 1064 at the injected script line. The prior schema remained, later Role seed/report/warehouse did not run, and SQL/file evidence recorded failure. The injected marker was absent from operator output and the log. |
| Validation failure and silent fixture drift | A tagged SQL validation `FAIL` produced a nonzero exit before warehouse creation. A different syntactically valid seed moved a repayment across quarters. The release checks rejected the resulting totals even though the loader itself reconciled them against the changed ODS. Neither failure stamped a release version. |

The baseline ODS reported 22 tables, 141 columns, 33 FKs, 58 CHECKs, 33 procedures, two functions, six views and eleven triggers. It loaded seven users, eight memberships, six requests, two loans, four repayments, 61 audit events and 208 changes. The repayment smoke used the composite primary key with `const` access. DuckDB held two activation and four repayment facts. The shared publication batch and source cutoff matched in DuckDB and under both MySQL reader accounts. The readers could not read the report base table, and the console account could not read the ODS User table.

| Quarter | Activations | Funded cents | Repaid cents |
| --- | ---: | ---: | ---: |
| 2026-Q1 | 0 | 0 | 0 |
| 2026-Q2 | 0 | 0 | 0 |
| 2026-Q3 | 2 | 150000 | 30000 |
| 2026-Q4 | 0 | 0 | 45000 |

## Historical ODS migration and recovery

Scratch tags `scratch-ods-v1` and `scratch-ods-v2` point to the existing entitlement and table-driven workflow commits `189ed0f95dbf34f34d392f87e8ee2d9c33192bf4` and `b00bbe1547e28e2b39ef41dcede146b47cfd2b35`. The harness built the tagged v1 manifest, loaded its fictional historical fixture, captured ordered full-row snapshots of 14 business and audit tables, and took a private `mysqldump` with routines and triggers. After running the exact tagged v2 upgrade, every captured row compared equal. Three workflow tables and four transition rules were present. The SHA-256 of the create-request procedure definition changed, and a new Draft could be created through the upgraded procedure.

The failure variant is the scratch revision `3d4533dc11e6f41a9c702c4e8f18c37b9f2e7b40`. It returned MySQL 1064 after the first AuditEvent CHECK drop had committed. The failed schema still held the original data, with one fewer CHECK and v1 object stamps. A separate fresh restore from backup matched the original rows, CHECKs and v1 object stamps. The approved migration then passed against that restore. The recovery used a fresh schema and retained the partial schema for inspection until test teardown.

## What needs another build

- **Tracks A, B and C.** Build the tagged manifest with repayment and dedicated gateway grants, the remaining dashboard drill-down routines/API/browser and their console grants, and the three temporal SQL fragments plus historical cutover. Confirm the seed sits before capture and that the DB-bound history readers retain their own grant boundary. Re-run object validation, browser/SQL role and revocation checks, real borrower repayment through both reports, and history preservation and redaction. The Track D scratch baseline predates these integrations.
- **Tyler’s FR-08 / AC-04 and downstream lending.** Build again when automatic assessment, review/recheck, funding, activation, expiry, borrower-facing repayment and delinquency changes are integrated. Verify normal-service calls with a fresh tagged fixture and recheck the derived dashboard and quarterly totals from the same transactions.
- **Delegation, metadata, oversight and operational evidence.** Rebuild with FR-47 identity, governed metadata and form rendering, scoped reports, the Audit Trail screen and durable rejection/recovery paths. Repeat grant denials, audit attribution, temporal rollback and safe error checks. Populate and run the separate representative-volume performance proof once those objects stabilize.
- **Final tag and multi-store migration.** The object counts above are measured for the scratch tag. Integration owns the final executable census, editable three-store models, traceability, acceptance workbook and clean evaluator rehearsal. The demonstrated migration covers the ODS only. A tagged upgrade for the integrated repayment, audit, dashboard and evaluation SQL and the warehouse and reporting stores still needs a populated predecessor, explicit data-preserving steps and version/migration evidence. That release-level run is required for full AC-46. The scratch checks cover the build and safety portion of AC-26 and the evaluator/versioning portion of AC-46.

## In-progress integration probe

A separate exact scratch tag, `scratch-integration-probe` at `cd311edc864d22d723ea512b5d71b1ae4e20caa0`, used the integration worktree's manifest inputs, console grants and the Track D tools on the same committed base. The effective order placed the fictional seed immediately after workflow reference data, then installed repayment, all three temporal fragments and the temporal baseline call. The build passed all three stores and reproduced the same quarter totals. Its ODS census measured 33 tables, 287 columns, 34 FKs, 67 CHECKs, 48 procedures, four functions, eight views and 53 triggers. This probe exercised the manifest cutover and existing release smoke. Dedicated repayment/history accounts, feature acceptance, future integrations and the eventual submission tag still need their own runs.
