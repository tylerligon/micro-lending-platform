# Run the lending, dashboard and reporting services

The final deployment uses three independently managed Python processes. All three
can use the same checkout and MySQL server for the classroom demo.

| Process | Data access and responsibility |
| --- | --- |
| Lending, port 8765 | Owns operational lending data, auth sessions, audit history, dashboard SQL projections and the quarterly extract. Serves admin and lending endpoints, paged operational reads, and a private reporting snapshot API. |
| Dashboard, port 8766 | Serves the existing dashboard and forwards only its sign-in, session and dashboard API calls to Lending. It has no database credentials. |
| Reporting, port 8767 | Requests the approved ODS snapshot from Lending over HTTP, incrementally updates the DuckDB warehouse, and publishes to its own reporting schema. Its report endpoint reads the published view through a BI account. |

The ports below bind to loopback for the classroom demo. Use a consistent host name
for Lending and Dashboard so the browser shares the session cookie between them.
This setup targets a one-host demo. The legacy combined console entry point remains available for previous
demo instructions and regression tests.

## Setup and start

1. For a fresh candidate rehearsal, run the [exact-tag evaluator build](Evaluator_Build.md).
   It installs the canonical ODS, seeds the classroom data, provisions the scoped
   MySQL accounts and signing keys, and creates a warehouse and initial publication.
   Set `ENTITLEMENTS_DATABASE=micro_lending_midterm_demo` and use the build's
   `warehouse.duckdb`. For a populated ODS at `4280c8d`, use the
   [candidate upgrade](Operational_Reports.md#upgrade). The older
   [service audit migration](../database/migrations/060_service_audit.sql) belongs
   to the earlier split-service deployment sequence.
2. Install both dependency sets in the Python environment for the full workflow.
   Ensure the [delegation transaction instrumentation](Delegated_Identity.md#grants-and-installation-order)
   is enabled before testing review, funding or submission. For a manual install,
   that guide lists the grants and exact account bindings.

   ```sh
   "$PYTHON_BIN" -m pip install -r reporting/requirements.txt -r tests/assessment/requirements.txt
   ```

3. Configure Lending and Reporting separately. Use the evaluator's private
   credentials and delegation files as the source for the assignments below.
   Use a password-prompted `mysql_config_editor set --login-path=...` for
   Lending's `console_operator` CLI connection. Supply that login path as
   `MYSQL_LOGIN_PATH`, the client path as `MYSQL_BIN`, and the server socket as
   `MYSQL_UNIX_SOCKET`. Use the same socket for Reporting's publication connections.

   | Process | Required private configuration |
   | --- | --- |
   | Lending | Match `LENDING_MYSQL_USER`, `LENDING_MYSQL_PASSWORD` and `LENDING_DELEGATION_KEY_HEX` to `console_operator`. Set the same three variables under the `LENDING_INTAKE_`, `LENDING_CREDIT_` and `LENDING_REPAYMENT_` prefixes for `borrower_gateway`, `credit_gateway` and `repay_gateway`. Set `LENDING_ASSESSMENT_MYSQL_USER` and `LENDING_ASSESSMENT_MYSQL_PASSWORD` for `assessment_worker`. Set `ODS_USER` and `ODS_PASSWORD` for `quarterly_extract`. Configure `LENDING_INTAKE_KEYRING` and `LENDING_CREDIT_KEYRING` for the full workflow using the [financial key-ring format](Credit_Workflow.md#setup-and-request-contract). |
   | Dashboard | Lending's loopback URL. |
   | Reporting | Set `REPORT_USER` and `REPORT_PASSWORD` for `quarterly_publish`, and `BI_USER` and `BI_PASSWORD` for `quarterly_auditor`. |

   Supply the same privately generated `REPORTING_EXTRACT_TOKEN` to Lending and
   Reporting. Give Reporting and the operator a separate `REPORTING_RUN_TOKEN`.
   Select quarters covering the seed and the UTC day of the demo. The example uses
   the evaluator's 2026 quarter set.
   Set `LENDING_EXPIRY_MYSQL_USER` and `LENDING_EXPIRY_MYSQL_PASSWORD` from the
   provisioned `funding_expiry_worker` account. Lending runs expiry at startup
   and every 60 seconds while configured. On an existing signed ODS, apply the
   [workflow add-on upgrade](Credit_Workflow.md#setup-and-request-contract)
   before starting this version.

   For the socket-only evaluator, set `EVALUATOR_HOME` to the same private
   directory in each terminal. Keep shell tracing off. In the installer terminal,
   create the following local files once and reuse them on restart.

   ```bash
   (umask 077; "$PYTHON_BIN" - "$EVALUATOR_HOME/run" <<'PY'
import base64, json, pathlib, secrets, sys
root = pathlib.Path(sys.argv[1])
with (root / 'private-financial-keys.json').open('x') as keys:
    json.dump({'current':'local','keys':{'local':base64.b64encode(secrets.token_bytes(32)).decode()}}, keys)
with (root / 'private-tokens.json').open('x') as tokens:
    json.dump({'extract':secrets.token_urlsafe(32),'run':secrets.token_urlsafe(32)}, tokens)
PY
   )
   ```

   Define the following in the **Lending** and **Reporting** Bash terminals.
   The helper reads a single value into the assignment that calls it.

   ```bash
   export PYTHON_BIN="$EVALUATOR_HOME/venv/bin/python" MYSQL_UNIX_SOCKET="$EVALUATOR_HOME/mysql.sock"
   export ENTITLEMENTS_DATABASE=micro_lending_midterm_demo
   cred() { "$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$EVALUATOR_HOME/run/private-$1.json" "$2"; }
   export REPORTING_EXTRACT_TOKEN=$(cred tokens extract)
   ```

   In the **Lending** terminal set `MYSQL_BASE` as in the evaluator guide.
   Provision its console login path with the generated `console_operator`
   password at the interactive prompt. The CLI and the signed Python connection
   use the same scoped MySQL identity.

   ```bash
   export MYSQL_BIN="$MYSQL_BASE/bin/mysql"
   export MYSQL_TEST_LOGIN_FILE="$EVALUATOR_HOME/console.login" MYSQL_LOGIN_PATH=cs437_console
   "$MYSQL_BASE/bin/mysql_config_editor" set --login-path="$MYSQL_LOGIN_PATH" --user=console_operator --socket="$MYSQL_UNIX_SOCKET" --password
   for pair in ':console_operator' 'INTAKE_:borrower_gateway' 'CREDIT_:credit_gateway' 'REPAYMENT_:repay_gateway'; do
       prefix="LENDING_${pair%%:*}" account="${pair#*:}"
       export "${prefix}MYSQL_USER=$account" "${prefix}MYSQL_PASSWORD=$(cred service-credentials "$account")"
       export "${prefix}DELEGATION_KEY_HEX=$(cred delegation-keys "$account")"
   done
   export LENDING_ASSESSMENT_MYSQL_USER=assessment_worker LENDING_ASSESSMENT_MYSQL_PASSWORD=$(cred service-credentials assessment_worker)
   export LENDING_INTAKE_KEYRING="$EVALUATOR_HOME/run/private-financial-keys.json" LENDING_CREDIT_KEYRING="$EVALUATOR_HOME/run/private-financial-keys.json"
   export LENDING_EXPIRY_MYSQL_USER=funding_expiry_worker LENDING_EXPIRY_MYSQL_PASSWORD=$(cred service-credentials funding_expiry_worker)
   export ODS_USER=quarterly_extract ODS_PASSWORD=$(cred service-credentials quarterly_extract)
   export ENTITLEMENTS_LOG_DIR="$EVALUATOR_HOME/lending-logs"
   ```

   In the **Reporting** terminal set the following after the common definitions.
   **Dashboard** needs just the Python interpreter and Lending URL.

   ```bash
   export REPORT_USER=quarterly_publish REPORT_PASSWORD=$(cred service-credentials quarterly_publish)
   export BI_USER=quarterly_auditor BI_PASSWORD=$(cred service-credentials quarterly_auditor)
   export REPORTING_RUN_TOKEN=$(cred tokens run)
   ```

4. Start the processes in separate terminals from the repository root using
   the configured Python interpreter.

```sh
"$PYTHON_BIN" app/lending_service.py --port 8765 --dashboard-url http://127.0.0.1:8766/dashboard
"$PYTHON_BIN" app/dashboard_service.py --port 8766 --lending-url http://127.0.0.1:8765
"$PYTHON_BIN" reporting/service.py --port 8767 --lending-url http://127.0.0.1:8765 \
  --warehouse "$EVALUATOR_HOME/run/warehouse.duckdb" --quarters 2026-Q1 2026-Q2 2026-Q3 2026-Q4
```

Each process responds independently on `GET /healthz`. Open
[the dashboard](http://127.0.0.1:8766/dashboard) and sign in as an entitled
Administrator or Auditor. Reporting refresh and published read use the operator
token. For the Power BI simulation, the original read-only SQL view remains
available to entitled BI logins.

```sh
curl -fsS -X POST -H "Authorization: Bearer $REPORTING_RUN_TOKEN" http://127.0.0.1:8767/v1/loads
curl -fsS -H "Authorization: Bearer $REPORTING_RUN_TOKEN" http://127.0.0.1:8767/v1/quarters
```

Run the refresh twice around a signed-in repayment. Check the dashboard drill-down
and the increment in the quarterly total. Stop Dashboard and exercise Lending and
Reporting. Stop Reporting and browse the daily dashboard. Stop Lending and show
that Reporting still serves the last published totals. A new extract then fails
cleanly until Lending returns. Restart the processes in any order. Lending restart
clears the in-memory sign-in sessions, so sign in again. The [partner run sheet](Partner_Rehearsal.md)
gives expected receipts, attribution and replay checks from a fresh build.

The [credit workflow guide](Credit_Workflow.md) covers the review, contribution,
activation and cancellation APIs, their private key ring, and the expiry worker grant.

The [borrower intake guide](Borrower_Intake.md) covers the workspace, its separate
intake and assessment grants, and the browser acceptance test.

The [review queue guide](Review_Queue.md) covers the scoped read grants and
administrator decision screen.

The [lender marketplace guide](Lender_Marketplace.md) covers the scoped read
grants, simulated contributions and safe retries.

The [borrower repayment guide](Borrower_Repayment.md) covers owned-loan reads,
the repayment screen and the browser-to-dashboard-and-reporting walkthrough.

The [Audit Trail guide](Audit_Trail.md) covers the shared-session history
reader, search, paging and role-based redaction.

Run the [delinquency worker](Delinquency.md) as a separate supervised process
with its own technical account. The same guide covers Administrator checks in Lending.

The [oversight notes guide](Oversight_Notes.md) covers the existing ODS upgrade,
Lending runtime grants, and Administrator and Auditor access.

The [operational reports guide](Operational_Reports.md) covers monthly repayments,
participation, complete schedules, the installment worklist and current delinquency.

## Identity, permissions and evidence

Lending resolves the actor from its server-side session. A repayment request sends
only `loan_id` as a positive integer or decimal string, `amount` as decimal text,
and `reference` for safe replay to
`POST /repayments`, with the session cookie and CSRF header. The protected procedure
checks the current Borrower permission and loan ownership before posting. Runtime
grants allow the procedure call and deny direct writes. Restricted borrowers
retain repayment access.

For a protected write or role-to-asset read, Lending signs the actor, command
arguments and correlation with a one-use challenge from its private MySQL
connection. MySQL checks the proof and the caller's live permissions. Submission
and credit reserve the connection through all transaction phases. Mutation
events and temporal versions retain the verified person, the technical login,
database time and the action correlation. Failed transactions can retain a
separate attempt event. Technical-only workers use their own grants and leave
the human actor empty. Historical seed rows retain their original attribution.
The standalone SQL history readers still use their dedicated bindings.

Reporting's read-only ODS snapshot contains scoped facts, the visible journal
and independent ODS quarterly totals from one consistent read. The warehouse
writes only facts affected by previously unseen journal entries after its
initial load. The snapshot still transfers the projected facts for full
reconciliation on each refresh. The CLI without `--ods-url` remains available
for the offline evaluator. The running Reporting service uses HTTP and
requires no ODS database login.

Run the real process acceptance test with the pinned dependencies and MySQL
server and client binaries available.

```sh
MYSQLD_BIN=/path/to/mysqld MYSQL_CLIENT_BIN=/path/to/mysql python tests/services/live.py
```
