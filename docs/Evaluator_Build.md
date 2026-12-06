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

   For a review bundle or a published commit without a release tag, use a private
   local tag in your clean clone. Check the full SHA against the handback first.

   ```bash
   RELEASE_SHA=$(git rev-parse HEAD)
   RELEASE_TAG=scratch-evaluator-$(git rev-parse --short=12 HEAD)
   git tag "$RELEASE_TAG" "$RELEASE_SHA"
   ```

2. Prepare a private Python environment and install the pinned direct dependencies from that checkout. The verified native toolchain was Bash, Git, tar, Python 3.12.11, MySQL Community client/server 8.0.46, DuckDB 1.4.3 and PyMySQL 1.1.2. The runner requires Python 3.12 or newer and an Oracle MySQL 8 client/server. Use the verified toolchain when reproducing the recorded run.

   ```bash
   EVALUATOR_HOME=$(mktemp -d /tmp/cs437-evaluator.XXXXXX)
   python3.12 -m venv "$EVALUATOR_HOME/venv"
   export PYTHON_BIN="$EVALUATOR_HOME/venv/bin/python"
   "$PYTHON_BIN" -m pip install -r reporting/requirements.txt -r tests/assessment/requirements.txt
   ```

3. Start a fresh MySQL 8 instance with a local Unix socket. Save the installer connection in a private login path using `mysql_config_editor`. The installer needs to inspect the MySQL account catalogue, create schemas/objects and grants, provision the tagged release accounts, and read/write setup and validation data. A dedicated local installer such as the root user of the disposable server has these privileges. The evaluator loader connects to MySQL through the same socket.

   For an unpacked MySQL distribution, the following starts an isolated instance under the current non-root OS user. Set `MYSQL_BASE` to its absolute installation directory. This example uses a passwordless bootstrap root restricted to a socket in the private directory and disables TCP and MySQL X Protocol. For a dedicated instance that already requires an installer password, save it with `mysql_config_editor set --password` so it is prompted privately.

   ```bash
   MYSQL_BASE=/absolute/path/to/mysql
   export MYSQL_BIN="$MYSQL_BASE/bin/mysql"
   export MYSQL_UNIX_SOCKET="$EVALUATOR_HOME/mysql.sock"
   export MYSQL_LOGIN_PATH="cs437_eval_$$"
   export MYSQL_TEST_LOGIN_FILE="$EVALUATOR_HOME/installer.login"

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
| `build.log` | UTC starts and finishes, sanitized diagnostics and the launcher exit status. The log begins when an output directory has been reserved, including for tag failures. |
| `build-audit.jsonl` | Append-only events from the archived installer. Each event has a build ID and UTC time. Compare numbered stage starts and results to identify where a run stopped. |
| `source-register.json` | Tag/commit/tree and launcher HEAD, canonical manifest paths, effective ODS order including the optional seed, and source hashes. |
| `build-record.json` | Outcome, build ID, component versions, numbered steps, fixture and ODS counts, repayment lookup plan, and verified quarterly values, batch and cutoff. |
| `object-versions.json` | SHA-256 for each installed MySQL table, view, routine, trigger or event and each DuckDB table, view, index or sequence. |
| `warehouse.duckdb` | Persisted warehouse used by the loader and analytics verification. |
| `private-service-credentials.json` | Generated local account passwords. Keep this file private and out of version control and shared evidence. |
| `private-delegation-keys.json` | Signing keys for the local gateways. Configure the matching keys only in the private Lending environment and operator client. |

The installer can query `build_admin.BuildRun`, `BuildStep`, `StoreVersion` and `BuildObjectVersion`. Join object versions to a passed build run to see verified definitions.

```sql
SELECT r.RequestedTag, r.ResolvedCommit, v.StoreName, v.ObjectKind, v.ObjectName,
       HEX(v.PriorSHA256) AS before_sha256, HEX(v.DefinitionSHA256) AS after_sha256
FROM build_admin.BuildObjectVersion AS v JOIN build_admin.BuildRun AS r USING (BuildRunID)
WHERE r.Outcome = 'passed' AND v.ObjectName = 'sp_delegated_rq08_history'
ORDER BY v.ObservedAt;
```

Hashes include the server's SQL definition and creation attributes. MySQL table
hashes include columns, indexes and constraints. The next `AUTO_INCREMENT` value
and trigger creation timestamp are excluded so inserting rows or rebuilding a
trigger does not alter its definition evidence. Compare hashes on the same MySQL
and DuckDB versions and use the same installer account for matching MySQL definers. The registry stores definitions by hash and contains no
business rows. Existing grant verification uses separate evidence.

For a direct check as the reporting Auditor, get that account’s generated password from the private credentials file and enter it at the prompt.

```bash
"$MYSQL_BIN" --no-defaults --protocol=SOCKET --socket="$MYSQL_UNIX_SOCKET" \
  --user=quarterly_auditor --password micro_lending_reporting \
  -e 'SELECT quarter, activated_count, funded_principal_cents, repaid_principal_cents, batch_id, source_cutoff FROM PublishedQuarterly ORDER BY quarter'
```

The current fiction has zero values in 2026-Q1 and Q2. Q3 has two activations, 150000 funded cents and 30000 repaid cents. Q4 has 45000 repaid cents and zero activations or funded cents. The release smoke compares both readers’ rows and publication stamps with DuckDB and the hand-calculated fixture. The fictional users start with placeholder password hashes. The [partner run sheet](Partner_Rehearsal.md) covers local sign-in provisioning for the manual rehearsal. Follow the [service runbook](Service_Deployment.md) to apply the evaluator credentials to the three processes.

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
4. Apply [reporting DDL](../database/quarterly_reporting.sql), provision the selected local accounts, then execute [console grants](../database/entitlements_console_grants.sql) and [quarterly grants](../database/quarterly_grants.sql). The evaluator substitutes its ODS name for `micro_lending_dev` in the quarterly grants. The console grants already name the demo schema. The integrated evaluator applies the tagged Lending, credit, review, marketplace, borrower intake and worker grants. It also applies the [posting grant](../database/repayment_grants.sql) and [bound history-reader grants](../database/temporal_reader_grants.sql) to the seeded ODS.
5. Run the final manifest SQL validation and the ODS fixture/key lookup checks. Run [the quarterly loader](../reporting/load_quarterly.py) for 2026-Q1 through Q4 with the dedicated extractor and publisher. Verify the persisted DuckDB facts and publication against both MySQL readers, confirm selected base-table denials, then stamp the three verified stores.

| Account at localhost | Grant scope |
| --- | --- |
| `console_operator` | Tagged console grant file. Uses scoped routines for authentication, the signed policy matrix, workflow metadata, configuration, failure observation and dashboard/report reads. |
| `repay_gateway` | EXECUTE on signed repayment and delegation entry points. |
| `ta_admin`, `ta_auditor` | Bound to fictional users 5 and 6. EXECUTE on the two protected temporal readers. |
| `quarterly_extract` | SELECT on ODS `QuarterlyActivation`, `QuarterlyRepayment` and `QuarterlyChange`. |
| `quarterly_publish` | SELECT, INSERT and DELETE on `QuarterlyTotals`. SELECT on `QuarterlyPublication` and UPDATE on its `batch_id` and `source_cutoff` columns. |
| `quarterly_admin`, `quarterly_auditor` | SELECT on `PublishedQuarterly` only. |

## Verify a populated upgrade

Take an offline backup of the December 5 evaluator handback at
`c966c71c7216553e0d2cf028de0af9ee140c5454` and stop the writers. Use the
installer login path for that instance and keep its original warehouse path.
Build the selected successor on a separate fresh instance to obtain its verified
`object-versions.json`. Switch the checkout to that clean successor commit and
run the upgrade against the populated server.

```bash
"$PYTHON_BIN" build/upgrade_versioned.py "$RELEASE_TAG" "$RELEASE_SHA" \
  /absolute/predecessor/warehouse.duckdb /absolute/clean/object-versions.json \
  /absolute/new-upgrade-output
```

The runner checks the predecessor build record and warehouse identity before
applying the migration. It verifies the installed successor with the clean
snapshot and the original DuckDB file hash. Matching definitions receive a
version stamp in the corresponding build run. A missing prior hash identifies
an addition, a missing new hash identifies a retired object, and two different
hashes identify a replacement. A failed or interrupted upgrade requires
inspection and backup recovery before retry. The output shows the completed
stage and any definition differences without exposing their SQL text.

## Diagnose and recover

Use the last `FAIL` entry in `build.log`. File and manifest errors identify the missing tagged input or invalid order. SQL errors give the stage, MySQL error code, SQLSTATE and script line when the client supplies them. Reports omit raw SQL, query output and credentials.

MySQL may commit individual DDL statements before a script fails. A failed stage records the observed outcome for the script, and an unmatched `stage-started` event means the result is unknown. The installer synchronizes that event to the local journal before executing the stage. An interrupt or termination request refreshes the file and registry results when those stores are available. After a hard kill, look for the last journal event and a possibly unfinished registry row. Compare the live schema against the source and keep the private failed instance for inspection. Use a fresh instance and output directory for another evaluator build, or restore a backup before retrying a populated migration.

The journal covers the supported tagged evaluator. Rejected requests that specify no writable new output directory appear on the console. Results from earlier versions may have only `build.log`. Arbitrary SQL run independently as the database owner requires separate administrative evidence.

The independently verified historical in-place upgrade starts at ODS commit `189ed0f95dbf34f34d392f87e8ee2d9c33192bf4` and ends at `b00bbe1547e28e2b39ef41dcede146b47cfd2b35`. Use the runner from the target revision against the backed-up baseline with callers stopped. Its order follows [the historical upgrade script](../build/upgrade_request_workflow.sh).

1. `database/migrations/030_request_workflow.sql`
2. `database/02_programmability/025_entitlements.sql`
3. `database/02_programmability/026_request_workflow.sql`
4. `database/04_seed/016_request_workflow.sql`
5. `database/02_programmability/030_procedures.sql`
6. `database/02_programmability/031_draft_cancellation.sql`

Reapply the target revision’s approved runtime grants after routine replacement. With a partial DDL failure, preserve the failed schema for diagnosis and restore the pre-migration backup to a fresh target before retrying the approved migration. The tested history increment has neither a warehouse nor a reporting schema. The integrated candidate harness also verifies the populated report upgrade and preservation of the warehouse and published data. [Scratch migration and recovery evidence](evidence/evaluator-build.md)

## Run the Track D release checks

This suite uses a scratch Git clone and a fresh MySQL server with no TCP listener. It requires the local history with the three commits named in the evidence, plus `mysqld`, `mysql`, `mysql_config_editor` and `mysqldump`. The binaries are expected in the same MySQL `bin` directory. On an environment where sandboxing prevents native MySQL initialization, run the harness in an environment that can start the socket-only instance.

```bash
export MYSQLD_BIN=/absolute/path/to/mysql/bin/mysqld
export MYSQL_CLIENT_BIN=/absolute/path/to/mysql/bin/mysql
"$PYTHON_BIN" tests/release/check_release.py
```

The suite pins a pre-integration baseline for its negative cases. For a handoff or submission rehearsal, run the evaluator against the actual candidate tag as a separate check. [Executed coverage and integration gaps](evidence/evaluator-build.md)

Rehearse the exact tagged candidate with the commands in the [operational reports guide](Operational_Reports.md#release-rehearsal).


## Run the complete acceptance suite

Use the Python environment above, a full Git history, and a private local tag pointing
at the revision you intend to test. Several suites launch Node by name. Put Node
on PATH, install Playwright in the evaluator directory and select a browser.

```bash
export MYSQLD_BIN="$MYSQL_BASE/bin/mysqld" MYSQL_CLIENT_BIN="$MYSQL_BASE/bin/mysql"
export NODE_BIN=$(command -v node)
npm install --prefix "$EVALUATOR_HOME/browser" playwright@1.62.1
export NODE_PATH="$EVALUATOR_HOME/browser/node_modules"
# Supply the absolute path to the installed Chrome or Chromium executable.
export CHROMIUM_BIN=/path/to/chrome
"$PYTHON_BIN" tests/release/verify_acceptance.py "$RELEASE_TAG" "$RELEASE_SHA" "$EVALUATOR_HOME/acceptance" --jobs 3
```

The output directory must be new. Check `run.json` for each command and exit
code. The release harness creates independent test fixtures. Use the partner
rehearsal to verify the actual evaluator seed and its generated credentials.
