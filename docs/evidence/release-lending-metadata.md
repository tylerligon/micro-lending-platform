# Lending form and coded-domain coverage

Checked against FR-36 through FR-38 and AC-33 through AC-35 in the
[Functional Requirements Document](../Functional_Requirements_Document.md#121-acceptance-criteria).
The base was candidate `5b414a31f4a128025605c515095a0746f94bf83f`.

## Forms and execution

| Form or action | Rendering and availability | Current validation and authorization |
| --- | --- | --- |
| Borrower profile, draft create/edit | `BorrowerFormField` supplies controls and bounds. `IndicatorValue` supplies purpose presets and D1 terms. Request transition rows and the active role enable draft commands. | Shared Python validation, database-verified borrower, owned target and current version where applicable. SQL requires an active exact preset code and the resolved label, and enforces D1, principal bounds and frozen terms. Profile encryption and SQL authorization still apply. |
| Submit, resume assessment, cancel | Borrower workspace uses eligible transition rows and the known assessment resume condition. Cancellation renders its reason from the same field catalogue. | Submission and cancellation resolve the registered action under SQL locks. Assessment completion uses its own technical handler and enabled edge. Cancellation checks current scope, version, deadline and reason. Terminal state and reason are immutable in SQL. |
| Review queue and decision | Queue category/date and decision reason render from metadata. SQL supplies scoped detail and available Approve/Reject handlers for the current state. | SQL checks category membership, permission, version, supported approval/rejection edges and current reason length. Date ranges and cursors retain the queue reader's validation. |
| Marketplace and lender contribution | Principal and D1 filters and contribution amount render from metadata. Candidate and activation availability come from the existing eligible-state read and enabled funding transitions. | SQL verifies scope, self-funding exclusion, deadline, exposure, contribution ceiling and current configured amount range. A matching authorized receipt is returned before checking the new form range. |
| Borrower repayment | The scoped loan detail supplies current balance, amount field and revision from `LendingFormField`. The same renderer creates the payment control. | The existing repayment format routine verifies owner, permission, current revision and amount format. The posting routine keeps the existing exact-cent, balance, allocation, completion and receipt rules. |
| Manual delinquency evaluation | The permission-scoped form supplies the loan identifier. | Shared ID validation and a delegated SQL command verify the actor and current role. Scheduled evaluation has a separate worker and both use the same payment-condition rules. |
| Oversight note lookup, append and correction | Record selector and note fields use the catalogue. The scoped read supplies `CanAppend`. | The service requires exactly one valid target. Shared validation and SQL check reason length, current Administrator authorization and correction on the same earlier target. |
| Entitlements and workflow administration | Full Lending uses metadata for role, grant and membership forms. Roles and capability choices come from their current registries. The existing workflow grid reads implemented actions, states, toggles and row versions. | Live grant resolution, current versions, immutable role class, class-to-scope ceilings, current membership and bootstrap safeguards in SQL. The standalone console keeps its legacy form entry point. Account-status transition rules are exposed through the protected SQL command. |
| Monthly report and Audit Trail query | Metadata supplies report and history filters. Monthly roles come from current entitled memberships. The Audit Trail read supplies the allowed source tables for the session. | Existing read-specific validators enforce date windows, cursors, record keys, query modes, current row/field scope and the audit redaction rules. The Dashboard service owns its separate UTC day and metric query protocol. |

The [coded-domain inventory](../Coded_Domains.md) identifies authoritative domains
and how read and write paths handle missing, retired or invalid codes. Technical
worker parameters, URL keys, CSRF tokens, route and action identifiers, cursors,
versions and operation references are command/query protocol values with fixed
server checks. They do not receive operator-editable choices.

## Publishing field and option changes

A privileged local installer can publish a purpose preset with the single
[documented INSERT](../Borrower_Intake.md#publish-a-purpose-preset). Field rows
allow safe changes such as a label or a shorter review reason limit. The
Administrator uses the existing versioned `/workflow` command to toggle an
implemented request action. Preserve registered form/field codes, required
financial fields, accepted money representation and the fixed rule ceilings.
Refresh the screen to read the committed definitions. Service processes and
frontend files can stay running in place.

Apply the full manifest for a fresh build. For the populated integrated
candidate, stop Lending, run `bash build/upgrade_lending_forms.sh` using the
installer's existing MySQL environment, then restart Lending after validation.
The historical reports upgrade invokes the same script.

## Catalogue mutation audit contract

| Object | Stable key | Supported publication path |
| --- | --- | --- |
| `IndicatorValue` | `(IndicatorCode, ValueCode)` | Privileged installer INSERT and changes to label, order or active lifecycle. Preserve retired values needed by historical reads. |
| `BorrowerFormField` | `(FormCode, FieldCode)` | Installer seed and approved changes to presentation/validation columns such as label and max length. |
| `LendingFormField` | `(FormCode, FieldCode, Revision)` | Seed and append-only versioned repayment format publication. The delegated publisher supplies verified actor, role, technical login, timestamp and context on the row. |
| `RequestWorkflowTransition` | `(ActionCode, FromState)` | Versioned Administrator toggle. This command already emits `WorkflowConfigured` and a correlated `AuditChange`. |
| `RequestWorkflowState`, `RequestWorkflowAction` | State or action code | Release installer seeds handler definitions. Runtime toggles only change the transition row. |

The publication audit owner can attach transactional capture to these tables
using the listed keys. Use `USER()`, database UTC, and `fn_action_context()` for
technical identity, event time and correlation. Use verified attribution from
the delegated checkout when a signed human command is present. Installer
publications over a direct local connection have the technical installer
identity and no delegated human. Capture operation, stable row key and safe
old/new metadata fields, including retirement through `IsActive`. Capture
failure must roll back the catalogue change. Preserve existing procedure audit
and avoid double-counting a workflow toggle. A production catalogue publication
audit remains dependent on the integrated audit owner's capture.

## Recorded acceptance run

MySQL 8.0.46, DuckDB and installed Chrome ran against disposable databases and
independent HTTP ports on December 5, 2026.

| Acceptance | Observed result |
| --- | --- |
| AC-33 | The borrower browser applied a shorter purpose limit and retired a term on refresh. Chrome blocked an invalid principal and the direct POST returned 422. In review, both an open form and a direct POST returned 422 after the installer shortened the reason limit. Reload displayed the revised label and 12-character limit while the same Lending process was running. The request state and version stayed unchanged and both denials were recorded. |
| AC-34 | One INSERT published `EquipmentRepair` as **Equipment repair** at order 20. The refreshed option appeared between **Home repairs** and **Course materials**. The SQL create and edit persisted the approved display text. Invalid case, unknown code, mismatched label, a four-installment term and invalid request states were rejected. Borrower history flagged the deliberately missing six-installment lookup. The marketplace returned the registered label. Runtime catalogue DML was denied. |
| AC-35 | The borrower completed submission and cancellation. Review approved and rejected requests with the appropriate role. A borrower and an Auditor could not approve an eligible request. The stale action from a disabled Approve control returned 409, and reopening hid Approve. A terminal request could not be opened for editing or revived by direct SQL. Funding, expiry, assessment, loan completion and replay passed their existing lifecycle regressions. |
| Fresh build and populated upgrades | The evaluator built and registered the ODS, warehouse and publication stores. The historical reports upgrade preserved its 35 original ODS tables. A second rehearsal started from the supplied integrated candidate and preserved prior rows in all 41 ODS tables, adding values only to the field and option catalogues. Both rehearsals preserved published rows and the DuckDB file and rejected a second upgrade. |

The physical model records the predecessor `BorrowerFormField.FieldType` enum.
The release model owner must regenerate that definition after integration.
The release-audit owner must verify capture for committed field and option
publication. Existing workflow toggles and rejected business attempts were
verified in this branch.

Run from the disposable checkout with MySQL 8 binaries, Python dependencies
and Playwright available. `CHROMIUM_BIN` can select a locally installed browser.

```sh
export MYSQLD_BIN=/path/to/mysqld
export MYSQL_CLIENT_BIN=/path/to/mysql
export CHROMIUM_BIN=/path/to/chrome

for suite in borrower review marketplace borrower_repayment oversight_notes delinquency audit_trail services credit identity
do
    python -u "tests/$suite/live.py" || exit
done

# Create a disposable local verification ref in this checkout.
git tag scratch-lending-metadata "$(git rev-parse HEAD)"
python -u tests/release/candidate.py scratch-lending-metadata "$(git rev-parse HEAD)"
```
