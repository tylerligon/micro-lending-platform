# Micro-Lending Platform

CS 437 Database Systems Implementation · Tyler Ligon and Anuvik Das

A classroom lending database with fictional money, controlled SQL operations, an
administrator console, configurable entitlements, table-driven request workflows,
and local observability.

## Start here for evaluation

**Presenting live?** Use the [interview README and presenter script](docs/INTERVIEW_README.md)
for video-aligned commands, clicks, expected results and speaking notes: the
$25 seeded payment and $505 loan. Anuvik presents the first 50% through approval;
Tyler presents the harder second 50% from funding onward, with one handoff.
For the compact version, open [demo commands and links only](docs/DEMO_COMMANDS_README.md).

For one-terminal local demo setup and background service control, use the
[demo launcher](docs/Demo_Launcher.md): `bash demo.sh build YOUR_RELEASE_TAG`,
then `bash demo.sh start`. Build includes one-time website password setup;
start/stop/restart reuse the saved data. MySQL 8 and Python 3.12+ are required.
After password setup, `bash demo.sh snapshot baseline` saves your starting point;
`bash demo.sh restore baseline` resets practice changes while retaining the saved
passwords. Both stop the demo first; run `bash demo.sh start` afterward.

1. Use a full Git clone. In the [evaluator guide](docs/Evaluator_Build.md), select the commit, create a private local tag, and build the seeded MySQL ODS, DuckDB warehouse and MySQL reporting schema on an empty instance.
2. Start Lending, Dashboard and Reporting with the [service runbook](docs/Service_Deployment.md). From the installer environment, run `bash build/setup_demo_passwords.sh --login-path "$MYSQL_LOGIN_PATH"` to set missing website passwords for the four demo roles; reruns keep existing passwords. Follow the [partner rehearsal](docs/Partner_Rehearsal.md) for setup details, a payment, replay, drill-down and publication.
3. Run the [release checks](docs/Evaluator_Build.md#run-the-complete-acceptance-suite) to exercise the build, populated upgrades, roles and browser journeys. The [published acceptance records](CS437-acceptance-evidence/README.md) cover `f9a4b48` and retain the earlier `fd56525` results. The [testing index](docs/Testing_Index.md) links cases to their evidence.

## Current review documents

| Document | Purpose |
| --- | --- |
| [Professor follow-up responses, questions 1–24](docs/Midterm_Followup_Responses.md) | Consolidated answers, contribution timeline and current evidence |
| [Functional Requirements Document](docs/Functional_Requirements_Document.md) | Business requirements and full-release acceptance criteria |
| [Technical Design Document](docs/Technical_Design_Document.md) | Lending design baseline and current implementation amendments |
| [Entitlements and administration](docs/Entitlements.md) | Roles, scoped permissions, authentication, audit and operational boundaries |
| [Table-driven request workflows](docs/Table_Driven_Workflows.md) | Implemented state/action/transition rules, demonstration and upgrade instructions |
| [ERD guide](docs/ERD.md) | Original lending model and linked entitlement/workflow extensions |
| [Milestones](docs/Milestones.md) | Dated historical implementation and verification records |

`docs/` holds the maintained FRD/TDD; superseded root copies are retained only in Git
history. The consolidated response document replaces the earlier partial answer set.
[Course handouts](docs/course) are instructor references. Editable diagrams and SVGs
are source/export pairs, not competing specifications.

## Implemented scope

The installed ODS has **42 base tables, 351 columns, 37 foreign keys, 71 CHECKs,
128 procedures, 13 functions, eight views and 117 triggers**. It includes eight
typed history mirrors. The original design validator covers 15 lending entities. The [executable data model](docs/Executable_Data_Model.md) covers all three installed stores.
The separate warehouse uses DuckDB. A second MySQL schema serves the quarterly report.
[Independent candidate rehearsal](docs/evidence/independent-rehearsal.md) · [Earlier integrated verification](docs/evidence/integrated-wave.md)

Implemented operations include account/role/status management, borrower profile saving,
Draft creation/editing/cancellation, and same-connection submission preparation/finish.
The administrator console provides independent sign-in sessions, role and permission
management, membership changes, and audited/versioned workflow Enable/Disable controls.
Request procedures resolve required permissions and allowed transitions from tables.
Business changes and required success audits commit atomically; failures are observed
separately after rollback, with local fallback when database evidence cannot be written.

The signed-in lending API can post a repayment on an owned active loan, return its
receipt and allocate principal. The final allocation settles the loan. Administrators
and Auditors can open all four daily dashboard drill-downs. Dedicated SQL readers
can inspect permitted historical fields and reconstruct the covered state at a UTC instant.
[Repayment evidence](docs/evidence/repayment-posting.md) · [Dashboard evidence](docs/evidence/dashboard-financial-drilldowns.md) · [History evidence](docs/evidence/temporal-history.md)

Review, funding, activation, cancellation and expiry now use controlled operations.
The [credit workflow guide](docs/Credit_Workflow.md) covers setup and the live test.
The [borrower workspace](docs/Borrower_Intake.md) supports profile, draft and submission forms
with automatic assessment. The [review queue](docs/Review_Queue.md) covers administrative
review and decisions. The [lender marketplace](docs/Lender_Marketplace.md) supports
funding and scoped commitment history. [Borrower repayment](docs/Borrower_Repayment.md)
shows allocations, receipts and the current balance. The [Audit Trail](docs/Audit_Trail.md)
shows searchable changes and as-of detail. The [delinquency checks](docs/Delinquency.md)
run daily and on demand. Repayment also updates the condition. The [oversight notes screen](docs/Oversight_Notes.md)
lets Administrators append dated notes and corrections to requests or loans. Auditors can read note history.
Release verification remains open.
[Completion plan](docs/Final_Completion_Plan.md)

## Validation

Run the [exact-tag and browser rehearsal](docs/Operational_Reports.md#release-rehearsal)
and [installed model comparison](docs/ERD.md#verify-the-executable-model) from
the repository root. For local design and helper checks, first verify that your
Python can run the `hashlib.scrypt` call used for password hashing.

```bash
PYTHON_BIN=${PYTHON_BIN:-python3}
"$PYTHON_BIN" -c 'import hashlib, sys; hashlib.scrypt(b"validation", salt=b"check", n=16384, r=8, p=1); print(sys.executable, "scrypt OK")'
```

If the check fails, set `PYTHON_BIN` to the path of an OpenSSL-backed Python 3,
then rerun the check. Use that interpreter for the suites below.

```bash
"$PYTHON_BIN" -m unittest discover -s tests/entitlements -v
"$PYTHON_BIN" docs/diagrams/tools/validate_erd.py
```

- **Python unit tests.** All nine console helper tests passed at the published acceptance revision. The identity and service suites exercise the delegated path against MySQL.
- **Design validator.** A passing run includes 57 targeted
  audit-contract cases. It checks the original 15-entity lending model, fixture and
  reference calculations, and diagram export consistency. Its count reflects
  artifact checks. Executable database behavior is covered by the integration suite.

For integration, locate both the MySQL server and client binaries. The runner
resolves both from `PATH` by default.

```bash
command -v mysqld
command -v mysql
```

If either binary is missing from `PATH`, find the installation's `bin` directory
and set `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` to the full executable paths. Install a
MySQL distribution with both binaries if either is absent. Replace the example
paths with your installation paths if you need the overrides, then check the
versions and run integration.

```bash
# Set these two variables only if you need to override PATH lookup.
# export MYSQLD_BIN=/path/to/mysql/bin/mysqld
# export MYSQL_CLIENT_BIN=/path/to/mysql/bin/mysql
"${MYSQLD_BIN:-mysqld}" --version
"${MYSQL_CLIENT_BIN:-mysql}" --version
"$PYTHON_BIN" tests/entitlements/integration.py
```

The runner starts a disposable MySQL server with a temporary data directory and
a loopback port. It uses historical SQL from Git commits `1deed92` and `189ed0f`
for the upgrade check, so run it from a checkout that includes those commits.
`ALL EXPANDED INTEGRATION CHECKS PASSED` confirms the full run, including 45 midterm
and 87 early-workflow checks, entitlement and workflow SQL, migration preservation,
runtime privileges, authenticated HTTP, concurrent policy edits and observability.
The combined settlement and report check runs with the reporting dependencies using `"$PYTHON_BIN" tests/reporting/repayment_flow.py` in the evaluator environment.

The expanded suite previously passed on **MySQL 26.7.0**. Milestones records the
**MySQL 8.4.6** results for an earlier implementation. A run that
stops with `Set MYSQLD_BIN and MYSQL_CLIENT_BIN to installed MySQL binaries` still
needs both executables before the SQL and HTTP checks can begin.

## Evaluator build

From a checkout containing the selected tag, prepare the private local MySQL instance
and Python environment in the [evaluator guide](docs/Evaluator_Build.md). Then run:

```sh
bash build/evaluate_release.sh "$RELEASE_TAG" "$EVALUATOR_HOME/run" "$RELEASE_SHA"
```

The output records the resolved commit, input hashes, ODS census, warehouse facts,
publication and scoped reader checks. See the [scratch-tag run](docs/evidence/integrated-wave.md).

## Development and historical midterm builds

Use a privately saved MySQL login path; never put passwords in source or commands.
The small local setup scripts use `/usr/local/mysql/bin/mysql` and login path `cs437`.
For a new empty development database:

```bash
bash build/setup_local.sh
bash build/build_database.sh
```

Setup refuses an existing database. Do not rebuild existing development data.
[manifest.txt](database/manifest.txt) lists the SQL order; the main schema is followed
by functions, permission/workflow definitions, routines, triggers and reference seeds.
The fictional financial fixture is optional and restricted to dedicated demo/test DBs.

### Quarterly reporting

The [service runbook](docs/Service_Deployment.md) covers the final three-process
configuration and HTTP refresh. The commands below support the offline evaluator
and existing SQL demos.

From the repository root, install the loader in a Python 3.12 virtual environment.
Keep the warehouse file in a private directory and reuse its absolute path on every run.

```sh
python3.12 -m venv /tmp/quarterly-venv
/tmp/quarterly-venv/bin/python -m pip install -r reporting/requirements.txt
```

The ODS manifest installs the capture triggers and two projection views in
`micro_lending_dev`. Set `ENTITLEMENTS_DATABASE=micro_lending_dev` for both the
dashboard and loader to use this clean build, and point both connections at the
same MySQL server. For the dashboard gateway, apply the [console grants](database/entitlements_console_grants.sql)
with the ODS name changed to `micro_lending_dev`. Both programs otherwise default
to `micro_lending_midterm_demo`. To use an existing dashboard ODS, install
`database/02_programmability/013_quarterly_source.sql` once in that database before
the first load. Use its name in the three extractor grants. The first snapshot
includes rows that predate capture.

As the local MySQL installer, create the reporting database once, provision
the four dedicated local accounts, then apply the grants. MySQL 8 can provision
each new account with `CREATE USER 'account_name'@'localhost' IDENTIFIED BY RANDOM PASSWORD`
in a private session. Save its generated password privately. The grant script names
the extractor, publisher, Administrator reader and Auditor reader accounts.

```sh
mysql --login-path=cs437 < database/quarterly_reporting.sql
# Provision quarterly_extract, quarterly_publish, quarterly_admin and quarterly_auditor here.
mysql --login-path=cs437 < database/quarterly_grants.sql
```

For an intraday refresh, supply the local server's socket path in `MYSQL_UNIX_SOCKET`
and the two service passwords in `ODS_PASSWORD` and `REPORT_PASSWORD` through your
private environment. Set `WAREHOUSE_PATH` to the absolute path of the file you want
the first run to create. The same command initializes, refreshes or resumes the warehouse.

```sh
export ENTITLEMENTS_DATABASE=micro_lending_dev ODS_USER=quarterly_extract REPORT_USER=quarterly_publish
/tmp/quarterly-venv/bin/python reporting/load_quarterly.py \
  --warehouse "$WAREHOUSE_PATH" --quarters 2026-Q1 2026-Q2 2026-Q3 2026-Q4
```

To query the published batch as an entitled reader, use that reader's own login. Amounts are
simulated principal in integer cents.

```sh
mysql --socket="$MYSQL_UNIX_SOCKET" -u quarterly_auditor -p micro_lending_reporting \
  -e 'SELECT quarter, activated_count, funded_principal_cents, repaid_principal_cents, batch_id, source_cutoff FROM PublishedQuarterly ORDER BY quarter'
```

The [technical design](docs/Technical_Design_Document.md#83-quarterly-extraction-and-publication)
explains the source boundary and retry behavior. The [quarterly test instructions](tests/reporting/README.md)
build all three stores in a disposable directory.

### Midterm demonstration

For a fresh dedicated presentation database:

```bash
bash build/demo_midterm.sh
```

This refuses an existing `micro_lending_midterm_demo`, builds it, loads the 343-row
historical fixture, runs 45 midterm assertions and demonstrates GRANT/REVOKE. It leaves
the demo database for inspection and never resets development. MYSQL_BIN and
MYSQL_LOGIN_PATH can select another client/private connection for this command.
Fixture protected fields are placeholders and its password markers cannot sign in.

For a narrated Workbench demonstration, use [the numbered SQL walkthrough](tests/sql/midterm_walkthrough.sql)
and [its speaking guide](docs/Midterm_Demo_Guide.md). Run the intentional error blocks
individually. Commands create fresh fictional requests rather than resetting prior runs.
The [workflow guide](docs/Table_Driven_Workflows.md#demonstrate-table-driven-behavior)
explains how to disable an action through stored policy and show that it is rejected.

## Existing databases and administration console

For an existing database at **189ed0f**, back up and stop callers before the one-time
`bash build/upgrade_request_workflow.sh` migration. It preserves business/history rows;
DDL is not atomic, so inspect a partial failure before retrying. Earlier upgrade scripts
are pinned to their historical target commits and must be used in the documented order.
For a requests-only dashboard at `8fb8b54`, stop application and ETL writers, drain
transactions and take a restorable backup before running the one-time upgrade.
It accepts that baseline with or without the original quarterly journal and preserves
existing revision counters, financial rows and journal IDs. Existing DuckDB and reporting
stores can continue using their existing schemas. The following command targets the ODS
selected by `MYSQL_DATABASE` and the private `MYSQL_LOGIN_PATH`.

```sh
bash build/upgrade_final_wave.sh
```

If a DDL step fails, keep writers stopped. Inspect the printed path and MySQL error,
restore the pre-upgrade backup into a fresh target, and apply the approved upgrade there.
Reapply the [console grants](database/entitlements_console_grants.sql), [repayment grant](database/repayment_grants.sql)
and [named history-reader grants](database/temporal_reader_grants.sql) using the intended schema,
accounts and actual reader IDs. When installing quarterly reporting for the first time,
also follow the quarterly setup above. Older pre-dashboard databases need their documented
historical migration sequence to reach the requests-only baseline first.

Follow [private provisioning and runtime setup](docs/Entitlements.md#run-upgrade-and-test)
to create a fictional administrator password and a narrowly privileged database account.
Start `python3 app/admin_console.py` and open `http://127.0.0.1:8765`. Set MYSQL_BIN,
MYSQL_LOGIN_PATH, ENTITLEMENTS_DATABASE and ENTITLEMENTS_LOG_DIR as needed. The console
binds loopback; HTTPS/public deployment requires the documented deployment review.

Open **Daily lending dashboard** from the console or go directly to `/dashboard`.
Both Administrator and Auditor can sign in there. To provision an existing active
Auditor's initial password using the setup login, run
`python3 app/provision_admin.py USER_ID --role Auditor`. Select a UTC day and click
**Requests submitted** to see its contributing requests. [Dashboard verification](docs/evidence/dashboard-screen.md)

Logging/metrics/traces and the proposed Critical/High/Warning alert hierarchy are
specified in [ops/README.md](ops/README.md) and [alerts.json](ops/alerts.json).
Alert delivery is local. The [post-interview review](docs/Post_Interview_Audit.md)
retains historical findings, resolutions and the proposed durable worker design.

## Diagram and source organization

| Editable source | Exports |
| --- | --- |
| [Micro_Lending_ERD.drawio](docs/diagrams/Micro_Lending_ERD.drawio) | Three baseline SVGs and six [physical schema SVGs](docs/Executable_Data_Model.md) for the ODS, warehouse and publication |
| [Application_Design.drawio](docs/diagrams/Application_Design.drawio) | Proposed full-system flow and wireframes |
| [Entitlements.drawio](docs/diagrams/Entitlements.drawio) | [Entitlement extension](docs/diagrams/06-entitlements.svg) |
| [Request_Workflow.drawio](docs/diagrams/Request_Workflow.drawio) | [Workflow extension](docs/diagrams/07-request-workflow.svg) |

The initial reviewed design package was imported from the team repository at
[39c00d7](https://github.com/anuvikdas/CS-437-Database-Systems-Implementation/commit/39c00d7558166178393ce3d549aabb4e3f17b724).
Tyler wrote the initial FRD/TDD drafts; both partners revised the October 19 deliverable.
Later responsibility follows the commit history, as detailed in response Q22.
The [service deployment](docs/Service_Deployment.md) implements the instructor’s
independent process lifecycle and API boundaries.
