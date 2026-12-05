# Lending operational reports

Open **Operational reports** from Lending administration for monthly repayment
totals. The page links to the existing **Review queue** for pending reviews and
open requests with no pending commitments. Both use the Lending session.
Open **Financing history** from Operational reports or Audit Trail to trace a
request through decision, funding, activation and repayment. Lenders can use
**Loans I funded** from Marketplace to see their commitments and funded loans,
then open a loan's full schedule, repayments and allocations. The same page
links to the installment worklist and delinquency exceptions.
Dashboard serves the daily dashboard. Reporting owns the quarterly publication
and reads its source data through Lending's extract API.

| Lending GET route | Access and results |
| --- | --- |
| `/reports/monthly` | Administrator or Auditor with `reports.monthly.read`. Pass `monthFrom` and `monthTo` as inclusive UTC months in `YYYY-MM` format. Returns a row per calendar month, including empty months, with a running and grand total. |
| `/admin/review/queue` | Administrator or Auditor with `request.read` and `reports.review_queue.read`. Uses the [existing review queue](Review_Queue.md#http-contract). The limit is 1–20. Date bounds include the whole UTC day, and a UTC timestamp end is exclusive. Private assessment inputs require authorized Administrator detail access. |
| `/lender/participation` | Lender with `loan.read/PARTICIPATING`. Filters own commitment receipts by optional `state`, `committedFrom`, `committedTo`, `borrowerID` and `loanID`. Separate loan rows show loan-level repayment and balance amounts. Follow `nextCursor` as `cursor` for receipts and `nextLoanCursor` as `loanCursor` for loans. |
| `/reports/installments` | Borrower for own loans, Lender for Applied participation, or Administrator/Auditor with all-loan read scope. Optional `borrowerID`, `loanID`, `dueFrom` and `dueTo`. Includes unpaid installments. |
| `/reports/delinquency` | Lender for Applied participation, or Administrator/Auditor with all-loan read scope. Optional `borrowerID`, `loanID` and `minDaysPastDue`. Includes one row per currently delinquent Active loan, with counts and overdue principal over authorized rows. |
| `/loans/{id}/schedule` | Uses the same visibility as the installment worklist. Returns the complete schedule including paid installments, summary, and up to 20 repayments with their allocations. Pass `nextBeforePayment` as `beforePayment` for earlier repayments. |
| `/reports/financing-history` | Administrator or Auditor with current all-request and all-loan read permission. Pass exactly one of `requestID` and `loanID`. Optional `from` and `to` are inclusive ISO UTC timestamps ending in `Z`, with up to six fractional digits. Optional `eventType` and `outcome` are exact, case-sensitive filters. |

Send `X-Acting-Role` with the role code for the new routes. Lending resolves
the actor from its session. Each report read checks current role membership and
permission and returns only the selected columns. IDs and amounts are
decimal strings. Date filters use inclusive UTC dates in `YYYY-MM-DD` format.
The monthly report, participation, worklist and delinquency accept `limit` from
1 to 100. Each page uses current ODS data and rechecks authorization.

Financing history returns one row per related `AuditEvent`, ordered by UTC
timestamp then event ID. Its 20-row pages return a `nextCursor` bound to the
authenticated reader, acting role, target and filters. MySQL verifies the
signed call and projects an allowlist of `AuditChange` fields, typed record keys,
actors, correlations, operation IDs, financial amounts and repayment
allocations. Both roles receive the same event IDs and safe financial context.
Auditors receive stable operation and correlation IDs in place of user-supplied
reference strings. Neither role receives raw private assessment values on this
route. A rejected operation appears as a separate event with its safe reason
when its recorded target identifies the financing cycle. For an attempt without
a typed financing link, use Audit Trail's exact-correlation lookup.

## Upgrade

For an existing signed `main` database, run the report-only installer before
restarting Lending with the updated app. It adds the routine and its EXECUTE
grant and can be rerun after an interrupted installation. It uses the same
`MYSQL_DATABASE`, `MYSQL_LOGIN_PATH`, `MYSQL_UNIX_SOCKET` and
`LENDING_MYSQL_USER` settings as the signed Audit Trail upgrade.

```bash
bash build/upgrade_financing_history.sh
```

For a populated database built at `4280c8d`, stop callers and workers, and
make a restorable backup. Set `MYSQL_DATABASE`, `MYSQL_LOGIN_PATH`, and
`MYSQL_UNIX_SOCKET` for a socket deployment. Set `LENDING_MYSQL_USER`,
`LENDING_CREDIT_MYSQL_USER` and `LENDING_FORM_MYSQL_USER` to the provisioned
localhost console, credit and form-administration accounts. Use distinct
accounts for those services and provision the standard borrower, repayment,
assessment, expiry, delinquency and identity-pruning accounts. Enable the
transaction instrument and consumer described in the
[delegation runbook](Delegated_Identity.md).

```bash
bash build/upgrade_operational_reports.sh
```

The upgrade installs the operational reads and form metadata, assessment
recovery, the account transition guard, and database-verifiable delegation.
It replaces the review routines, revokes the covered legacy grants, installs
the signed grants and checks the combined census. Check effective grants
for additional inherited access and provision the gateway signing keys before
restarting Lending. If the migration stops after DDL begins, restore the backup
to a fresh target before retrying.

## Release rehearsal

Set `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` to the MySQL 8 binaries. The combined
browser step also needs Node, Playwright and Chrome or Chromium. Install both
Python requirements files in the evaluator environment and set `NODE_PATH`
if Playwright is outside Node’s normal module path. Set `CHROMIUM_BIN` if you
are using an installed browser. Run from the candidate repository with the exact
local tag and full commit SHA.

```bash
"$PYTHON_BIN" -m pip install -r reporting/requirements.txt -r tests/assessment/requirements.txt
"$PYTHON_BIN" tests/release/candidate.py TAG EXPECTED_FULL_COMMIT_SHA
```

The harness checks the three store stamps and routine grants on an empty server.
It builds the populated predecessor on a separate socket and compares the ODS,
reporting tables and DuckDB file before and after the tagged upgrade. It then
runs the operational fixture and the independent Lending, Dashboard and Reporting
browser flow from the tagged archive.

Run `"$PYTHON_BIN" tests/services/live.py` separately for the process stop and
restart checks. Use the [partner run sheet](Partner_Rehearsal.md) for manual sign-off.
