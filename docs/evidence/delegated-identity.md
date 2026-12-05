# FR-47 delegated database identity pilot

The December 2, 2026 pilot covers a borrower posting a repayment and an access administrator reading the role-to-asset map. Both paths ran against MySQL Community 8.0.46. The team proposes using a server-held signing key with a separate, least-privilege database login. Instructor acceptance of service delegation is pending under FRD §11.4. The pilot can be disabled by removing the gateway's signer binding and EXECUTE grants. The existing financial procedure, receipts and audit records survive that change.

## Contract for screens and lending

Import `post_repayment(actor, loan_id, amount, reference, *, context=None)` or `role_assets(actor, role, *, context=None)` from the [server module](../../app/delegated_identity.py). The route authenticates the session, verifies CSRF as appropriate and takes the integer actor ID from the server's session row. Pass the server's 32-hex-digit correlation ID to link the request, database events and timeline. The module creates one if omitted. The borrower action accepts an integer loan ID, an amount string and an idempotency reference. Its result is the original UTF-8 receipt string, beginning with the status code and a newline. A retry obtains a fresh proof and can reuse the business reference. The role-map read accepts a role-code **filter** and returns dictionaries with RoleCode, PermissionCode, Asset, Operation and ScopeCode. The caller needs the current permission.manage capability. The two seeded asset mappings cover the pilot operations.

The module has no HTTP dispatch of its own. The router can map `ValueError` to invalid input and classify `pymysql.MySQLError` through the console's existing error handler. A rejected proof is MySQL 1644 with the message `Permission denied`. Raw SQL, parameters, proof material and driver exceptions stay out of client responses and telemetry. The hooks open a dedicated local socket connection. A pool can supply an exclusively checked-out, clean autocommit PyMySQL connection to `DelegatedIdentity(connection, key)`. Its methods rotate the challenge before each call, consume all results, clear the checkout on return and close the connection on cleanup failure. The pool owns rollback and reset of any unrelated caller state before reuse.

## What MySQL verifies

1. An authorized gateway calls `sp_delegation_begin()`. A fresh 256-bit random challenge replaces the previous checkout for its physical connection. MySQL records the exact session `USER()`, `CONNECTION_ID()` and an absolute deadline 30 seconds after its UTC wall-clock sample. The protected checkout table uses MEMORY so consumption survives a client rollback and outstanding proofs disappear on a server restart.
2. The authenticated application signs the challenge and chosen action with HMAC-SHA-256. Both sides build an ASCII message from the uppercase hexadecimal challenge, decimal user ID, uppercase hexadecimal correlation, operation name and one uppercase hexadecimal SHA-256 per UTF-8 argument, separated by a vertical bar. Repayment signs the canonical decimal loan ID and the exact amount and reference strings. Role lookup signs the exact role filter. A different argument or operation requires a fresh proof. MySQL selects the acting role from the person's current Borrower-class memberships that grant repayment.post/OWN, including configured roles.
3. The public SQL wrapper selects the verification key through the session login and checks the MAC, checkout, argument binding and deadline. An atomic update consumes the challenge. The private verifier and key table have no runtime grants. A protected checkout row supplies verified attribution to the three repayment-related history triggers during execution. Session variables carry correlation only. A new checkout clears previous identity, and both SQL and Python clean up after use.
4. Repayment calls the existing `sp_post_repayment` with the verified user. It reacquires the policy lock and checks the current account, selected Borrower-class membership, repayment.post grant and ownership of the exact loan before writing or replaying a receipt. The read reacquires policy and checks permission.manage before returning current role mappings. Revocations committed before these checks take effect even on an already-issued proof. The deadline limits admission to an action. A verified action waiting on a business lock retains its audit attribution through completion.

The signing service is trusted to authenticate the session and select the actor. Possession of the database gateway credential alone is insufficient to mint a delegation. Possession of both the signing key and gateway credential has the signing service's authority. The proposed 30-second lifetime, signing method and trust boundary can be revisited without redesigning the lending transaction. As with the existing repayment clock, the local server uses normal SYSDATE wall-clock semantics.

## Installation

Use the ODS with the existing entitlement, repayment and temporal routines installed and the temporal baseline complete. The SQL fragment installs its four tables, six procedures, two functions, three attribution triggers and two reference rows. For the pilot alone, apply it once to that ODS. The integration build includes the fragment in its manifest. Reapplying the creation SQL to an installed schema is an error. [SQL fragment](../../database/02_programmability/060_delegated_identity.sql)

Create separate password-protected local MySQL accounts for `identity_gateway@localhost` and `identity_pruner@localhost` as the installer. Apply the five procedure grants to those exact accounts, substituting the chosen ODS for `micro_lending_dev` in the example. Use a definer with the referenced ODS privileges and access to `performance_schema.threads` for housekeeping. Give the gateway a fresh credential and exclude legacy actor-taking procedures, access to protected tables, and broad inherited roles from its grants. The cleaner only executes `sp_prune_delegations()`. [Grant statements](../../database/delegated_identity_grants.sql)

Generate a private random 32-byte key in your secret store and supply its 64 hex digits as `DELEGATION_KEY_HEX` to the authenticated application and the private provisioning step. Supply the matching `DELEGATION_DB_USER`, `DELEGATION_DB_PASSWORD`, `MYSQL_UNIX_SOCKET` and `ENTITLEMENTS_DATABASE` to the application. With the [pinned driver](../../reporting/requirements.txt) installed, this one-time owner-side command installs the key. It takes the installer password privately and does not overwrite an existing binding. Restrict database logs and backups that can contain private provisioning statements or key data.

```sh
python - <<'PY'
from getpass import getpass
import os
import pymysql

account = os.environ["DELEGATION_DB_USER"] + "@localhost"
key = bytes.fromhex(os.environ["DELEGATION_KEY_HEX"])
if len(key) != 32:
    raise ValueError("Expected 32 random bytes")
with pymysql.connect(unix_socket=os.environ["MYSQL_UNIX_SOCKET"],
                     database=os.environ["ENTITLEMENTS_DATABASE"],
                     user=input("ODS installer login: "), password=getpass("Installer password: "),
                     autocommit=True) as conn, conn.cursor() as cur:
    cur.execute("INSERT INTO DelegationSigner (TechnicalAccount,SigningKey) VALUES (%s,UNHEX(%s))",
                (account, key.hex()))
PY
```

Coordinate key rotation by updating that exact row privately and replacing the server-side secret. Existing proofs made with the old key fail their next verification. To run the technical-only job, call `sp_prune_delegations()` under the separate pruner login. It removes expired unused challenges and expired consumed checkouts from disconnected sessions. A consumed checkout on a live connection is retained for in-flight temporal capture. Each successful run records the technical login, a fresh correlation and the number removed.

## Executed evidence

Run the following from the project directory with both MySQL binaries and Python dependencies available. The suite initializes its own datadir and local socket under a temporary directory, disables TCP and builds `delegated_identity_test`. It seeds fictional borrowers 71 and 72, administrator 75 and an already funded $600 loan. No live assessment, review or funding command supplies that input. It waits through the configured expiry. [Sanitized MySQL output](delegated-identity-output.txt) · [Live assertions](../../tests/identity/live.py)

```sh
MYSQLD_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysqld \
MYSQL_CLIENT_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysql \
/private/tmp/cs437-quarterly-env/bin/python -u tests/identity/live.py
```

| Case | Observed result |
| --- | --- |
| Session login and definer | The authenticated write and its audit records report identity_gateway@localhost. The wrapper's routine definer was root@localhost in the disposable database. SHOW GRANTS returned four gateway procedure grants and one pruner grant in addition to USAGE. |
| One delegated settlement | Borrower 71 posted $600.00 to loan 4101. The three installments settled and outstanding principal became $0.00. A new proof with the same reference returned the original receipt. |
| Attribution on one correlation | RepaymentPosted has ActorUserID 71. LoanCompleted has ServiceActor RepaymentCompletion and InitiatingUserID 71. ActorUserID is NULL on the automated completion, as required by FRD §9.2. Both success events, the repayment history row, three allocation versions and the loan version identify the gateway. All five versions have VerifiedUserID 71. |
| Read and service identities | Administrator 75 read Borrower / repayment.post / Repayment / post repayment / OWN. The protected activity log retains 75, the gateway, the filter and correlation. Borrower 71 was denied. A separate identity_pruner@localhost call removed one expired checkout and retained a NULL person. |
| Invalid or stale delegation | Missing/invalid proof, altered user, role filter, action, context, amount, reference or loan, replay, different connection and a subsequent checkout on the same connection were rejected. Forged actor and role variables had no effect. The real 30-second deadline held with a changed client timestamp/time zone. A login with EXECUTE and no signer binding was denied. Key rotation invalidated an outstanding proof. Proof denials carried the technical login and no claimed human ID. |
| Current authority | Fixture-owner permission deletion, membership revocation and account deactivation after issuance each blocked the write. A valid signature for borrower 72 could not repay borrower 71's loan. Payment count remained zero across those denials. Revoking administrator membership after the read proof was issued also blocked the role lookup. A configured CampusBorrower role later posted an owned payment and appeared in the audit as the acting role. |
| Direct access | The gateway was denied a protected Loan update, history update, signer/checkout reads, raw posting, private verification and pruning. The pruner could not open a human checkout. |
| Reuse | The live suite alternated borrower and administrator on one physical connection, observed zero checkout rows after completed and denied operations and verified restoration of the previous opaque correlation. |

## Rollout still open

| Path | Current boundary and next integration work |
| --- | --- |
| Borrower forms and dashboards | The posting hook is delegated. Loan selection, form metadata reads, summary and drill-down routines have their own existing trusted gateway checks. Bind each protected read's target, filters, page and comparison context before migrating its runtime grant. |
| Audit Trail | The existing temporal readers bind individual named MySQL logins to a user. The delegated repayment supplies verified human attribution on new loan, repayment and allocation versions. Other writers, pre-pilot rows and attributes remain governed by their existing coverage. |
| Lending and assessment | Add operation-specific bindings for review, listings, contributions, cancellation, release, activation and the trusted assessment path. For multi-step transactions, establish identity once for the designated operation and verify each prepare/finish boundary on the same connection. Distinguish scheduled expiry from user-triggered automation. |
| Account, profile, request and administration | Migrate account/status, membership and permission changes, profile edits, draft/submission, workflow configuration and protected administrative reads. Inventory the rest of the assets and grants. |
| Release and reporting | Retire or isolate legacy actor-accepting runtime grants as their callers migrate. Extraction and publication keep their separate store-specific identities. Instructor decision, deployment provisioning, full mutation/attempt coverage and final tagged verification remain open. |
