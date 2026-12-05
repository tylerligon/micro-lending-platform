# Evaluator build from an exact release tag

Use the repository and release tag supplied with the submission. The evaluator creates a fictional ODS and reporting database in MySQL and a persistent DuckDB warehouse. Each run needs a dedicated MySQL instance and a new private output directory outside the checkout. The installer account is for setup. The application and reporting accounts receive separate grants.

## Set up a clean evaluator environment

1. From the README’s repository, fetch the supplied tag and switch to it. Keep the supplied full commit SHA to verify the tag. This example presumes a trusted clone and placeholder values for the release.

   ```bash
   RELEASE_TAG=vX.Y.Z
   RELEASE_SHA=full_commit_sha_from_the_submission
   git fetch origin "refs/tags/$RELEASE_TAG:refs/tags/$RELEASE_TAG"
   git switch --detach "refs/tags/$RELEASE_TAG"
   test "$(git rev-parse HEAD)" = "$RELEASE_SHA"
   ```

2. Prepare a private Python environment and install the pinned direct dependencies from that checkout. The verified native toolchain was Bash, Git, tar, Python 3.12.11, MySQL Community client/server 8.0.46, DuckDB 1.4.3 and PyMySQL 1.1.2. The runner requires Python 3.12 or newer and an Oracle MySQL 8 client/server. Use the verified toolchain when reproducing the recorded run.

   ```bash
   EVALUATOR_HOME=$(mktemp -d /tmp/cs437-evaluator.XXXXXX)
   python3.12 -m venv "$EVALUATOR_HOME/venv"
   export PYTHON_BIN="$EVALUATOR_HOME/venv/bin/python"
   "$PYTHON_BIN" -m pip install -r reporting/requirements.txt
   ```

3. Start a fresh MySQL 8 instance with a local Unix socket. Save the installer connection in a private login path using `mysql_config_editor`. The installer needs to inspect the MySQL account catalogue, create schemas/objects and grants, provision its local service accounts, and read/write setup and validation data. A dedicated local installer such as the root user of the disposable server has these privileges. The warehouse uses the same socket.

   For an unpacked MySQL distribution, the following starts an isolated instance under the current non-root OS user. Set `MYSQL_BASE` to its absolute installation directory. This example uses a passwordless bootstrap root restricted to a socket in the private directory and disables TCP and MySQL X Protocol. For a dedicated instance that already requires an installer password, save it with `mysql_config_editor set --password` so it is prompted privately.

   ```bash
   MYSQL_BASE=/absolute/path/to/mysql
   export MYSQL_BIN="$MYSQL_BASE/bin/mysql"
   export MYSQL_UNIX_SOCKET="$EVALUATOR_HOME/mysql.sock"
   export MYSQL_LOGIN_PATH="cs437_eval_$$"

   "$MYSQL_BASE/bin/mysqld" --no-defaults --initialize-insecure \
     --basedir="$MYSQL_BASE" --datadir="$EVALUATOR_HOME/data" \
     --log-error="$EVALUATOR_HOME/mysql-initialize.log"
   "$MYSQL_BASE/bin/mysqld" --no-defaults --basedir="$MYSQL_BASE" \
     --datadir="$EVALUATOR_HOME/data" --socket="$MYSQL_UNIX_SOCKET" \
     --skip-networking --mysqlx=0 --log-error="$EVALUATOR_HOME/mysql-server.log" &
   EVALUATOR_MYSQL_PID=$!

   "$MYSQL_BASE/bin/mysql_config_editor" set --login-path="$MYSQL_LOGIN_PATH" \
     --user=root --socket="$MYSQL_UNIX_SOCKET"
   "$MYSQL_BIN" --no-defaults --login-path="$MYSQL_LOGIN_PATH" \
     --protocol=SOCKET --socket="$MYSQL_UNIX_SOCKET" -e 'SELECT VERSION();'
   ```

   If the last command runs before the server is ready, repeat it after MySQL reports `ready for connections` in the private server log. The fictional fixture uses dates through October 2026. The server clock must be past those dates for its warehouse cutoff to include them.

## Build and check the result

From the checkout, run the evaluator with the tag, a new output directory, and the full SHA supplied with the release.

```bash
bash build/evaluate_release.sh "$RELEASE_TAG" "$EVALUATOR_HOME/run" "$RELEASE_SHA"
```

The entry point resolves the exact `refs/tags/…` ref, peels annotated tags to a commit, checks the supplied SHA, and runs the committed driver from an archived tree. The source register gives the tag object, resolved commit, root tree, launcher checkout HEAD, and Git blob/SHA-256 for each build input. Dirty or untracked checkout files cannot supply SQL, validation or loader inputs. The shell launcher starts in the current checkout, so use the checked-out release launcher as shown above.

A successful run ends with `BUILD PASSED`. The private output contains these files.

| File | Evidence |
| --- | --- |
| `build.log` | UTC starts and finishes, ordered step outcomes and sanitized diagnostics. It is present after an output directory has been reserved, including for tag failures. |
| `source-register.json` | Tag/commit/tree and launcher HEAD, canonical manifest paths, effective ODS order including the optional seed, and source hashes. |
| `build-record.json` | Outcome, build ID, component versions, numbered steps, fixture and ODS counts, repayment lookup plan, and verified quarterly values, batch and cutoff. |
| `warehouse.duckdb` | Persisted warehouse used by the loader and analytics verification. |
| `private-service-credentials.json` | Generated local account passwords. Keep this file private and out of version control and shared evidence. |

The installer can also query `build_admin.BuildRun`, `build_admin.BuildStep` and `build_admin.StoreVersion`. The first two retain the run and step evidence after the registry is available. The version register receives one row per verified store only after validation. The operational schema is separate from the lending data. If the server becomes unavailable, use the file record to identify the stopped stage.

For a direct check as the reporting Auditor, get that account’s generated password from the private credentials file and enter it at the prompt.

```bash
"$MYSQL_BIN" --no-defaults --protocol=SOCKET --socket="$MYSQL_UNIX_SOCKET" \
  --user=quarterly_auditor --password micro_lending_reporting \
  -e 'SELECT quarter, activated_count, funded_principal_cents, repaid_principal_cents, batch_id, source_cutoff FROM PublishedQuarterly ORDER BY quarter'
```

The current fiction has zero values in 2026-Q1 and Q2. Q3 has two activations, 150000 funded cents and 30000 repaid cents. Q4 has 45000 repaid cents and zero activations or funded cents. The release smoke compares both readers’ rows and publication stamps with DuckDB and the hand-calculated fixture. Application sign-in requires private provisioning because the fictional seed contains placeholder password hashes. See the README’s administration-console instructions if you want to provision one.

When finished with a server started for this exercise, shut it down through its private socket and remove the temporary login path. Keep the output directory if you still need the evidence.

```bash
"$MYSQL_BASE/bin/mysqladmin" --no-defaults --login-path="$MYSQL_LOGIN_PATH" \
  --protocol=SOCKET --socket="$MYSQL_UNIX_SOCKET" shutdown
wait "$EVALUATOR_MYSQL_PID"
"$MYSQL_BASE/bin/mysql_config_editor" remove --login-path="$MYSQL_LOGIN_PATH"
```

## Install order and grants

1. Verify Git inputs, tools, private configuration and server readiness. Refuse existing `micro_lending_midterm_demo`, `micro_lending_reporting`, `build_admin`, any selected release account at `localhost`, and any existing output directory. These checks precede schema writes.
2. Run [the canonical database creation SQL](../database/00_create_database.sql) with the ODS name set to `micro_lending_midterm_demo`. That name is permitted by the existing fictional seed guard. Create [the registry](../build/release_registry.sql) and run [the environment smoke](../tests/sql/environment.sql) against the ODS.
3. Execute the ODS install entries in [manifest order](../database/manifest.txt). Load [the guarded fictional seed](../database/04_seed/020_midterm_sample_data.sql) at the manifest’s commented fixture marker, after reference, permission and workflow reference data. For the older marker below the validation block, the evaluator loads it before that block. With the marker placed before temporal capture, existing fictional records are available for history baseline initialization. The regular development runner skips the commented fictional seed.
4. Apply [reporting DDL](../database/quarterly_reporting.sql), provision the local accounts required by the selected manifest, then execute the [console grants](../database/entitlements_console_grants.sql) and [quarterly grants](../database/quarterly_grants.sql). The current manifest also selects the [posting](../database/repayment_grants.sql), [history-reader](../database/temporal_reader_grants.sql), [lending](../database/lending_grants.sql), [repayment-form](../database/repayment_form_grants.sql), [delegation](../database/delegated_identity_grants.sql), [delinquency](../database/delinquency_grants.sql), [oversight notes](../database/oversight_notes_grants.sql) and [operational report grants](../database/operational_report_grants.sql). The evaluator records the tagged grant files in the source register. Configure local application keys and named reader login paths before running the application.
5. Run the final manifest SQL validation and the ODS fixture/key lookup checks. Run [the quarterly loader](../reporting/load_quarterly.py) for 2026-Q1 through Q4 with the dedicated extractor and publisher. Verify the persisted DuckDB facts and publication against both MySQL readers and confirm selected base-table denials. Install [the delinquency event](../database/delinquency_schedule.sql) after verifying the seeded data. With `event_scheduler=ON`, the worker refreshes overdue observations. Stamp the three verified stores.

| Account at localhost | Grant scope |
| --- | --- |
| `console_operator` | Reads Role, Permission, RolePermission and workflow metadata. Executes the listed scoped session, configuration, failure, dashboard and oversight note routines. |
| `repay_gateway` | EXECUTE on the owned-loan repayment procedure. |
| `lending_gateway` | EXECUTE on scoped lending, loan worklist, on-demand evaluation and operational report routines. |
| `delinquency_worker` | EXECUTE on the system sweep only. The scheduled event uses this account as its definer. |
| `ta_admin`, `ta_auditor` | Bound to fictional users 5 and 6. EXECUTE on the two protected temporal readers. |
| `quarterly_extract` | SELECT on ODS `QuarterlyActivation`, `QuarterlyRepayment` and `QuarterlyChange`. |
| `quarterly_publish` | SELECT, INSERT and DELETE on `QuarterlyTotals`. SELECT on `QuarterlyPublication` and UPDATE on its `batch_id` and `source_cutoff` columns. |
| `quarterly_admin`, `quarterly_auditor` | SELECT on `PublishedQuarterly` only. |

## Diagnose and recover

Use the last `FAIL` entry in `build.log`. File/manifest errors identify the missing tagged input or invalid order. For SQL errors, the log gives the stage, MySQL error code, SQLSTATE and script line when available. Runners avoid copying raw result/error messages, SQL statements or credentials into shareable evidence. Validation failures exit nonzero. If a failure occurs after DDL begins, keep the private targets for inspection and use a fresh instance and output directory for another build. The evaluator performs no automatic resets or in-place upgrades.

The independently verified historical in-place upgrade starts at ODS commit `189ed0f95dbf34f34d392f87e8ee2d9c33192bf4` and ends at `b00bbe1547e28e2b39ef41dcede146b47cfd2b35`. Use the runner from the target revision against the backed-up baseline with callers stopped. Its order follows [the historical upgrade script](../build/upgrade_request_workflow.sh).

1. `database/migrations/030_request_workflow.sql`
2. `database/02_programmability/025_entitlements.sql`
3. `database/02_programmability/026_request_workflow.sql`
4. `database/04_seed/016_request_workflow.sql`
5. `database/02_programmability/030_procedures.sql`
6. `database/02_programmability/031_draft_cancellation.sql`

Reapply the target revision’s approved runtime grants after routine replacement. With a partial DDL failure, preserve the failed schema for diagnosis and restore the pre-migration backup to a fresh target before retrying the approved migration. The tested history increment has neither a warehouse nor a reporting schema. Release-to-release migrations and version history for the integrated three-store release still need their own proof. [Scratch migration and recovery evidence](evidence/evaluator-build.md)

The [operational ODS upgrade](../build/upgrade_assessment_adjacent.sh) recognizes populated `f2b85ac` and pre-operations December 2 schemas. Follow the [console setup](../README.md#installments-oversight-notes-and-operational-reports) to apply task-specific grants and install the event after the upgrade. The [integration results](evidence/operational-integration.md) cover row preservation and browser checks.

## Run the Track D release checks

This suite uses a scratch Git clone and a fresh MySQL server with no TCP listener. It requires the local history with the three commits named in the evidence, plus `mysqld`, `mysql`, `mysql_config_editor` and `mysqldump`. The binaries are expected in the same MySQL `bin` directory. On an environment where sandboxing prevents native MySQL initialization, run the harness in an environment that can start the socket-only instance.

```bash
export MYSQLD_BIN=/absolute/path/to/mysql/bin/mysqld
export MYSQL_CLIENT_BIN=/absolute/path/to/mysql/bin/mysql
"$PYTHON_BIN" tests/release/check_release.py
```

The suite pins a pre-integration baseline for its negative cases. For a handoff or submission rehearsal, run the evaluator against the actual candidate tag as a separate check. [Executed coverage and integration gaps](evidence/evaluator-build.md)
