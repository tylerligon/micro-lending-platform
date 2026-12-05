# Borrower loans and repayment

Open `/borrower/repayment` on Lending or follow **Loans and repayment** from
the borrower workspace. Sign in as a Borrower and select an owned loan.
The detail shows the current balance, each scheduled installment and its paid
and remaining principal, the next unpaid due date, overdue principal, and
recent repayments. The read uses a consistent ODS snapshot and displays
the database's UTC evaluation time and the last stored payment observation.
The [daily worker and Administrator check](Delinquency.md) also refresh
that observation. A Restricted Borrower can retain the
same access under the existing read and repayment permissions.

## Post a simulated repayment

1. Select an Active loan, enter a positive amount up to its outstanding
   principal, and select **Post repayment**.
2. Read the committed receipt. It includes the repayment number, the amount
   paid, each installment allocation, and the balance at the time of that
   payment. Lending refreshes the loan detail to show the latest committed
   balance separately.
3. For example, a $250 payment on a $600 loan with three $200 installments
   allocates $200 to the first installment and $50 to the second. The
   outstanding principal becomes $350. Paying the remaining principal
   settles the loan in the same transaction as the final repayment.

If the browser cannot confirm the outcome, **Retry same repayment** uses the
original loan, amount and reference. The tab retains that intent through a
reload. An exact retry returns the original receipt even after settlement.
If a concurrent repayment lowered the available balance, the write returns
a denial and the screen refreshes the balance. The current entitlement and
the repayment procedure determine what may be posted.

## Install and run

The [ODS manifest](../database/manifest.txt) installs the
[borrower loan procedure](../database/02_programmability/040_borrower_loans.sql).
For an ODS running the marketplace revision, apply that SQL fragment as
the build administrator and run
[object validation](../database/05_validation/010_object_validation.sql).
Apply the updated [Lending grants](../database/lending_service_grants.sql)
to the private Lending runtime account. The new grant permits executing the
scoped read and the existing grant still authorizes posting. The UI uses
the existing session and requires no additional encryption key.

| Route | Behavior |
| --- | --- |
| GET `/borrower/loans` | Up to 20 owned loans ordered by activation time and ID. Optional `before` signed cursor. |
| GET `/borrower/loans/{id}` | Scoped balance, schedule and up to 10 repayments, with optional `beforePayment` repayment number. |
| POST `/repayments` | Existing API. Send `loan_id`, decimal `amount`, and the operation `reference` using the authenticated session and CSRF token. |

The read requires current Borrower entitlement and verifies ownership in
the database. The same 404 is returned for a missing loan and another
borrower's loan. The repayment form uses the server's capability result
and current outstanding balance. The write procedure independently checks
the actor, permission, loan, amount and reference under its existing
transaction. It owns allocation, settlement, receipts and success audit.

## Browser verification

Use MySQL 8, Node with Playwright, Chrome or Chromium, and the Python
dependencies from [assessment](../tests/assessment/requirements.txt)
and [reporting](../reporting/requirements.txt). Set `MYSQLD_BIN`,
`MYSQL_CLIENT_BIN`, `NODE_PATH` if needed, and `CHROMIUM_BIN` for an installed
browser as in the [borrower intake guide](Borrower_Intake.md#browser-verification).

```sh
python tests/borrower_repayment/live.py
```

The test starts a disposable ODS and the three independent services, funds a
browser-originated request, and posts repayments through the borrower screen.
It checks the same posted repayment in the dashboard drill-down and the
quarterly publication. See the [executed results](evidence/borrower-repayment.md).

## Repayment amount format

The owned-loan response carries the current amount format and revision. The
browser uses both when it posts a new repayment. A stale revision returns 409
and refreshes the form. Calls omitting the revision use the current format.
The existing posting command returns the original receipt for a matching
reference even after a format change.

A private maintenance account needs the
[repayment-format grant](../database/repayment_form_grants.sql). Its operator
uses `sp_set_repayment_amount_format(actor, role, min_fraction_digits, expected_revision)`
with a currently authorized Administrator. Use 0 for optional decimals, 1 for
one or two decimals, or 2 for exactly two. The append-only setting records the
Administrator, role, account, time and correlation. Lending checks the format
in a read before the posting command rechecks ownership, permissions and the
financial rules. A configuration change between those two calls applies to
submissions that have yet to pass the format check.
