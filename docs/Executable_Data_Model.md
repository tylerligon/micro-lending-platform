# Executable data model

The [editable draw.io model](diagrams/Micro_Lending_ERD.drawio) includes the original lending design and
the physical sheets below. The [schema catalogue](diagrams/executable-model.json) records ordered
columns, installed types, nullability, generated flags, primary and unique keys, foreign keys, and
MySQL view dependencies. FK counts below describe what the database enforces. Grain and lineage notes
also describe links handled by procedures, capture triggers, and the quarterly loader.

| Store | Tables | Table columns | FKs | Views |
| --- | ---: | ---: | ---: | ---: |
| Lending MySQL ODS | 42 | 351 | 37 | 8 |
| Reporting DuckDB | 6 | 33 | 0 | 0 |
| Reporting MySQL publication | 3 | 16 | 0 | 1 |

The evaluator's separate build registry has its own lifecycle. Its source is
[build/release_registry.sql](../build/release_registry.sql). This inventory covers the three application stores.

## Row grains across stores

Lending reads the two approval-limited quarterly views and the change journal at one consistent ODS
cutoff. Reporting loads the two independent fact grains and aggregates them by UTC event quarter
using a union of measures to avoid multiplying amounts. The publication transaction installs the verified
quarter rows and advances their common cutoff together.
[Lending extract](../app/ods_snapshot.py) · [Warehouse and publisher](../reporting/load_quarterly.py)

| Object | Row grain and data flow |
| --- | --- |
| `ods.QuarterlyActivation` | One activation per loan. Grain columns `(loan_id)`. Loan.LoanID identifies the activation. Loan.RequestID joins LoanRequest for principal. ActivatedAt supplies event_at. Principal × 100 supplies principal_cents. |
| `ods.QuarterlyRepayment` | One posted repayment per loan and repayment number. Grain columns `(loan_id, repayment_number)`. Repayment supplies LoanID, RepaymentNumber and PostedAt. Amount × 100 supplies principal_cents. Allocation rows do not enter the fact. |
| `ods.QuarterlyChange` | One invalidation journal entry per change ID. Grain columns `(change_id)`. A zero repayment_number identifies an activation. Positive numbers identify repayments. Repeated keys and tombstones are retained. There is no FK to a live fact. |
| `warehouse.activations` | One activation per loan. Grain columns `(loan_id)`. Loaded from ods.QuarterlyActivation by loan_id at the Lending snapshot cutoff. |
| `warehouse.repayments` | One posted repayment per loan and repayment number. Grain columns `(loan_id, repayment_number)`. Loaded from ods.QuarterlyRepayment by (loan_id, repayment_number) at the same cutoff. |
| `warehouse.batches` | One verified warehouse batch per batch sequence. Grain columns `(batch_seq)`. batch_id is the unique publication token. parent_id references the prior batch_id in loader logic. source_uuid, source_schema and source_cutoff identify the ODS snapshot. |
| `warehouse.seen_changes` | One processed ODS journal entry per change ID. Grain columns `(change_id)`. change_id copies ods.QuarterlyChange.change_id. batch_seq associates it with the first processing batch in batches. |
| `warehouse.batch_quarters` | One selected UTC calendar quarter per verified batch. Grain columns `(batch_seq, quarter)`. batch_seq associates the row with batches. The loader independently aggregates the two fact grains. Counts and integer cents are stored with deltas against the preceding batch. A selected quarter without events has zero measures. |
| `warehouse.attempts` | One append per loader outcome or stage observation. There is no unique attempt identifier. batch_id may be a candidate that never reaches batches. |
| `publication.QuarterlyPublication` | One publication control row, singleton = 1. Grain columns `(singleton)`. batch_id and source_cutoff identify the current warehouse batch and cutoff. Both are NULL until the first publication. |
| `publication.PublicationChange` | One committed publication mutation per change ID. Grain columns `(change_id)`. batch_id links the technical publisher, UTC time and changed quarter or control row. |
| `publication.QuarterlyTotals` | One row per selected UTC quarter in the current published batch. Grain columns `(quarter)`. The publisher replaces this set from batch_quarters and updates QuarterlyPublication in one transaction. QuarterlyTotals carries no batch ID. The singleton supplies the shared publication metadata. |
| `publication.PublishedQuarterly` | One exposed row per selected quarter after publication. Grain columns `(quarter)`. Cross joins QuarterlyTotals with QuarterlyPublication where singleton = 1 and batch_id is present. Readers see common batch metadata on each visible row. Before publication the view is empty. |

The quarterly facts use exact integer cents. ODS IDs, loader batch references, and the publication token
cross store boundaries through the extract or publisher contract. The FK inventory below lists the
constraints the stores enforce.

## ODS · Accounts and funding

[Open the SVG sheet](diagrams/08-ods-accounts.svg)

| Object | Primary key | Additional unique keys |
| --- | --- | --- |
| `BorrowerProfile` | (UserID) | — |
| `FundingCommitment` | (CommitmentID) | (EvaluationID) · (OperationID) |
| `LoanRequest` | (RequestID) | — |
| `OperationReceipt` | (OperationID) | (CallerUserID, OperationReference) |
| `RequestEvaluation` | (EvaluationID) | (RequestID, EvaluationKind, AttemptNumber) · (RequestID, FinalReviewMarker) |
| `Role` | (RoleCode) | — |
| `User` | (UserID) | (LoginName) · (PublicAlias) |
| `UserRole` | (UserRoleID) | (UserID, RoleCode, ActiveMarker) |

| Child | Enforced reference | Cardinality and actions |
| --- | --- | --- |
| `BorrowerProfile` | (UserID) → User (UserID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..1   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `FundingCommitment` | (EvaluationID) → RequestEvaluation (EvaluationID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..1   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `FundingCommitment` | (OperationID) → OperationReceipt (OperationID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..1   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `FundingCommitment` | (RequestID) → LoanRequest (RequestID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `LoanRequest` | (BorrowerID) → User (UserID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `OperationReceipt` | (CallerUserID) → User (UserID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `RequestEvaluation` | (AdministratorID) → User (UserID) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `RequestEvaluation` | (RequestID) → LoanRequest (RequestID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `UserRole` | (GrantedByUserID) → User (UserID) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `UserRole` | (RevokedByUserID) → User (UserID) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `UserRole` | (RoleCode) → Role (RoleCode) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `UserRole` | (UserID) → User (UserID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |

## ODS · Loans and oversight

[Open the SVG sheet](diagrams/09-ods-loans.svg)

| Object | Primary key | Additional unique keys |
| --- | --- | --- |
| `AuditChange` | (AuditEventID, FieldName) | — |
| `AuditEvent` | (AuditEventID) | — |
| `Installment` | (LoanID, InstallmentNumber) | (LoanID, DueDate) |
| `Loan` | (LoanID) | (RequestID) |
| `OversightNote` | (NoteID) | — |
| `Repayment` | (LoanID, RepaymentNumber) | (OperationID) |
| `RepaymentAllocation` | (LoanID, RepaymentNumber, InstallmentNumber) | — |

| Child | Enforced reference | Cardinality and actions |
| --- | --- | --- |
| `AuditChange` | (AuditEventID) → AuditEvent (AuditEventID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `AuditEvent` | (ActingRoleCode) → Role (RoleCode) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `AuditEvent` | (ActorUserID) → User (UserID) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `AuditEvent` | (InitiatingUserID) → User (UserID) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `AuditEvent` | (OperationID) → OperationReceipt (OperationID) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `Installment` | (LoanID) → Loan (LoanID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `Loan` | (RequestID) → LoanRequest (RequestID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..1   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `OversightNote` | (AdministratorID) → User (UserID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `OversightNote` | (CorrectsNoteID) → OversightNote (NoteID) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `OversightNote` | (LoanID) → Loan (LoanID) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `OversightNote` | (RequestID) → LoanRequest (RequestID) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `Repayment` | (LoanID) → Loan (LoanID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `Repayment` | (OperationID) → OperationReceipt (OperationID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..1   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `RepaymentAllocation` | (LoanID, InstallmentNumber) → Installment (LoanID, InstallmentNumber) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |
| `RepaymentAllocation` | (LoanID, RepaymentNumber) → Repayment (LoanID, RepaymentNumber) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE RESTRICT   ·   UPDATE RESTRICT |

## ODS · Configuration and technical tables

[Open the SVG sheet](diagrams/10-ods-support.svg)

| Object | Primary key | Additional unique keys |
| --- | --- | --- |
| `BorrowerFormField` | (FormCode, FieldCode) | — |
| `ControlChange` | (ChangeID) | — |
| `DashboardFinancialDay` | (DayUTC) | — |
| `DashboardSubmissionDay` | (DayUTC) | — |
| `DelegationActivity` | (ActivityID) | — |
| `DelegationAsset` | (PermissionCode, Asset, Operation) | — |
| `DelegationCheckout` | (ConnectionID) | — |
| `DelegationPhase` | (ConnectionID) | — |
| `DelegationSigner` | (TechnicalAccount) | — |
| `IndicatorValue` | (IndicatorCode, ValueCode) | — |
| `LendingFormField` | (FormCode, FieldCode, Revision) | — |
| `Permission` | (PermissionCode) | — |
| `QuarterlyActivation` (view) | — | — |
| `QuarterlyChange` | (change_id) | — |
| `QuarterlyRepayment` (view) | — | — |
| `RequestWorkflowAction` | (ActionCode) | — |
| `RequestWorkflowState` | (StateCode) | — |
| `RequestWorkflowTransition` | (ActionCode, FromState) | — |
| `RolePermission` | (RoleCode, PermissionCode) | — |
| `TemporalCoverage` | (Singleton) | — |
| `TemporalReaderBinding` | (TechnicalAccount) | — |
| `v_borrower_requests` (view) | — | — |
| `v_installment_remaining` (view) | — | — |
| `v_loan_balances` (view) | — | — |
| `v_request_funding_progress` (view) | — | — |
| `v_temporal_changes` (view) | — | — |
| `v_temporal_fields` (view) | — | — |

| Child | Enforced reference | Cardinality and actions |
| --- | --- | --- |
| `DelegationAsset` | (PermissionCode) → Permission (PermissionCode) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE NO ACTION   ·   UPDATE NO ACTION |
| `LendingFormField` | (ActingRoleCode) → Role (RoleCode) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE NO ACTION   ·   UPDATE NO ACTION |
| `LendingFormField` | (ConfiguredBy) → User (UserID) | EACH CHILD → PARENT 0..1   ·   EACH PARENT → CHILD 0..N   ·   DELETE NO ACTION   ·   UPDATE NO ACTION |
| `RequestWorkflowAction` | (PermissionCode) → Permission (PermissionCode) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE NO ACTION   ·   UPDATE NO ACTION |
| `RequestWorkflowTransition` | (ActionCode) → RequestWorkflowAction (ActionCode) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE NO ACTION   ·   UPDATE NO ACTION |
| `RequestWorkflowTransition` | (FromState) → RequestWorkflowState (StateCode) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE NO ACTION   ·   UPDATE NO ACTION |
| `RequestWorkflowTransition` | (ToState) → RequestWorkflowState (StateCode) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE NO ACTION   ·   UPDATE NO ACTION |
| `RolePermission` | (PermissionCode) → Permission (PermissionCode) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE NO ACTION   ·   UPDATE NO ACTION |
| `RolePermission` | (RoleCode) → Role (RoleCode) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE NO ACTION   ·   UPDATE NO ACTION |
| `TemporalReaderBinding` | (UserID) → User (UserID) | EACH CHILD → PARENT 1   ·   EACH PARENT → CHILD 0..N   ·   DELETE NO ACTION   ·   UPDATE NO ACTION |

| View | Direct dependencies |
| --- | --- |
| `QuarterlyActivation` | `ods.loan`, `ods.loanrequest` |
| `QuarterlyRepayment` | `ods.repayment` |
| `v_borrower_requests` | `ods.loanrequest`, `ods.user` |
| `v_installment_remaining` | `ods.installment`, `ods.repaymentallocation` |
| `v_loan_balances` | `ods.installment`, `ods.loan`, `ods.loanrequest`, `ods.v_installment_remaining` |
| `v_request_funding_progress` | `ods.fundingcommitment`, `ods.loanrequest` |
| `v_temporal_changes` | `ods.v_temporal_fields` |
| `v_temporal_fields` | `ods.borrowerprofilehistory`, `ods.fundingcommitmenthistory`, `ods.installmenthistory`, `ods.loanhistory`, `ods.loanrequesthistory`, `ods.repaymentallocationhistory`, `ods.repaymenthistory`, `ods.requestevaluationhistory` |

- **BorrowerFormField** One form field per (FormCode, FieldCode). IndicatorCode selects a coded domain in application logic.
- **ControlChange** One entry per captured control-table mutation, with the row key, safe change images, technical account, correlation and UTC time.
- **DashboardFinancialDay** One UTC day with activation and repayment revision counters.
- **DashboardSubmissionDay** One UTC day with a submission-page revision counter.
- **IndicatorValue** One configured choice per (IndicatorCode, ValueCode). Active codes gate new installment selections.
- **TemporalCoverage** Singleton baseline timestamp. History capture requires this prerequisite.
- **TemporalReaderBinding** Maps a dedicated MySQL reader account to its authorized application User.

## ODS · Typed history

[Open the SVG sheet](diagrams/11-ods-history.svg)

| Object | Primary key | Additional unique keys |
| --- | --- | --- |
| `BorrowerProfileHistory` | (HistoryID) | (UserID, OpenMarker) |
| `FundingCommitmentHistory` | (HistoryID) | (CommitmentID, OpenMarker) |
| `InstallmentHistory` | (HistoryID) | (LoanID, InstallmentNumber, OpenMarker) |
| `LoanHistory` | (HistoryID) | (LoanID, OpenMarker) |
| `LoanRequestHistory` | (HistoryID) | (RequestID, OpenMarker) |
| `RepaymentAllocationHistory` | (HistoryID) | (LoanID, RepaymentNumber, InstallmentNumber, OpenMarker) |
| `RepaymentHistory` | (HistoryID) | (LoanID, RepaymentNumber, OpenMarker) |
| `RequestEvaluationHistory` | (HistoryID) | (EvaluationID, OpenMarker) |

History rows have independent `HistoryID` keys and typed business fields. The unique
`OpenMarker` key permits one open version per business key. The capture code records validity
periods, previous version IDs, correlation, and attribution. Historical business and actor IDs
can outlive live rows. The render lists declared FKs wherever they exist.
[Temporal history contract](evidence/temporal-history.md)

## DuckDB · Quarterly warehouse

[Open the SVG sheet](diagrams/12-duckdb-warehouse.svg)

| Object | Primary key | Additional unique keys |
| --- | --- | --- |
| `activations` | (loan_id) | — |
| `attempts` | — | — |
| `batch_quarters` | (batch_seq, quarter) | — |
| `batches` | (batch_seq) | (batch_id) |
| `repayments` | (loan_id, repayment_number) | — |
| `seen_changes` | (change_id) | — |

## MySQL · Quarterly publication

[Open the SVG sheet](diagrams/13-mysql-publication.svg)

| Object | Primary key | Additional unique keys |
| --- | --- | --- |
| `PublicationChange` | (change_id) | — |
| `PublishedQuarterly` (view) | — | — |
| `QuarterlyPublication` | (singleton) | — |
| `QuarterlyTotals` | (quarter) | — |

| View | Direct dependencies |
| --- | --- |
| `PublishedQuarterly` | `publication.quarterlypublication`, `publication.quarterlytotals` |

## Verification

See the [build and refresh commands](ERD.md#verify-the-executable-model).
