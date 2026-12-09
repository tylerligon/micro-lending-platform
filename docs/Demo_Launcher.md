# One-terminal demo launcher

`bash demo.sh` manages an isolated MySQL instance, Lending, Dashboard, Reporting
and the separate delinquency worker. Assessment recovery and funding expiry run
inside Lending as before. Web services remain independent processes. This is a
local classroom launcher, not a production supervisor.

## First build

Use Python 3.12 or newer and an installed **Oracle MySQL 8** distribution with
`mysqld`, `mysql` and `mysql_config_editor`. The launcher creates a virtual
environment and installs the selected tag's reporting and assessment dependencies;
the first build therefore needs package-network access. No browser-test dependencies
are installed and no acceptance suite is run by the launcher.

From the repository root, set these to actual local installations if they are
not already available on PATH:

```bash
export PYTHON_BIN=/absolute/path/to/python3.12
export MYSQL_BASE=/absolute/path/to/mysql-8
```

Alternatively select `MYSQL_BIN`, `MYSQLD_BIN` and `MYSQL_CONFIG_EDITOR_BIN`.
The fallback `/usr/local/mysql/bin` still must be MySQL 8. A newer incompatible
major version does not satisfy the existing evaluator's requirements.
The controller now checks client/server versions and a matching installation
before creating any demo state. An explicit invalid path is not silently replaced.
On Tyler's Mac the system link is 26.7.0; select the separate
`/private/tmp/mysql-8.0.46-macos15-arm64` installation explicitly, including any
per-binary overrides. Preserve a failed 26.7.0 data directory and build MySQL 8
into a new home; do not attempt an in-place downgrade.

Select an **existing exact local Git tag** from your rehearsed source. The
following values are placeholders, not a tag to copy literally:

```bash
bash demo.sh build YOUR_RELEASE_TAG --sha FULL_EXPECTED_COMMIT_SHA
bash demo.sh start
bash demo.sh status
```

Build uses the canonical `build/evaluate_release.sh` evaluator, its manifest,
empty-target protections, tagged source verification and evidence. It creates
the fictional MySQL ODS, DuckDB file, reporting schema, private service accounts
and initial quarterly publication. It then prompts privately for missing website
passwords for demo1 (Borrower), demo2 (Lender), demo5 (Administrator) and demo6
(Auditor). All four existing identities are checked before initial passwords
are written. Each account's password and redacted audit commit together.

The default demo directory is a repository-specific `cs437-demo-*` directory
under the operating system's temporary directory; `status` prints its location.
For a longer-lived demo, choose a short private absolute path **outside the
checkout** using `CS437_DEMO_HOME` before the first build:

```bash
export CS437_DEMO_HOME=/absolute/private/cs437-demo
bash demo.sh build YOUR_RELEASE_TAG --sha FULL_EXPECTED_COMMIT_SHA
```

Reuse the same variable in later terminals, or pass `--home /absolute/path`
**before** the command. Temporary directories can be removed by OS cleanup; they
are persistent across service stops, not guaranteed permanent backups. Keep the
path short enough for a Unix socket. Build refuses every existing target directory;
there is no drop or automatic rebuild of saved business data. Explicit restore
replaces the practice state with a named baseline and keeps a recovery copy.

The isolated server is socket-only, with its passwordless bootstrap root login
restricted to the private demo directory, matching the existing evaluator
runbook. Do not expose it over TCP or use it for real data. Runtime services use
the evaluator-generated restricted users, not root. Financial keys, tokens,
passwords and runtime connection files stay in the private demo directory;
never commit or share that directory. Password input is not logged.

## Daily controls

```bash
bash demo.sh start                  # Starts MySQL and all services in background
bash demo.sh status                 # Saved PIDs and HTTP health
bash demo.sh stop lending           # Leave other processes running for the demo
bash demo.sh start lending          # Reuses database, keys and passwords
bash demo.sh restart reporting      # Reuses the same DuckDB file
bash demo.sh stop dashboard
bash demo.sh start dashboard
bash demo.sh passwords              # Set only missing initial website passwords
bash demo.sh refresh                # HTTP intraday load and verified publication
bash demo.sh report                 # Read the published quarterly report
bash demo.sh logs lending --lines 60
bash demo.sh logs reporting
bash demo.sh logs mysql
bash demo.sh logs build
bash demo.sh stop                   # Stops workers, web services, then MySQL
bash demo.sh start                  # Resume the saved data
bash demo.sh restart                # Stop/start everything; no rebuild
```

## Save a baseline and reset after practice

After the initial build, finish setting all website passwords and prepare any
extra fictional accounts/data you want to keep for every rehearsal. Then save
the starting point **before** making practice transactions:

```bash
bash demo.sh passwords              # Skips passwords already set
bash demo.sh snapshot baseline      # Stops all writers and saves the baseline
bash demo.sh start                  # Begin practicing
```

After each practice run:

```bash
bash demo.sh restore baseline       # Stops all writers and restores saved state
bash demo.sh start                  # Same saved passwords; sign in again
```

Use `bash demo.sh snapshots` to list saved names. Names contain letters, digits,
underscores and hyphens. Existing names cannot be overwritten; use a new name
when deliberately changing your baseline. The same baseline can be restored
repeatedly. Both snapshot and restore leave all processes stopped, including
MySQL. They never take a copy while a recorded writer is still running; they
also refuse a live demo socket or an untracked process referencing this home's
database/source/warehouse paths. Close any manually started writers first.

A snapshot is an offline filesystem copy of the complete MySQL data directory
(ODS, reporting, users/grants and application password hashes), persistent run
directory (DuckDB, checkpoints, build evidence and service credentials), tagged
source, initial login file, financial keys, tokens and logs/telemetry fallback.
Derived runtime connection files are included if present. Process records,
Unix sockets, the virtual environment, other snapshots and recovery copies are
not restored. The baseline must remain private: it contains passwords in hashed
form and service/key material in readable private files. It is not a submission
artifact and is stored under the private demo home's `snapshots/` directory.

Restore verifies the snapshot's file hashes and stages and verifies a fresh
copy before replacing active state. Current practice state is moved into
`recoveries/before-restore-.../payload` rather than deleted. The original baseline
is unchanged. Automatic recovery attempts to return to the previous practice
state if installation fails. If the controller is killed during replacement,
its recovery journal blocks starts, password setup and reporting operations:

```bash
bash demo.sh recover                # Revert an interrupted restore; leave stopped
bash demo.sh restore baseline       # Retry after recovery
bash demo.sh start
```

Snapshots restore only into the **same demo home and original toolchain**; this
is not a cross-machine MySQL backup/upgrade tool. Keep the same venv and MySQL
installation. No password prompts are needed after restoring a baseline that
already had all four account passwords. Use the passwords that existed when
that baseline was saved. Reopen your demo browser tabs, sign in again and discard
old pending retry intents from the previous practice session. Restore does not
rewind the clock: deadlines and overdue conditions are still evaluated against
the current database time. Recreate a suitably fresh baseline when needed.

Copies need disk space for the baseline, staged replacement and retained practice
state; recovery copies accumulate and are not automatically pruned. Snapshots
are for disposable classroom rehearsals, not production point-in-time recovery.

Targets are `all`, `mysql`, `lending`, `dashboard`, `reporting`, `delinquency`.
The default target is `all`. Starting a DB-dependent target starts its MySQL
dependency if necessary; Dashboard can start with Lending offline. Starting an
already-running service does not create another copy. Stopping just MySQL
deliberately leaves the web processes up with unavailable data connections.

Open Lending at `http://127.0.0.1:8765/borrower`, Dashboard at
`http://127.0.0.1:8766/dashboard`, and the review/marketplace/repayment/audit
screens through Lending's navigation. Use separate browser profiles for roles.
Lending restart clears in-memory sessions, so sign in again. Initial password
setup does not clear existing delinquency or turn historical seed records into
newly created applications. Follow the [partner rehearsal](Partner_Rehearsal.md)
for the seeded payment and the [full service runbook](Service_Deployment.md)
for the data boundaries.

Reporting selects all four 2026 fixture quarters and, if different, all four
quarters of the UTC year at build time. Selection is saved in `demo.json` and
reused on restart. `refresh` needs Lending and Reporting to be available; `report`
can still read the last publication with Lending stopped. An HTTP health check
shows that a web process responds, not that every business command is configured
or that publication is fresh. Delinquency status reports process liveness; inspect
its log for successful sweeps.

## Preservation and recovery

Services use the saved **tagged source** in the demo home, not uncommitted source
edits. The current checkout provides the controller and password helper. Commit
and tag implementation changes through the team's release process before claiming
they are part of a tagged application build; this launcher never commits or tags.

Passwords are automatically checked during build and Lending/all-service start.
Existing passwords are skipped, including after a later restriction/revocation.
If initial setup is interrupted, the build remains saved: run `passwords` or
`start` to finish the missing accounts. No default passwords are generated and
neither command resets a forgotten password.

A failed schema build may contain committed DDL. The launcher preserves its logs
and state and stops its MySQL process after evaluator failure; it never reruns
schema creation over partial data. Inspect the failed home, then choose a new
home for another clean build. If an occupied port belongs to another process,
the launcher refuses to replace it. Stop that other demo through its own controller
or choose an appropriate environment; the classroom ports are fixed.

Process control checks the recorded PID's start time, exact service-script or
database-directory argument, and process group
before signaling. A stale PID is not used to stop an unrelated process.
MySQL rewrites some options and macOS framework Python changes its displayed
executable during startup. The check therefore uses the stable owned script or
datadir argument rather than the whole command or a truncated executable name.
Earlier records are accepted only with matching birth time and the owned target.
Concurrent controller commands for one home are rejected. A failed start cleans up only the
processes newly started by that command. Stop sends TERM and waits up to 30 seconds;
it does not force-kill a server that fails to shut down. Closing the terminal
leaves detached services running while the computer stays awake. Logs are local
and append across starts; this helper does not implement log rotation, host reboot
autostart or automatic service restart after crashes.

## Verification boundary

Controller and snapshot regression cases are in `tests/release/test_demo_control.py`; password
setup cases are in `tests/entitlements/test_provisioning.py`. They use mocked
process/database paths and isolated temporary files. The canonical evaluator and
service suites remain responsible for live SQL and browser acceptance. This
change does not turn historical test results into a new launcher acceptance run.

Implementation checks for this change were Python AST parsing, shell syntax,
CLI help and `git diff --check`. Builds, test suites and live startup/password
provisioning were not executed under the chat's earlier execution restriction.
The new controller/snapshot cases and the existing full evaluator/service acceptance
still need execution before treating this launcher as rehearsed. No live demo was
stopped, snapshotted or restored while implementing the snapshot commands.
