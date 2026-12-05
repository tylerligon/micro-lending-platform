# Anuvik and Tyler’s release rehearsal

Build the [exact private candidate](Evaluator_Build.md) on a fresh socket-only
MySQL instance and start Lending, Dashboard and Reporting in separate terminals
using the [service setup](Service_Deployment.md). Use separate browser profiles
for the Borrower and Auditor so they can sign in concurrently. Keep their
credentials, cookies, CSRF headers and service secrets private.

The evaluator seed includes Borrower `demo1` (user 1), Administrator `demo5`
(user 5), Auditor `demo6` (user 6), and active loan **501** owned by `demo1`.
On the disposable evaluator’s passwordless bootstrap socket, set an initial
password for `demo1` as below. Use the existing
`app/provision_admin.py 6 --role Auditor` with the **installer** login path
for `demo6`. The direct borrower setup is for the fictional fixture.

```sh
"$PYTHON_BIN" - <<'PY'
from contextlib import closing
from getpass import getpass
import os
import sys

import pymysql

sys.path.insert(0, 'app')
from security import hash_password

password = getpass('New fictional Borrower password: ')
if not password or password != getpass('Confirm password: '):
    raise SystemExit('Passwords are empty or differ')
with closing(pymysql.connect(unix_socket=os.environ['MYSQL_UNIX_SOCKET'],
                            user='root', database='micro_lending_midterm_demo')) as db:
    with db.cursor() as cursor:
        cursor.execute("""UPDATE `User` SET PasswordHash=%s
            WHERE UserID=1 AND LoginName='demo1' AND PasswordHash='fixture-not-a-login'""",
            (hash_password(password),))
        if cursor.rowcount != 1:
            raise SystemExit('Expected an untouched fictional Borrower')
    db.commit()
PY
```

| Step | Pass check |
| --- | --- |
| Both | Check all three `/healthz` endpoints. Refresh Reporting and record the current UTC quarter’s published repayment cents. For the fresh 2026-Q4 fixture, expect **45,000** cents. |
| Anuvik | Stop **Dashboard**. Keep Lending and Reporting up. Sign in at Lending’s `/borrower/repayment` as `demo1`, open loan **501**, and post **$25.00**. In a fresh fixture, receipt **501/3** allocates $25.00 to installment 2 and shows **$525.00** remaining. |
| Anuvik | Replay the same `POST /repayments` with the original loan, amount, reference and form revision in the same signed-in browser profile. Use the original request from the browser Network panel’s **Edit and Resend** or **Copy as fetch** in that tab. Expect the same 201 receipt and unchanged balance. A changed amount with the same reference returns 409. Record the receipt and reference locally. |
| Tyler | Restart Dashboard and sign in as `demo6`. On the current UTC day, open the **Repayments posted** drill-down and find the same loan and receipt. Check the audit and history rows below. Refresh Reporting and verify a **2,500-cent** increase. Refresh again and compare the complete published response, including batch ID and cutoff. |
| Tyler | Stop **Reporting**. Verify the signed-in daily dashboard and Lending session still respond. Restart Reporting with the same warehouse, then stop **Lending**. Verify Dashboard health and its static page still respond, its Lending-backed calls return 503, and Reporting can read the exact last publication. A new Reporting load returns 503. |
| Both | Restart Lending, sign in again, and confirm the dashboard and Reporting refresh recover. Recheck the published receipt total and record each process lifecycle outcome. |

Use the [refresh and publication commands](Service_Deployment.md#setup-and-start).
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

SELECT COUNT(*) AS receipt_count
FROM OperationReceipt
WHERE CallerUserID = 1 AND OperationID = 2005;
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
