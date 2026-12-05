# Lending operational reports

Open **Operational reports** from Lending administration for monthly repayment
totals. The page links to the existing **Review queue** for pending reviews and
open requests with no pending commitments. Both use the Lending session.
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

Send `X-Acting-Role` with the role code for the new routes. Lending resolves
the actor from its session. Each report read checks current role membership and
permission and returns only the selected columns. IDs and amounts are
decimal strings. Date filters use inclusive UTC dates in `YYYY-MM-DD` format.
The monthly report, participation, worklist and delinquency accept `limit` from
1 to 100. Each page uses current ODS data and rechecks authorization.

## Upgrade

For a populated database built at `4280c8d`, stop callers and back up the ODS.
Set `MYSQL_DATABASE`, `MYSQL_LOGIN_PATH` and, for a dedicated socket,
`MYSQL_UNIX_SOCKET`. If Lending uses separate runtime and credit accounts, set
`LENDING_MYSQL_USER` and `LENDING_CREDIT_MYSQL_USER` to those existing localhost
account names. Privately provision the localhost repayment-format maintenance
account. Its default name is `repayment_form_admin`. Override that name with
`LENDING_FORM_MYSQL_USER` if needed. Run this command from the candidate checkout.

```bash
bash build/upgrade_operational_reports.sh
```

The script installs the report reads and repayment-form metadata, replaces review queue routines, reapplies
the corresponding grants and checks the canonical ODS census. Restart Lending
from the same candidate. If the migration stops after DDL begins, restore the
backup to a fresh target before retrying.

## Release rehearsal

Set `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` to the MySQL 8 binaries. The combined
browser step also needs Node, Playwright, a Chromium binary and the
[assessment Python dependencies](../tests/assessment/requirements.txt).
Run from the candidate repository with the exact local tag and full commit SHA.

```bash
"$PYTHON_BIN" tests/release/candidate.py TAG EXPECTED_FULL_COMMIT_SHA
```

The harness checks the three store stamps and routine grants on an empty server.
It builds the populated predecessor on a separate socket and compares the ODS,
reporting tables and DuckDB file before and after the tagged upgrade. It then
runs the operational fixture and the independent Lending, Dashboard and Reporting
browser flow from the tagged archive.
