# Borrower profile, drafts and submission

Open `http://127.0.0.1:8765/borrower` on Lending and sign in as a Borrower.
Save monthly income and external obligations, then create or edit an owned
draft. Submit it to freeze the terms, policy D1, income, obligations, and current
platform-exposure and delinquency inputs. The request grid shows the committed
assessment state and failed conditions. The grid loads up to 20 requests at a
time, newest first, and checks current access on each page.

## Install and run

The [ODS manifest](../database/manifest.txt) includes the
[intake fragment](../database/02_programmability/037_borrower_intake.sql).
For a populated ODS on the previous credit-workflow revision, back up the
database and quiesce lending writers. Apply the intake fragment once using
the actual ODS schema, then run
[object validation](../database/05_validation/010_object_validation.sql).
The fragment adds two metadata tables, two procedures and two triggers
without rewriting existing lending rows. Inspect or restore on partial
DDL failure before retrying.

Create the two dedicated local accounts and apply the
[intake grants](../database/borrower_intake_grants.sql), substituting the
actual schema and login names. The existing Lending login still handles
sign-in and HTTP failure audit. Install the dependencies in
[assessment requirements](../tests/assessment/requirements.txt) and
follow [service setup](Service_Deployment.md). Configure these privately
in the Lending process environment.

| Variable | Purpose |
| --- | --- |
| `LENDING_INTAKE_KEYRING` | Private JSON file with the current AES-256 key and the retained keys. It uses the same format as the [credit key ring](Credit_Workflow.md#setup-and-request-contract). Configure intake and credit handling to use compatible rings so review can read the intake's submissions. |
| `LENDING_INTAKE_MYSQL_USER`, `LENDING_INTAKE_MYSQL_PASSWORD` | Private intake account with execute access to scoped intake procedures. |
| `LENDING_ASSESSMENT_MYSQL_USER`, `LENDING_ASSESSMENT_MYSQL_PASSWORD` | Distinct worker account with execute access to the three assessment procedures. |
| `ENTITLEMENTS_DATABASE`, `MYSQL_UNIX_SOCKET` | The same ODS schema and socket used by the main Lending account. |

Use the same key ring, or keep matching keys and IDs available to both intake
and review through a rotation. If a historical profile contains sample bytes
or is unreadable with the configured keys, the owner can save replacement
values from the profile form. Existing frozen submission inputs keep their
original envelopes and still require the original keys.

## Forms, policy and access

One renderer reads field types, requiredness, bounds, labels, and option
order from `BorrowerFormField` and `IndicatorValue`. Lending validates
against the current definitions on every profile or draft write, even when
the browser loaded an older form. The ODS still enforces the business rules.
The intake catalogue is published by the build administrator. Runtime
accounts have no table write grant. To demonstrate a release configuration
change on disposable data, lower the draft purpose limit and refresh.
A direct request carrying the old longer value fails too.

`D1Installments` supplies the supported choices and report labels. SQL rejects a
new or changed inactive choice. Retiring a value keeps its label and existing
stored terms intact. The catalogue and lending constraints keep the term
within D1's three- or six-installment rule. The grid displays the catalogue
label and marks a missing historical label and shows the stored count.

Enabled workflow transitions and current Borrower permissions determine
Create, Edit and Submit controls. Use the existing administration console to
disable `SubmitRequest` for `Draft`. A borrower refresh hides the action.
An older form or direct request is also denied by SQL. Restricted Borrowers
retain permitted profile maintenance and owned request reads. All writes use
the authenticated session, the CSRF token and the routine's current
entitlement checks. Browser request IDs and record versions are decimal strings
so large IDs remain exact. Private envelope bytes never leave Lending.

## HTTP and recovery

The workspace uses these same-origin paths. POSTs use the existing session
cookie and `X-CSRF-Token`.

| Route | JSON input and result |
| --- | --- |
| GET `/borrower/workspace` | Optional `before` cursor. Returns the scoped current profile, forms, actions and a bounded request page. |
| POST `/borrower/profile` | `monthlyIncome`, `externalObligations`, and `expectedVersion` (null for a new profile). Returns the saved version. |
| POST `/borrower/requests` | `purpose`, `principal` as decimal text, and `installmentCount` as the option code. Returns the new draft and version. |
| POST `/borrower/requests/{id}/edit` | Same fields plus `expectedVersion`. Returns the updated draft and version. |
| POST `/borrower/requests/{id}/submit` | `expectedVersion`. Returns the request and its assessment. A 202 means submission committed and assessment is still pending. |

Prepare and finish share a private connection. Lending authenticates the
locked profile envelopes, reseals their values for the request, and seals
the exposure value for the original submission evaluation. Only after the
submission commits does Lending invoke the existing assessment worker on a
fresh connection. Submission history identifies the borrower and the intake
account. Assessment identifies the worker and uses the correlation from the
submitted snapshot.

If assessment is interrupted, refresh and use **Retry assessment** on the
owned Submitted request after the failure is cleared. That action checks
current ownership, permission, state and version. It runs the original
evaluation against frozen inputs. It never re-submits the draft. A replay
after the request has moved on produces a conflict and the grid shows the
committed result on refresh. The demo uses immediate post-commit dispatch
and this explicit recovery action. A background retry scheduler remains
future deployment work.

Use [Loans and repayment](Borrower_Repayment.md) after funding activates a loan.

## Browser verification

Use Node with Playwright available on its module path and a compatible
Chromium or Chrome. Set `CHROMIUM_BIN` if using an installed browser. Set
`MYSQLD_BIN` and `MYSQL_CLIENT_BIN` to MySQL 8 binaries, then run:

```sh
python tests/borrower/live.py
```

The harness starts disposable MySQL and Lending. It checks the browser
path and the resulting business, audit and temporal rows. Its fixture
uses fictional accounts and private ephemeral keys. See the
[executed results](evidence/borrower-intake.md).
