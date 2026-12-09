# Anuvik and Tyler’s release rehearsal

The [one-terminal launcher](Demo_Launcher.md) can perform the tagged build,
initial password setup and background process controls below. For example,
`bash demo.sh stop dashboard` and `bash demo.sh start dashboard` replace terminal
switching; `refresh` and `report` replace manual token-bearing curl commands.
After setting passwords and preparing the desired starting data, run
`bash demo.sh snapshot baseline`, then `bash demo.sh start`. After practice,
`bash demo.sh restore baseline` and `bash demo.sh start` return to the same
saved data and passwords. Snapshot/restore stop all demo processes first.

Build the [exact private candidate](Evaluator_Build.md) on a fresh socket-only
MySQL instance and start Lending, Dashboard and Reporting in separate terminals
using the [service setup](Service_Deployment.md). Use separate browser profiles
for the Borrower and Auditor so they can sign in concurrently. Keep their
credentials, cookies, CSRF headers and service secrets private.

The evaluator seed includes Borrower `demo1` (user 1), Lender `demo2` (user 2), Administrator `demo5`
(user 5), Auditor `demo6` (user 6), and active loan **501** owned by `demo1`.
Use the installer terminal from the evaluator build to provision initial application
passwords. The command checks active membership and records a redacted password
provisioning event. Keep the Lending runtime login in its own terminal.

### One-time demo password setup

After building the seeded ODS, run this from the installer environment at any
time before signing in. There is no need to provision each account beforehand:

```sh
bash build/setup_demo_passwords.sh --login-path "$MYSQL_LOGIN_PATH"
```

Use the installer's saved login path, the evaluator's `MYSQL_UNIX_SOCKET`,
`ENTITLEMENTS_DATABASE=micro_lending_midterm_demo` and an OpenSSL-backed
`PYTHON_BIN` supporting scrypt. The command uses the installer login even if
that shell also has `LENDING_MYSQL_USER` set. It does not change the parent
shell or the runtime services' credentials.

The command checks all four seeded identities and, for missing passwords, active role memberships,
then privately prompts twice for a 12–256-character password for each account
still using the fixture placeholder. Passwords are stored as salted scrypt
hashes, with the existing redacted provisioning audit. No default password,
plaintext password file or command-line password is created. If a private
terminal is unavailable, setup stops rather than echoing input.

**Rerunning is safe:** already-provisioned accounts are skipped without prompting
or rotating their passwords. If setup is interrupted, completed accounts remain
provisioned; rerun the same command to finish the others. The database is the
source of setup state, so there is no local marker file to lose. An unknown
credential format is not overwritten by demo setup. Concurrent changes cause
setup to stop rather than replacing the new credentials.

This initializes website passwords, not MySQL service credentials, and does
not start services, build a database, create users or change eligibility. In
particular, historical `demo1` may have delinquency and is used below for repayment.
The all-service launcher discussed separately is not installed by this helper.

The existing single-account command is still available, including for a
separately prepared fresh borrower:

```sh
"$PYTHON_BIN" app/provision_admin.py 1 --role Borrower --login-path "$MYSQL_LOGIN_PATH"
```

Unlike batch setup, this command reports an error if that account already has
a scrypt password. Neither mode resets an existing scrypt password.

| Step | Pass check |
| --- | --- |
| Both | Check all three `/healthz` endpoints. Refresh Reporting and record the current UTC quarter’s published repayment cents. For the fresh 2026-Q4 fixture, expect **45,000** cents. |
| Anuvik | Stop **Dashboard**. Keep Lending and Reporting up. Sign in at Lending’s `/borrower/repayment` as `demo1`, open loan **501**, and post **$25.00**. In a fresh fixture, receipt **501/3** allocates $25.00 to installment 2 and shows **$525.00** remaining. |
| Anuvik | Replay the same `POST /repayments` with the original loan, amount, reference and form revision in the same signed-in browser profile. Use the original request from the browser Network panel’s **Edit and Resend** or **Copy as fetch** in that tab. Expect the same 201 receipt and unchanged balance. A changed amount with the same reference returns 409. Record the receipt and reference locally. |
| Tyler | Restart Dashboard and sign in as `demo6`. On the current UTC day, open the **Repayments posted** drill-down and find the same loan and receipt. Check the audit and history rows below. Refresh Reporting and verify a **2,500-cent** increase. Refresh again and compare the complete published response, including batch ID and cutoff. |
| Tyler | Stop **Reporting**. Verify the signed-in daily dashboard and Lending session still respond. Restart Reporting with the same warehouse, then stop **Lending**. Verify Dashboard health and its static page still respond, its Lending-backed calls return 503, and Reporting can read the exact last publication. A new Reporting load returns 503. |
| Both | Restart Lending, sign in again, and confirm the dashboard and Reporting refresh recover. Recheck the published receipt total and record each process lifecycle outcome. |

Use the [refresh and publication commands](Service_Deployment.md#setup-and-start).

During the demo, point out that Reporting uses Lending’s private snapshot API,
which keeps the service boundary clear. Lending can also publish read-only views
and maintain a change journal. That approach can reduce latency and pagination
overhead for bulk reads.

For attribution, use the installer on the disposable ODS and substitute fresh receipt
IDs if you have already written to the fixture.

```sql
SELECT ActorUserID, TechnicalAccount, OccurredAt, HEX(ContextID) AS correlation,
       OperationID
FROM AuditEvent
WHERE EventType = 'RepaymentPosted' AND Outcome = 'Success' AND SubjectKey = '501/3';

SELECT VerifiedUserID, TechnicalAccount, ValidFrom, HEX(CorrelationID) AS correlation
FROM RepaymentHistory
WHERE LoanID = 501 AND RepaymentNumber = 3;

SELECT r.OperationID, r.CallerUserID, r.ActionCode, p.Amount
FROM Repayment p JOIN OperationReceipt r USING (OperationID)
WHERE p.LoanID = 501 AND p.RepaymentNumber = 3;
```

Pass requires one success event, one history row and one receipt. Both attribution
rows must carry user **1**, MySQL login `repay_gateway@localhost`, the same
correlation and database UTC timestamps within the rehearsal window. In a separate browser
session, verify an unauthorized caller cannot retrieve the owned loan or post a
repayment for it. For the wider submission → review → funding → payment flow, use
the [borrower, review and lender guides](Service_Deployment.md#setup-and-start)
and compare the resulting loan and repayment with the same dashboard/publication checks.

## Partner sign-off

| Reviewer | UTC date | Evidence and result |
| --- | --- | --- |
| Anuvik | Pending | Record payment, replay and receipt ID. |
| Tyler | Pending | Record process stops/restarts, database attribution and publication delta. |

[Independent automated observations](evidence/independent-rehearsal.md) are recorded
separately from the partner sign-off.
