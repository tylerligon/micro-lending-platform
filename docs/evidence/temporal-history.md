# Temporal history evidence

On December 1, 2026, the standalone and combined suites exited 0 on MySQL 8.0.46 for macOS arm64. Both used the working checkout based on `8fb8b54e7c7ae80ee922c5e77c63d0cc2a3b3f0b`. Each started and stopped its own socket-only server under a private temporary directory. The combined run used the real repayment procedure and allocation-completion trigger. [Executable checks](../../tests/temporal/run.py) · [Captured combined output](temporal-history-output.txt)

## Install and upgrade

Use the target ODS database and its existing MySQL build administrator. The schema, InnoDB business tables, role and permission seeds, `fn_action_context`, `sp_lock_policy`, and existing request guards must be installed. The tests also included the dashboard and quarterly source triggers. Retain the installation definer so MySQL can execute the capture and read routines.

For a populated upgrade, quiesce writers and drain open business transactions before starting the DDL. For a fictional historical demo, load the historical seed before cutover. For a new empty database, run cutover before accepting its first business write. The tested combined installation order follows.

1. Install the ODS through the reference, entitlement and workflow seeds. Import any preexisting fictional historical fixture at this point. If including Track A, install its repayment fragment next. The standalone run omitted Track A. [Repayment fragment](../../database/02_programmability/035_repayments.sql)
2. Create coverage and reader bindings, the eight typed mirrors, capture routines and triggers, and the private baseline routine. [050_temporal_capture.sql](../../database/02_programmability/050_temporal_capture.sql)
3. Install the private field projection. [051_temporal_attributes.sql](../../database/02_programmability/051_temporal_attributes.sql)
4. Install the consolidated change view, scope gate and two public readers. [052_temporal_reads.sql](../../database/02_programmability/052_temporal_reads.sql)
5. Run the baseline once. All eight source copies and the coverage marker commit in one transaction. A second call fails on the singleton key. Reopen writers after successful cutover and validation. [050_temporal_baseline.sql](../../database/migrations/050_temporal_baseline.sql)
6. Privately provision distinct, named local reader logins. Run the two EXECUTE grants and the installer-owned binding INSERT for the intended accounts. In the supplied fictional sample, `ta_admin@localhost` maps to User 5 and `ta_auditor@localhost` to User 6. Replace schema, principals and user IDs together for another deployment. Verify the exact `USER()` string on that connection. The tested readers have EXECUTE on `sp_temporal_changes` and `sp_temporal_as_of` only. [Executable grant sample](../../database/temporal_reader_grants.sql)

MySQL commits DDL individually. After a partial DDL installation, keep writers quiesced, inspect installed objects, and resume from the failed statement on the same revision or restore the pre-upgrade backup. After a failed baseline, the baseline transaction rolls back and can be retried once the failure is corrected. The cutover checks source types, collations, nullability and generated expressions against the live mirrors. The test added a source column and observed a refusal with zero coverage rows.

## How to reproduce

From the checkout root, run the comparison and either or both live commands. The Python standard library and the supplied MySQL distribution suffice. Each live command creates a private instance, two disposable databases, and ephemeral reader credentials. TCP and the X Plugin are disabled. The test harness never accepts a target database or an existing socket.

```sh
python3 tests/temporal/generate.py --check
python3 tests/temporal/run.py --mysql-home /private/tmp/mysql-8.0.46-macos15-arm64 --port 23439
python3 tests/temporal/run.py --mysql-home /private/tmp/mysql-8.0.46-macos15-arm64 --port 23438 --with-repayment
```

## Results

| Test | Observed result |
| --- | --- |
| Populated upgrade and empty install | Row counts in inventory order were 3 BorrowerProfile, 6 LoanRequest, 13 RequestEvaluation, 5 FundingCommitment, 2 Loan, 6 Installment, 4 Repayment and 5 RepaymentAllocation. All 64 source columns matched by type, nullability, collation and generated expression. All 44 source rows matched their typed mirror values, including financial envelopes and both virtual evaluation results. The upgrade preserved the original source and event/change records. Every upgraded row was BASELINE at the one coverage instant. Loading the same fixture after an empty cutover produced INSERT versions at load time. |
| Version and field boundaries | Two committed updates within one transaction set and cleared a request reason. At the first boundary Administrator saw `reviewed`. At the second the field was SQL NULL. The window starting at the second boundary returned the full `reviewed → NULL` change. A case-only purpose edit was visible. Changing one profile envelope produced precisely its field name and two masked values. |
| Ties, key changes and removal | The test temporarily replaced the capture clock function in its disposable schema with a past instant. Successive updates clamped to the same predecessor boundary. The first two closed versions had zero width and the as-of result contained the final value. The production clock ignored client `SET timestamp` and restored the caller's time zone. A permitted fixture key move produced a deletion and insertion at the same instant and correlation. A deleted profile disappeared as-of, then a real save on the reused key opened an INSERT version. |
| Atomicity and separately durable attempts | An independent Auditor still saw the original $100.00 while a writer held an uncommitted $99.99 commitment and version. Killing that connection restored the business and history rows. An explicit rollback restored a separate profile update. Injecting a failure on the history INSERT during `sp_save_profile` restored the source and reopened its predecessor through rollback. The failed context had one Failed event and zero committed profile versions. A separate unauthorized edit had one Denied event and zero request versions. Both attempts survived a real server restart. |
| Scoped reads and redaction | Admin and Auditor could follow request 101 across all eight tables. A record-only lookup of its shared borrower profile returned each field once. Admin could read the fictional terminal explanation. Auditor got NULL in the timeline and as-of projection. Raw mirrors, both internal views, bindings, original audit tables, direct history mutations and the baseline helper denied both readers. An unbound account, a borrower, a restricted auditor and an auditor with a revoked ALL permission were denied. A pre-coverage as-of call returned an explicit coverage error. |
| Existing business evidence and repayment | The profile command preserved its original event and correlation. A prepared submission produced a request version, evaluation version and original submission event sharing the prepared context. A $200 final payment on loan 502 produced one Repayment version, one RepaymentAllocation version, one Repaid Loan version, one original LoanCompleted event, one RepaymentPosted event and one quarterly repayment journal entry. The payment, allocation, loan and both audit events shared the command-generated correlation with no caller-supplied context. Exact replay preserved the counts. |

The combined run used the following Track A fragment SHA-256.

```text
3b49514a21e38f6eb7b087dd3a7b5422b36cb6aad7a3662dbfc61b3f3aea2fb7  database/02_programmability/035_repayments.sql
```

## History and read semantics

- Each mirror holds every typed business column. Separate history keys allow a business key to recur. The source's two virtual evaluation columns have matching frozen expressions in the mirror. Review changes to those expressions explicitly when migrating future history. The generator requires a reviewed column list for each table. Regenerate the checked-in SQL and run the live catalog and value checks for schema changes. [Generator](../../tests/temporal/generate.py)
- Each trigger samples database UTC and records `USER()`. Closing the prior version and writing the replacement share the business transaction. A unique open-marker key allows one current version or deletion marker per business key. A locking read finds the current predecessor even for a caller with an older read view. Record keys use slash-separated decimal components in primary-key order.
- Validity is `[ValidFrom, ValidTo)`. NULL end denotes an open version. A delete marker retains the old payload in the protected mirror and is excluded from as-of state. For a given key, clock regression clamps to the previous start. `HistoryID` orders tied versions within its source table. A time-only as-of returns the last applicable version at a tie. The change grid orders by UTC time, source table, version ID and field.
- These are capture-effective times. Readers see committed transactions. After a late commit an earlier effective time can acquire new evidence. The SQL reads do not promise a replay of what a separate session could have observed before that commit. BASELINE labels the state observed at cutover. Original business dates and seeded events retain their own meanings. A baseline row in the grid describes an initial observation and carries the installer login.
- The predecessor join occurs before the change-window filter. Null-safe binary comparison detects changes even when case-insensitive source collation would equate two text values. An INSERT starts from absence, including when it follows a deletion. The attribute grid omits internal evaluation markers and the evaluation's raw context bytes. Its metadata exposes the version correlation as a UUID.
- For a request timeline, loan children carry the request ID observed at write time. As-of child reads use the loan's covered parent at the requested time. A borrower profile is shared. Request-scoped reads associate it only with a request covered at the relevant instant. Looking up the profile by its own key returns one set of fields with NULL request root.
- Both read procedures accept a request ID or a table plus full record key. Changes additionally accept a half-open UTC window, exact technical actor and verified person filter. As-of requires a covered UTC instant. Role, user and ALL-scope grants are rechecked in the reader transaction. The result includes private field names when they changed, with NULL on both sides. Both readers suppress financial envelopes and unstructured evaluation reasons. Only Administrator receives terminal explanation text. The audit output has no contact, credential or token fields.
- A dedicated SQL login binding removes the need for a caller-supplied actor argument on these direct reads. It assumes independently provisioned named accounts on the bound host, with ordinary MySQL authentication. A shared web gateway needs FR-47 delegation. Write capture leaves `VerifiedUserID` NULL. A correlation can come from the command gateway, the reserved submission context, or a database-generated UUID. A legacy multi-step caller that supplies no shared context can receive independent identifiers. Matching on time alone would invent attribution.

The later [Audit Trail browser run](audit-trail.md) covers the signed-in web
reader, paging, field redaction and revocation. The notes below describe this
December 1 run.

## Acceptance still open

AC-40 has SQL evidence for all eight mirrors. Seeded inserts cover the financing objects whose production write paths are still under development. Live profile, request/submission and repayment checks supplement them. Review, funding and activation need their eventual command-path tests. Version rows prove technical account and correlation. Verified human attribution awaits FR-47.

AC-41 still needs a release-wide mutation inventory, including provisioning of the reader bindings and control tables in other stores. AC-42 has a protected SQL timeline and as-of reader. The Audit Trail screen, its paging, authenticated web calls and end-to-end revocation checks remain open. AC-43 has separate, restart-persistent database attempts for the exercised command failures. Service-side capture of rejected reader calls, unavailable-database fallback, alerting and deduplicated recovery still require integration. This suite did not run a warehouse publication or release-tag rehearsal.
