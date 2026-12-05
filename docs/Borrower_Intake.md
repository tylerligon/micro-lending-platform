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
the actual ODS schema, then apply the recovery fragment described below and run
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
| `LENDING_ASSESSMENT_MYSQL_USER`, `LENDING_ASSESSMENT_MYSQL_PASSWORD` | Distinct worker account with execute access to the assessment and recovery procedures. |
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

## Publish a purpose preset

An authorized build administrator can publish a draft-purpose preset with one
statement. Choose a stable, case-sensitive code of up to 16 characters and a
trimmed, nonblank label within the current draft-purpose limit and the
catalogue's 80-character label limit. Use a display order between adjacent
options to place the new choice. This example appears between Home repairs and
Course materials on the seeded catalogue.

```sql
INSERT INTO IndicatorValue (IndicatorCode, ValueCode, Label, DisplayOrder)
VALUES ('RequestPurposePreset', 'EquipmentRepair', 'Equipment repair', 20);
```

Refresh the borrower workspace. Select **Equipment repair** from **Purpose
preset (optional)**, fill the remaining draft fields, and save. The service
checks the active choices and the current draft-purpose rules. SQL checks the
selected code and resolved label before saving the label as the request's
purpose through the normal draft command. A custom purpose remains available
when the preset is blank. Retire an option with `IsActive=0`. Existing request
purposes and their audit entries keep the text that was saved.

On an ODS that already has the intake fragment, apply
[the preset fragment](../database/02_programmability/037_borrower_purpose_presets.sql)
once and reapply the intake grants. Also apply the
[account transition guard](../database/02_programmability/040_account_status_guard.sql)
to enforce the documented reactivation path. Run object validation before
restarting Lending. The preset fragment adds two preset rows, a field
definition, and one procedure. Existing requests retain their stored purpose.

## HTTP and recovery

The workspace uses these same-origin paths. POSTs use the existing session
cookie and `X-CSRF-Token`.

| Route | JSON input and result |
| --- | --- |
| GET `/borrower/workspace` | Optional `before` cursor. Returns the scoped current profile, forms, actions and a bounded request page. |
| POST `/borrower/profile` | `monthlyIncome`, `externalObligations`, and `expectedVersion` (null for a new profile). Returns the saved version. |
| POST `/borrower/requests` | `purpose` or `purposePreset`, `principal` as decimal text, and `installmentCount` as the option code. Returns the new draft and version. |
| POST `/borrower/requests/{id}/edit` | Same fields plus `expectedVersion`. Returns the updated draft and version. |
| POST `/borrower/requests/{id}/submit` | `expectedVersion`. Returns the request and its assessment. A 202 means submission committed and assessment is still pending. |

Prepare and finish share a private connection. Lending authenticates the
locked profile envelopes, reseals their values for the request, and seals
the exposure value for the original submission evaluation. Only after the
submission commits does Lending invoke the existing assessment worker on a
fresh connection. Submission history identifies the borrower and the intake
account. Assessment identifies the worker and uses the correlation from the
submitted snapshot.

Lending automatically looks for pending assessments when it starts and continues
while it runs. The poller processes at most 20 retained Submission/0 evaluations
per batch and waits five seconds between batches. Eligibility starts 10 seconds
after the submission snapshot. A sweep uses a fixed upper request ID and tries
each candidate at most once before starting another sweep. A failed request can
be retried in a later sweep. Repeated failures require checking the assessment
audit and the retained keyring. The poller logs request IDs or MySQL error
numbers without exposing financial inputs.

The poller uses the existing worker account and the same prepare/decrypt/finish
transaction as immediate dispatch. An interrupted transaction rolls back, and
concurrent attempts or a lost response can replay the completed evaluation.
The completion event and history record the assessment account and retained
submission correlation. The poller needs no borrower session. The workspace's
**Retry assessment** action is also available for a still-Submitted request
and checks current ownership, permission and version.

For a populated ODS already on `4280c8d`, quiesce Lending and apply
[the recovery fragment](../database/02_programmability/033_assessment_recovery.sql)
once before starting the new process. The fragment adds a request index and
an IDs-only procedure. Grant the worker `EXECUTE` on
`sp_pending_assessment_requests` using the last statement in the intake grants
with the deployed schema and account. Run object validation before restarting.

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
