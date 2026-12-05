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

1. Install the canonical ODS and reporting schema using the documented build and
   reporting setup. Provision the private lending runtime's MySQL login path and
   apply [console grants](../database/entitlements_console_grants.sql) and
   [lending grants](../database/lending_service_grants.sql) for that account and
   database. Provision the [quarterly grants](../database/quarterly_grants.sql)
   for the extract, publisher and BI accounts. The extract credentials belong
   to Lending. The publisher and reader credentials belong to Reporting.
2. For a populated ODS with temporal history already installed, stop its writers,
   back up the database, and apply
   [060_service_audit.sql](../database/migrations/060_service_audit.sql) to that
   schema in one fail-fast MySQL client run. Reapply the approved runtime routine
   grants before restarting. This migration replaces routine definitions and
   preserves existing rows and triggers. A new canonical build has the new routine
   bodies already. Historical history rows retain their original attribution.
3. Install `reporting/requirements.txt` in the Python environment used by Lending and
   Reporting. Use the same `ENTITLEMENTS_DATABASE` in both processes. Configure
   `MYSQL_UNIX_SOCKET` for your MySQL instance and `MYSQL_LOGIN_PATH` for Lending's
   runtime credentials. Supply `ODS_USER` and `ODS_PASSWORD` to Lending. Supply
   `REPORT_USER`, `REPORT_PASSWORD`, `BI_USER` and `BI_PASSWORD` to Reporting.
   Privately configure the same `REPORTING_EXTRACT_TOKEN` in Lending and Reporting.
   Configure a separate `REPORTING_RUN_TOKEN` in Reporting and the demo operator's
   shell. Use long, randomly generated tokens.
4. Start the processes in separate terminals from the repository root. Use a
   persistent warehouse file and select quarters covering your fixtures and demo day.

```sh
python app/lending_service.py --port 8765 --dashboard-url http://127.0.0.1:8766/dashboard
python app/dashboard_service.py --port 8766 --lending-url http://127.0.0.1:8765
python reporting/service.py --port 8767 --lending-url http://127.0.0.1:8765 \
  --warehouse /path/to/demo.duckdb --quarters 2026-Q1 2026-Q2 2026-Q4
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
clears the in-memory sign-in sessions, so sign in again.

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

Each lending database call opens a fresh connection. It sets
`@ml_signed_in_user` from the authenticated session and uses that actor for
the stored procedure call. The permission gate checks agreement when the
context is present. The procedure writes the event, and the capture routines
write the same user ID, MySQL connection identity, database time and correlation
into the temporal versions inside the business transaction. Failed business
operations roll back the versions and can retain a separate denied or failed
event. A rejected HTTP request uses the authenticated actor for its attempt
record when available.

The dedicated service credential is the trust boundary for human delegation.
The context is trusted as supplied by Lending, and the database enforces
entitlements using the supplied identity. MySQL independently authenticates
the service account. Operator scripts and technical-only workers set no
human context. Historical seed rows remain unattributed to a signed-in user.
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
