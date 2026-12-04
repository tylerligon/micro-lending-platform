# Scheduled and on-demand delinquency

The lending system calculates overdue principal from unpaid installments with a
due date **before** the current UTC date. An amount due today becomes overdue at
the start of the next UTC day if a balance remains. An Active loan can be Current
or Delinquent. A fully repaid loan retains its completion observation.

## Administrator check

Open `/admin/delinquency` in Lending or use **Loan delinquency** in the
administration console. Sign in as an Administrator with `loan.evaluate/ALL`,
enter the Loan ID, and select **Check delinquency**. The result includes the
loan state, observed condition, remaining and overdue amounts, oldest overdue
date, days past due, database evaluation time and retained observation time.
Borrower loan detail also shows its last stored observation alongside overdue
amounts calculated at the time of the read.

`POST /admin/loans/{id}/evaluate` accepts an empty JSON object with the
authenticated session and CSRF token. MySQL assigns the UTC time. It updates
an Active loan's observation and returns `conditionChanged` when the condition
changed. Repeating a check refreshes the observation time and only writes a
transition event if the condition changes. A Repaid loan returns a zero balance,
Current and its original observation, with `evaluated: false`.

## Daily worker

Run the worker under its own MySQL account. Set `ENTITLEMENTS_DATABASE` and
`MYSQL_UNIX_SOCKET` to the Lending ODS. Set `LENDING_DELINQUENCY_MYSQL_USER` and
`LENDING_DELINQUENCY_MYSQL_PASSWORD` privately. Use the Python environment
containing PyMySQL from [the assessment dependencies](../tests/assessment/requirements.txt).

```sh
python app/delinquency_worker.py
```

The worker starts a sweep immediately and checks again every 60 seconds.
It selects Active loans whose last evaluation precedes the current UTC day.
A repayment, an activation, or an Administrator check on that day can already
supply that observation. Each selected loan runs in its own transaction and
checks again under the lending policy lock. Two workers or a worker and a
repayment can overlap safely. When a loan fails, the worker continues through
the batch and retries the unfinished loan on a later sweep. A restart resumes
from the persisted observation times. Run with `--once` for one sweep and a
nonzero exit code if any evaluation failed.

The worker and Administrator check use the same installment remainder view
and UTC due-date rule as repayment. Paying enough to clear all overdue principal
updates the condition for that loan, even when other principal remains. Settlement
still belongs to the allocation trigger. An overdue companion loan continues to
block new credit through the existing live eligibility check. A payment leaves
any Administrator-imposed account restriction in place.

Condition changes commit with the temporal version and a `DelinquencyChanged`
event. A manual check records the Administrator as the initiating person.
A scheduled check records the technical worker and has no initiating person.
The dedicated worker has only two execution grants. It logs sanitized MySQL
error numbers when a sweep or loan fails. If the database can write audit evidence,
a failed evaluation records a separate attempt after rollback.

## Install and verify

The [ODS manifest](../database/manifest.txt) installs
[delinquency procedures and permission](../database/02_programmability/054_delinquency.sql).
For an ODS running the Audit Trail revision, back up the database and stop
lending writers before applying that fragment and replacing the
[borrower loan reader](../database/02_programmability/040_borrower_loans.sql).
Then run [object validation](../database/05_validation/010_object_validation.sql)
and reapply [Lending grants](../database/lending_service_grants.sql) to its
private runtime account. Provision the dedicated worker login and apply
[the worker grants](../database/delinquency_worker_grants.sql). Substitute
the deployed database and account names in the grant files.

Run the test with the MySQL, Node, Playwright, Chrome or Chromium and Python
setup from [borrower repayment](Borrower_Repayment.md#browser-verification).

```sh
python tests/delinquency/live.py
```

The harness starts disposable MySQL with a controlled clock. It exercises
single and repeated worker runs, an injected failure, the Administrator
screen, permission checks, and actual borrower repayments.
See the [executed results](evidence/delinquency.md).
