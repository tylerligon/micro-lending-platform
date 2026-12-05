# Micro-Lending Platform

CS 437 Database Systems Implementation · Tyler Ligon and Anuvik Das

A classroom lending database with fictional money, controlled SQL operations, an
administrator console, configurable entitlements, table-driven request workflows,
and local observability.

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

The installed ODS has **33 base tables, 287 columns, 34 foreign keys, 67 CHECKs,
48 procedures, four functions, eight views and 53 triggers**. It includes eight
typed history mirrors. The original design validator covers 15 lending entities.
The separate warehouse uses DuckDB. A second MySQL schema serves the quarterly report.
[Integrated verification](docs/evidence/integrated-wave.md)

Implemented operations include account/role/status management, borrower profile saving,
Draft creation/editing/cancellation, and same-connection submission preparation/finish.
The administrator console provides independent sign-in sessions, role and permission
management, membership changes, and audited/versioned workflow Enable/Disable controls.
Request procedures resolve required permissions and allowed transitions from tables.
Business changes and required success audits commit atomically; failures are observed
separately after rollback, with local fallback when database evidence cannot be written.

An execute-only gateway can post a repayment on an owned active loan, return its
receipt and allocate principal. The final allocation settles the loan. Administrators
and Auditors can open all four daily dashboard drill-downs. Dedicated SQL readers
can inspect permitted historical fields and reconstruct the covered state at a UTC instant.
[Repayment evidence](docs/evidence/repayment-posting.md) · [Dashboard evidence](docs/evidence/dashboard-financial-drilldowns.md) · [History evidence](docs/evidence/temporal-history.md)

Remaining work includes Tyler’s automatic assessment, review, funding and activation,
expiry, the borrower repayment screen, scheduled and on-demand delinquency, the
Audit Trail screen, database-verifiable human delegation and production encryption coordination.
[Completion plan](docs/Final_Completion_Plan.md)

## Validation

Run these commands from the repository root. Check that your Python can run
the `hashlib.scrypt` call used for password hashing.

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

- **Python unit tests.** `Ran 9 tests` followed by `OK` verifies console helpers,
  including password hashing, sessions, input handling, retry logic and telemetry.
  These tests run without MySQL.
- **Design validator.** `PASS: 5030 design assertions` includes 57 targeted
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
The combined settlement and report check runs with the reporting dependencies using `python3 tests/reporting/repayment_flow.py`.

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

## Fresh build and demonstration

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

### Review, funding, repayment and Audit Trail

The local console links to `/lending`, `/borrower/repayments`, `/audit`, and the daily dashboard.
Install the [application dependencies](app/requirements.txt) in the Python environment that runs the console.
Use the same built ODS for all four pages.

- Apply the scoped [console grants](database/entitlements_console_grants.sql), [lending grants](database/lending_grants.sql), [repayment-form grants](database/repayment_form_grants.sql), [delegation grants](database/delegated_identity_grants.sql), and [named history-reader grants](database/temporal_reader_grants.sql). Use the actual ODS schema in each file and bind the actual readers before starting the console.
- Put the local lending gateway’s user, password, socket and database in a private `[client]` option file and point `LENDING_MYSQL_CNF` at it. Supply the request-envelope key and key ID to the application with `LENDING_KEY_HEX` and `LENDING_KEY_ID`. With `LENDING_WORKER_MYSQL_CNF` pointing to the separate worker configuration, `python app/lending.py expire-due --limit 100` processes a batch of due requests.
- Provision the separate signing key and dedicated repayment identity using the [delegation setup](docs/evidence/delegated-identity.md#installation). Register the named audit reader login paths as described in the [Audit Trail setup](docs/evidence/audit-trail.md#installation).

For a populated `f2b85ac` or pre-operations December 2 ODS, select the target with `MYSQL_DATABASE`, `MYSQL_LOGIN_PATH`, and `MYSQL_BIN`. Take a backup and stop callers before running `bash build/upgrade_assessment_adjacent.sh`. The upgrade preserves temporal history and named reader privileges. Apply the operational grants and scheduler below before restarting the application. [Offline upgrade](build/upgrade_assessment_adjacent.sh)

The integration run starts review with a fictional completed assessment and request-bound encrypted inputs.
Tyler’s automated assessment and the production source of those frozen inputs remain the upstream handoff.
The historical evaluator sample uses placeholder ciphertext. See the [executed integration and regression commands](docs/evidence/assessment-adjacent.md).

### Installments, oversight notes and operational reports

The console links to `/loan-delinquency`, `/oversight/notes` and `/operational-reports`. The loan worklist and detail enforce current ownership or lender participation where applicable. Administrators can evaluate a loan or append a note and same-target correction. Administrators and Auditors can open the monthly repayment report and review queue. Private review inputs require the Administrator's current review permission.

- Apply the [delinquency grants](database/delinquency_grants.sql) and [operational report grants](database/operational_report_grants.sql) to the existing lending gateway, and the [notes grants](database/oversight_notes_grants.sql) to the existing console account. Use the actual ODS schema in each file.
- Provision the dedicated `delinquency_worker@localhost` account named in the delinquency grants. An authorized MySQL operator applies [the UTC event](database/delinquency_schedule.sql) to the built ODS and checks that `@@GLOBAL.event_scheduler` is `ON`. The event starts a sweep every 15 minutes. Each sweep processes Active loans whose observation predates the current UTC calendar day. The evaluator provisions the worker and installs the event after validating its baseline fixture.

See the [operational integration results](docs/evidence/operational-integration.md) for the tested browser paths, scheduler and upgrade.

### Quarterly reporting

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
  --warehouse "$WAREHOUSE_PATH" --quarters 2026-Q1 2026-Q2 2026-Q3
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
| [Micro_Lending_ERD.drawio](docs/diagrams/Micro_Lending_ERD.drawio) | Original conceptual, accounts/funding and repayments/oversight SVGs described in the ERD guide |
| [Application_Design.drawio](docs/diagrams/Application_Design.drawio) | Proposed full-system flow and wireframes |
| [Entitlements.drawio](docs/diagrams/Entitlements.drawio) | [Entitlement extension](docs/diagrams/06-entitlements.svg) |
| [Request_Workflow.drawio](docs/diagrams/Request_Workflow.drawio) | [Workflow extension](docs/diagrams/07-request-workflow.svg) |

The initial reviewed design package was imported from the team repository at
[39c00d7](https://github.com/anuvikdas/CS-437-Database-Systems-Implementation/commit/39c00d7558166178393ce3d549aabb4e3f17b724).
Tyler wrote the initial FRD/TDD drafts; both partners revised the October 19 deliverable.
Later responsibility follows the commit history, as detailed in response Q22.
The professor's decision on modular services versus separately deployable microservices
remains open; configurable tables alone do not establish that architecture requirement.
