# RQ-08 financing history and AC-20 verification

Executed December 5, 2026, on the Priority 1 working tree based on
`d376817a04dee11aaa06def15f4791ad4ccff7d7`, using disposable MySQL 8.4.9 and
Chrome through Playwright. The [captured API and browser results](rq08-financing-history.json)
use fictional data from the test fixture.

| AC-20 check | Observed result |
| --- | --- |
| Reconstruct a financing cycle | Request 202 and Loan 402 returned the same 24 events over pages of 20 and 4. The timeline showed draft creation and edit, submission, automated assessment, Administrator approval, contribution, activation and repayment. Events at the same UTC instant were ordered by event ID. |
| Verify actor, time, outcome, context and changes | The borrower, Administrator and lender actions recorded their human user IDs, acting roles and technical MySQL accounts. The activation recorded the service and initiating lender. The API events' timestamps, actors, outcomes and correlations matched the stored audit rows. The browser displayed the activation's `OpenFunding → Funded` change and the first payment's $200.00 and $50.00 allocations. That $250.00 payment changed the outstanding principal from $600.00 to $350.00. |
| Distinguish a denial from success | An overpayment returned HTTP 400. A separate `AttemptRejected` event carried the same attempt correlation, the borrower, the loan subject and `OVERPAYMENT`. It had no operation ID, allocations or success event. Filtering by event type and outcome isolated it in the browser and API. |
| Compare both authorized readers | Administrator and Auditor returned the same ordered event IDs and safe changes. The Auditor projection replaced caller-supplied references with the stable operation ID when available, and kept the correlation ID. Both responses excluded raw assessment inputs. Unknown roles and attempts to switch to an unassigned role were refused. An already signed-in Auditor received 403 after their loan-read grant was revoked. |
| Prevent editing or deleting audit events | Both signed-in roles were blocked in Chromium and through direct HTTP. POST returned 404 and PUT/DELETE returned 501. Each role's named SQL reader received MySQL 1142 for UPDATE and DELETE against the selected audit event. The shared Lending runtime also lacked raw read/write access. The stored event was unchanged. |

## Lender browser navigation

The lender followed **Marketplace → Loans I funded → Loan 402**, saw all three
scheduled installments and the $250.00 repayment, and opened the installment
worklist and delinquency exceptions. The worklist showed two unpaid installments.
The delinquency view showed an empty result for the current fixture. A direct
browser attempt to open financing history as the lender returned 403.

## Reproduce

Run from the repository root with `MYSQLD_BIN`, `MYSQL_CLIENT_BIN`, and
Playwright configured as in the [operational reports runbook](../Operational_Reports.md).
Set `CHROMIUM_BIN` when using an installed browser and `NODE_PATH` when needed.

```bash
RQ08_EVIDENCE=/tmp/rq08-financing-history.json python tests/audit_trail/live.py
python tests/audit_trail/upgrade.py
```

The signed Audit Trail browser regression passed. The existing borrower
repayment browser regression also passed, including the $600 monthly and
quarterly increase and unchanged replay totals. All nine entitlement unit tests
passed. The populated cutover from
`5b414a3` preserved operational and published rows, installed the RQ-08
routine and EXECUTE grant, and preserved rows when the report-only installer
was run again. The full release-tag suite remains a separate run.

[API and SQL assertions](../../tests/audit_trail/financing_history.py) ·
[Browser assertions](../../tests/audit_trail/financing_history.cjs) ·
[Populated upgrade assertions](../../tests/audit_trail/upgrade.py)
