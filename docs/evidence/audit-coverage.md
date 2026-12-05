# Mutation and attempt coverage

The inventory covers the executable ODS, Reporting's DuckDB and MySQL stores, and the evaluator registry. The release rehearsal compares these names with the installed base tables. Keys below are record identifiers. An entry marked build-only requires a versioned installer or cutover with its script digest, run ID, result and time. Database owners performing arbitrary SQL outside those entry points are outside the application trust boundary.

| Store | Tables | Supported changes and key | Attribution, capture and access |
| --- | --- | --- | --- |
| ODS | User | Create, status/version change, membership-related version bump and password provisioning by UserID | Signed account and membership routines commit UserCreated, AccountStatusChanged, RoleGranted or RoleRevoked. UserRole links a membership event to the affected UserID. The private provisioning command records PasswordProvisioned with the installer login. Password material is excluded. |
| ODS | Role | Create, edit, retire or increment version by RoleCode | RoleConfigured records role configuration. PermissionConfigured names the role whose version advances. |
| ODS | UserRole | Insert grant or close episode by UserRoleID | RoleGranted or RoleRevoked and AuditChange identify the episode, user, role and time. Bootstrap memberships are release seeds. |
| ODS | RolePermission | Assign, change scope or remove by RoleCode and PermissionCode | PermissionConfigured uses the composite target and stores prior/new scope under the signed administrator. |
| ODS | Permission, RequestWorkflowState, RequestWorkflowAction, DelegationAsset | Build-only definitions by permission, state, action or permission/asset/operation | Manifest and grant scripts define the allowable codes, handlers and scopes. Runtime has no table DML. |
| ODS | RequestWorkflowTransition | Build definitions and enable/disable by action and source state | WorkflowConfigured and the Configuration change commit with the versioned transition. |
| ODS | BorrowerFormField, IndicatorValue | Installer INSERT/UPDATE/DELETE by form/field or indicator/value | ControlChange captures old/new configuration including both keys on rename, UTC time, correlation and authenticated SQL login. Runtime consumes these catalogues through scoped routines. |
| ODS | LendingFormField | Seed and append repayment amount format revision by form/field/revision | The append itself contains the authorized person/role, technical login, UTC and correlation. Existing revisions are inaccessible for runtime edits. |
| ODS | BorrowerProfile | Create/update by UserID | Signed profile save, ProfileSaved and typed history. Protected input changes expose field names only. |
| ODS | LoanRequest | Draft create/edit, submit, assess, review, cancel, expire, or fund by RequestID | Each supported transition has typed history and a correlated business event. The worker and signed human have distinct identity fields. |
| ODS | RequestEvaluation | Insert frozen submission, current eligibility check or final decision, and finish assessment by EvaluationID | Typed history retains the first and later versions. Assessment completion is technical-only. Review records the signed administrator. |
| ODS | FundingCommitment | Insert, apply or release by CommitmentID | Credit routines commit typed history with the accepted, applied or released event. Coupled effects retain the initiating person. |
| ODS | Loan | Activate, update freshness/condition or settle by LoanID | Typed versions on each update. Activation and settlement link to the funding/payment operation. Daily and manual observation have distinct actors. |
| ODS | Installment | Insert installment schedule by LoanID and InstallmentNumber | The activation context includes the first typed version of each immutable installment. |
| ODS | Repayment, RepaymentAllocation | Insert payment by loan/payment number and allocations by loan/payment/installment number | Signed posting, receipt, audit, temporal versions, dashboard revision and quarterly journal commit together. A repeated reference with identical arguments reuses the receipt. |
| ODS | OperationReceipt | Insert by OperationID and fill the response snapshot once in the same transaction | CommitmentAccepted or RepaymentPosted identifies the receipt by OperationID. Receipt contents and private references are excluded from attempt lookup. |
| ODS | OversightNote | Insert note or correction by NoteID | NoteAppended names the key. The note stores the target and optional correction link. Audit lookup omits note text. |
| ODS | DashboardSubmissionDay, DashboardFinancialDay, QuarterlyChange | Trigger insert/update by UTC day and append change by change_id | ControlChange records day/revision or journal ID and fact key in the source transaction. Signed writes carry the source correlation, person and login. The extract gets only the journal projection and approved facts. |
| ODS | TemporalCoverage | Build-only singleton/coverage start | Baseline cutover verifies parity and refuses a second initialization. Earlier versions cannot be reconstructed before coverage starts. |
| ODS | TemporalReaderBinding, DelegationSigner | Provision, replace or remove by exact MySQL login | Operator-only triggers capture both keys and the reader binding's user ID. Signer history includes the account only, including on rotation. |
| ODS | DelegationCheckout, DelegationPhase | Acquire/consume, prepare/finish, clear or expire by connection ID | Private MEMORY state verifies the connection and pending transaction. The resulting command captures the actor and correlation. Restart clears outstanding state. The technical prune records its count. Challenge, signature, prepared digest and key material are excluded from durable evidence. |
| ODS | DelegationActivity | Append by ActivityID | Permission matrix, role/asset and workflow reads record actor/login/context. Pruning records a login with a NULL human. Runtime cannot write the evidence directly. |
| ODS | BorrowerProfileHistory, LoanRequestHistory, RequestEvaluationHistory, FundingCommitmentHistory, LoanHistory, InstallmentHistory, RepaymentHistory, RepaymentAllocationHistory | Append by HistoryID and close the previous version | Source capture and delegation guards write each version in the source transaction. Typed fields, prior key, UTC interval, correlation and identities support as-of and predecessor queries. Readers use named bindings or signed Audit Trail and current scope. |
| ODS | AuditEvent, AuditChange | Append event by AuditEventID and changes by event/field | Success evidence commits with effects. Rejection/failure is recorded after rollback. Failed-attempt lookup requires an exact attempt context and returns a fixed safe projection. Audit sinks have no self-auditing triggers. |
| ODS | ControlChange | Append by ChangeID | Definer triggers write the approved fields in the source transaction. No runtime table grants or downstream evidence triggers. |
| Warehouse | activations, repayments | Insert/update/delete reconciled facts by loan or loan/payment number | Reporting's private DuckDB writer stages and reconciles with the ODS snapshot. Incremental keys resolve via seen_changes and the immutable ODS journal. The first batch is a full snapshot at its recorded cutoff. |
| Warehouse | batches, seen_changes, batch_quarters | Create batch by sequence/UUID and mark published, append seen change ID and batch/quarter totals | One transaction records source UUID/schema, cutoff, parent, counts, exact visible journal IDs, verified quarters and deltas. Replay keeps the same batch. |
| Warehouse | attempts | Append stage/outcome by batch UUID and UTC attempt time | Reporting records its effective OS user ID. Failure evidence stores the exception class and stage after rollback. Access follows ownership of the private warehouse directory. |
| Reporting | QuarterlyTotals, QuarterlyPublication | Replace quarter rows and advance singleton checkpoint | Each INSERT/DELETE and checkpoint update appends PublicationChange in the same transaction. The batch joins to verified quarter values and source range in DuckDB. BI grants expose PublishedQuarterly. |
| Reporting | PublicationChange | Append by change_id | Database triggers record quarter key or singleton key, batch, actual publisher login and time. The checkpoint also records predecessor and cutoff. No publisher or BI table access. |
| Registry | BuildRun, BuildStep, StoreVersion | Start/finalize run by BuildRunID, append by run/step or run/store | Isolated evaluator installer records tag, resolved SHA, environment, UTC times, script digests, outcomes and verified store versions. Application services have no build_admin access. |

## Lookup and cutover

The Audit Trail screen accepts the 32-hex attempt correlation from a caller response. The HTTP entry is `GET /audit-trail/attempt?context=<attempt_context_id>`. Both timeline and attempt lookup bind the exact search arguments and signed-in person to one MySQL connection. One active Administrator/Auditor role must have both all-request and all-loan read scope. An unknown correlation returns an empty list after authorization.

The lookup reads a projected database attempt first. If none exists it can read the matching retained Lending fallback entry after MySQL authorizes the request. Fallback identifies the application session and observation time. It has no database technical login. Repeated lookup does not append a success event or replay the original action. Local fallback retention follows the existing two-file rotation and host durability boundary. If MySQL cannot authorize the reader, local evidence stays private.

Control and publication capture begins when the hooks are installed. Prior release seeds, history and publication rows retain their original provenance. For an existing `5b414a3` candidate, drain Lending and Reporting, then install the one-time upgrade described in the [audit runbook](../Audit_Trail.md). The separate predecessor upgrade uses the same SQL during the integrated cutover.

## Executed acceptance cases

December 5, 2026, on isolated MySQL 8.0.46 sockets, private DuckDB files and loopback service ports. The source predecessor was `5b414a31f4a128025605c515095a0746f94bf83f`.

| Case | Observation |
| --- | --- |
| AC-40 | The temporal harness compared all 64 source columns in all eight mirrors. It verified 44 baseline rows, exact half-open boundaries including timestamp ties, a killed writer, a failed capture and a MySQL restart. The signed lifecycle matched all eight production mirrors to a successful event by login, person or technical worker, correlation and time. |
| AC-41 | A catalogue deployer inserted, renamed and deleted a preset and revised a field limit. Each committed write produced one keyed change. Forcing capture to fail preserved the previous limit and audit count. Grant revocation blocked the next edit. Reader binding and signer provisioning captured only approved fields. The signed repayment also matched the journal key and dashboard-day revision to its original person and correlation. |
| AC-41, reporting | The quarterly runner reconciled three selected quarters. One incremental publication captured three deletions, three insertions and one checkpoint under the publishing login. The runner verified prior reporting state after failure and exact replay with zero added change rows. The warehouse retained sanitized failed attempts keyed by batch. |
| AC-42 | Chromium tested Administrator/Auditor values, redaction, paging, date bounds, a predecessor before the window, NULL transitions and as-of detail. Revocation between pages cleared the displayed data. The Auditor's attempt lookup displayed the safe reason and loan key without the private payment reference. |
| AC-43 | A forced post-write allocation failure left no new business, receipt, temporal or successful audit rows. After Lending restart, authorized lookup returned the original MySQL failure and a separate fallback-only outage attempt. Repeated lookup returned one observation. Revoked and out-of-scope callers received a denial. Database and filesystem evidence identified the same outage and subsequent recovery. |
| AC-44 | Signed writes recorded the person and session login. The role mapping ran under a definer different from the runtime login. Missing/invalid, reused, expired, cross-connection and mismatched proofs were denied. A valid proof lost authority after grant revocation. Assessment, scheduled delinquency, expiry and pruning retained their technical identities. Both all-scope grants were required for an audit asset to appear in the role mapping. |
| AC-45 | The borrower received a committed 202 warning and resumed the original assessment. A real lock timeout retried once to one payment. Three blocked attempts stopped with zero financial effects. The caller received stable 422, 403, scope-masked 404, 409 and critical 503 outcomes, with correlated protected telemetry. |
| Cutover | The standalone upgrade preserved the original signed candidate's populated ODS and published rows, removed the unsigned reader and refused a second invocation. Existing release rows retain their original audit coverage. |

From the repository root, with the MySQL binaries, Python dependencies and Playwright environment used by the existing service tests:

```sh
python tests/temporal/run.py --mysql-home "$(dirname "$(dirname "$MYSQLD_BIN")")" --port 29461 --with-repayment
python tests/identity/live.py --upgrade
python tests/audit_trail/control_capture.py
python tests/audit_trail/live.py
python tests/observability/lending_outcomes.py
python tests/services/live.py
python tests/reporting/live_quarterly.py
python tests/audit_trail/upgrade.py
python -m unittest discover -s tests/entitlements -p test_console.py -v
```

For the exact-tag evaluator, `python tests/release/candidate.py <local-scratch-tag> <full-commit>` checks the live inventory, three stamped stores and the integrated predecessor upgrade. Physical model exports and the acceptance workbook are maintained separately. Model owners need to include ODS `ControlChange` and reporting `PublicationChange`. The DuckDB table shapes are unchanged. Other read-only ODS screens retain the candidate's existing session-based or named-reader identity contracts.
