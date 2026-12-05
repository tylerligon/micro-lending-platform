# Lending identity deployment

Lending's HTTP session supplies the person. The database binds that person to the authenticated local MySQL login, correlation ID, operation, and every normalized argument, including optional values, targets, version numbers, amounts and ciphertext. The only signer is the backend. Requests obtain a database challenge on the exact socket connection used for the command. Each challenge lasts 30 seconds and can be used once. An HMAC signature from another account, another connection or another operation cannot authorize the command.

The delegated routines call the existing locking workflows. Those workflows resolve the acting role, enforce the current account status, permission, scope and transition, and commit effects and success audit together. Credit holds the same policy, borrower and request locks from preparation through finish. Both credit and submission preserve a private digest of the prepared values and the original Performance Schema transaction event. Each follow-up requires a fresh proof from the same actor and correlation. Committing, rolling back, replacing the transaction or editing the prepared variables invalidates the follow-up. Phase state is discarded after 30 seconds. Financial retries use a fresh proof and preserve the existing operation receipt and idempotency contract.

## Grants and installation order

1. Install the manifest through `055_oversight_notes.sql`, then `060_delegated_identity.sql`, followed by the ODS census. For the combined candidate, follow the [populated upgrade](Operational_Reports.md#upgrade) from Tyler’s ODS. It calls the delegation installer after the operational and assessment fragments. The delegation installer replaces five technical entry routines and preserves historical rows. The installer definer must be able to read `performance_schema.threads` and `performance_schema.events_transactions_current`. Enable the `transaction` instrument and the `events_transactions_current` consumer, and verify the runtime threads are instrumented.
2. Grant the following script sets to distinct, local MySQL users. Provision each privately and use the same schema substitution as the existing grant scripts.

   | Account example | Grant scripts | Lending environment prefix |
   | --- | --- | --- |
   | `console_operator` | `entitlements_console_grants.sql`, `lending_service_grants.sql` | `LENDING_` |
   | `borrower_gateway` | `borrower_intake_grants.sql` for intake | `LENDING_INTAKE_` |
   | `credit_gateway` | `credit_workflow_grants.sql`, `review_queue_grants.sql`, `lender_marketplace_grants.sql` | `LENDING_CREDIT_` |
   | `repay_gateway` | `repayment_grants.sql` | `LENDING_REPAYMENT_` |
   | `repayment_form_admin` | `repayment_form_grants.sql` | Private operator client |
   | `assessment_worker` | Worker entries in `borrower_intake_grants.sql` or `assessment_grants.sql` | `LENDING_ASSESSMENT_` |
   | `delinquency_worker` | `delinquency_worker_grants.sql` | `LENDING_DELINQUENCY_` |
   | `funding_expiry_worker` | `funding_expiry_grants.sql` | Separate worker credential |
   | `identity_pruner` | `delegation_maintenance_grants.sql` | Separate maintenance credential |

3. Before granting runtime access on a populated installation, retire the old direct writes and metadata reads. Applying the new files alone adds grants. The preferred cutover is new runtime users with only the listed grants, then account-lock the old users and verify their connections have drained. If retaining names, explicitly revoke legacy `EXECUTE` on direct business procedures and `sp_record_failure`, and revoke direct entitlement and workflow-policy `SELECT` from the console. Compare effective grants via `SHOW GRANTS`, including inherited roles. Database owner SQL and fixture calls remain administrative.
4. Bind a unique random 32-byte secret to each of the five signing accounts in private `DelegationSigner` provisioning. Use the exact `USER()` string (for example, `repay_gateway@localhost`) and pass the bytes with parameter binding. Configure the matching `DELEGATION_KEY_HEX`, `MYSQL_USER` and `MYSQL_PASSWORD` under the prefixes above, and set `MYSQL_UNIX_SOCKET` and `ENTITLEMENTS_DATABASE`. Keep the existing CLI login path for console reads and login. The delegation keys are independent of the financial envelope keys. No signer rows are needed for workers. To revoke a signer, remove its row. When reenabling a key binding, use a fresh key. Prune expired checkouts with the maintenance account.
5. Start Lending and run the focused regression below with fictional data. The protected role mapping is available via `GET /role-assets?role=Borrower` or `GET /role-assets` for all active roles, under the current `permission.manage` permission. The existing matrix and workflow-policy reads have the same delegation requirement.

On an incomplete deployment, keep traffic drained. Restore the pre-upgrade snapshot if the candidate received no writes and the schema needs reverting. If the candidate has received writes, prefer forward repair or a separately planned rollback that preserves the new business and audit rows. Rolling back to the old unsigned application requires explicitly reinstating the old grants and removing the eight `trg_delegated_*_history` triggers before allowing legacy writes. Retain the delegation activity table and the previously recorded evidence. Stop the signed runtime before switching grant sets.

## Mutation and failure coverage

| Paths | Evidence and failure behavior |
| --- | --- |
| Borrower profile, draft create/edit, submission, and resume | Intake signs each call. Ownership, metadata, and expected version are checked in the business routines. Prep failures leave no pending business effects. Successful submit and technical assessment are separately attributable under the linked context. After a post-commit interruption, Lending’s technical recovery loop scans for the same retained evaluation. The borrower can also retry it. |
| Review, contribution, activation, receipt retry and cancellation | The credit account signs prepare/calculate/finish or the cancellation. Current permissions are locked through credit finish. Financial idempotency follows the operation reference. Audit, schedules, commitments, loan activation and receipts roll back on transaction failure. The within-transaction eligibility denial retains its evaluation and denial evidence. Cancellations can emit coupled release events with the verified initiating person. |
| Repayment, allocation, settlement and repayment-triggered observation | The dedicated account signs the loan, amount, reference and supplied form revision, and the routine checks the loan's borrower and current `repayment.post` permission. Original rejection/rollback reasons and references are retained. Loan, repayment and allocation history verify the actor from the database checkout. |
| Oversight notes and manual delinquency | The console signs note text, target, correction and loan evaluation. Notes are append-only. Manual delinquency transitions record the initiating human. Timestamp-only observations have verified loan history even when there is no condition-transition event. |
| Role definitions, role assignment, permission and transition configuration | The console signs all configuration values and expected versions. The mutation acts only under the existing live permission. User creation and status change also have signed SQL entry points, without new HTTP routes. Installer password provisioning remains operator-only. |
| Assessment, expiration, daily observation, maintenance | Dedicated worker grants and database time. The worker entry points discard caller-set person variables. Pure background work has no human actor. Assessment, expiry and delinquency retain their existing service audit outcomes. Pruning records its technical login and count. |
| Proof and HTTP failures | An invalid proof is recorded as an unauthenticated denial under the actual login with a database-generated context. After verification, failures retain the signed actor and action context when rollback succeeds. Pre-database rejections and application-side cipher failures use signed failure recording when a session is known. A request without a session uses the anonymous failure routine. Disconnect, DB outage and failures of the audit store are subject to the existing telemetry fallback and uncertain-outcome handling. A client without an allowed grants path can be rejected by MySQL before the delegated routine, so those raw privilege failures are visible to the SQL caller rather than the business audit. |
| Other scoped reads and reporting | The role-to-asset mapping, entitlement matrix and workflow policy are delegated here. Other previously shipped scoped readers keep their private service connection and server session contract. The reporting port and evaluator assembly retain their separate extraction, publication and release responsibilities. |

Run with the existing test environment and MySQL 8 binaries.

```sh
MYSQLD_BIN=/path/to/mysqld MYSQL_CLIENT_BIN=/path/to/mysql python tests/identity/live.py
MYSQLD_BIN=/path/to/mysqld MYSQL_CLIENT_BIN=/path/to/mysql python tests/identity/live.py --upgrade
```

The combined evaluator initializes signing rows and writes their keys to its private output. Supply the corresponding keys using the approved runtime credential mechanism. Keep the new late SQL separate from the older `database/migrations/060_service_audit.sql` and the legacy optional local delegation pilot. For deterministic date fixtures that used a caller-set timestamp, test real signed calendar timing with dates relative to database time. Keep fixed historical calendar checks at the installer or lower-level routine boundary.
