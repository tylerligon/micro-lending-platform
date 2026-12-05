"""Deterministic fictional ODS rows. Load before workflow triggers and temporal cutover."""

from calendar import monthrange
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from random import Random

AS_OF = datetime(2026, 11, 1)
START = datetime(2025, 8, 1)
BORROWERS = 24_000
REQUESTS = 30_000
LOANS = 16_000
LENDER = BORROWERS + 1
REVIEWER = BORROWERS + 2
PAYLOAD = b"fictional-inert-payload" * 3
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


def plus_months(date, number):
    year, month = divmod(date.year * 12 + date.month - 1 + number, 12)
    return date.replace(year=year, month=month + 1,
                        day=min(date.day, monthrange(year, month + 1)[1]))


def money(cents):
    return Decimal(cents).scaleb(-2)


COLUMNS = {
    "User": "UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash,AccountStatus,CreatedAt",
    "BorrowerProfile": "UserID,MonthlyIncomeCipher,ExternalObligationsCipher,UpdatedAt",
    "LoanRequest": "RequestID,BorrowerID,Purpose,Principal,InstallmentCount,PolicyCode,RequestState,"
                   "CreatedAt,SubmittedAt,FundingDeadlineAt,TerminalReason,SubmittedIncomeCipher,"
                   "SubmittedObligationsCipher",
    "RequestEvaluation": "EvaluationID,RequestID,EvaluationKind,AttemptNumber,EvaluatedAt,"
                         "PlatformBurdenCipher,NoDelinquencyPass,AffordabilityPass,CompletedAt,"
                         "AdministratorID,Decision,Reason,DecidedAt,ContextID",
    "OperationReceipt": "OperationID,CallerUserID,OperationReference,ActionCode",
    "FundingCommitment": "CommitmentID,RequestID,OperationID,EvaluationID,Amount,CommitmentState,"
                         "CreatedAt,AppliedAt,ReleasedAt",
    "Loan": "LoanID,RequestID,ActivatedAt,LoanState,CompletedAt,ObservedCondition,LastEvaluatedAt",
    "Installment": "LoanID,InstallmentNumber,DueDate,ScheduledPrincipal",
    "Repayment": "LoanID,RepaymentNumber,OperationID,Amount,PostedAt",
    "RepaymentAllocation": "LoanID,RepaymentNumber,InstallmentNumber,AllocatedPrincipal",
}


def generate(seed):
    rng = Random(seed)
    rows = defaultdict(list)
    for user in range(1, REVIEWER + 1):
        status = "Restricted" if user <= BORROWERS and user % 41 == 0 else "Active"
        rows["User"].append((user, f"scale-{user}", f"Fictional Person {user}", f"Alias {user}",
                             PAYLOAD, "!disabled", status, START))
        if user <= BORROWERS:
            rows["BorrowerProfile"].append((user, PAYLOAD, PAYLOAD, START))

    def evaluation(request, kind, when, decision=None):
        key = len(rows["RequestEvaluation"]) + 1
        rows["RequestEvaluation"].append(
            (key, request, kind, int(kind != "Submission"), when, PAYLOAD, 1,
             int(decision != "Reject"), when, REVIEWER if decision else None, decision,
             "Fictional review decision." if decision else None, when if decision else None,
             key.to_bytes(16, "big")))
        return key

    def receipt(caller, action):
        key = len(rows["OperationReceipt"]) + 1
        rows["OperationReceipt"].append((key, caller, f"scale-{key}", action))
        return key

    for request in range(1, REQUESTS + 1):
        borrower = (request - 1) % BORROWERS + 1
        if request <= LOANS:
            state = "Funded"
            approved = START + DAY * rng.randrange((AS_OF - START).days - 1)
        elif request <= 25_000:
            state = "OpenFunding"
            approved = AS_OF + DAY * rng.randrange(-17, 0) + HOUR * rng.randrange(24)
        else:
            state = ("Draft", "PendingReview", "Rejected", "Expired", "Cancelled")[request % 5]
            approved = AS_OF - DAY * rng.randrange(22, 40)

        term = rng.choice((3, 6))
        principal = rng.randrange(10000, 200001)
        draft = state == "Draft"
        deadline = approved + 14 * DAY if state in ("Funded", "OpenFunding", "Expired") else None
        submitted = approved - DAY
        rows["LoanRequest"].append(
            (request, borrower, f"Fictional project {request} " + "x" * 96, money(principal), term,
             None if draft else "D1", state, submitted - DAY, None if draft else submitted, deadline,
             "Fictional closed request." if state in ("Rejected", "Cancelled", "Expired") else None,
             None if draft else PAYLOAD, None if draft else PAYLOAD))
        if not draft:
            evaluation(request, "Submission", submitted)
        if deadline or state == "Rejected":
            evaluation(request, "Review", approved, "Reject" if state == "Rejected" else "Approve")

        if state == "Funded" or (state == "OpenFunding" and request % 3 == 0):
            operation = receipt(LENDER, "CommitFunding")
            funding = evaluation(request, "Funding", approved + HOUR)
            applied = state == "Funded"
            rows["FundingCommitment"].append(
                (operation, request, operation, funding, money(principal if applied else principal // 3),
                 "Applied" if applied else "Pending", approved + HOUR,
                 approved + HOUR if applied else None, None))
        if state != "Funded":
            continue

        activated = approved + HOUR
        paid_count = 0
        paid = overdue = 0
        last_payment = None
        for number in range(1, term + 1):
            due = plus_months(activated.date(), number)
            scheduled = principal // term + (principal % term if number == term else 0)
            rows["Installment"].append((request, number, due, money(scheduled)))
            if due >= AS_OF.date():
                continue
            # Allocate oldest first: regular, partial, or stopped payment histories.
            draw = rng.randrange(100)
            amount = scheduled if not overdue and draw < 91 else scheduled // 2 if not overdue and draw < 96 else 0
            overdue += scheduled - amount
            if amount:
                paid += amount
                paid_count += 1
                posted = datetime.combine(due, datetime.min.time()) + 12 * HOUR
                last_payment = posted
                operation = receipt(borrower, "PostRepayment")
                rows["Repayment"].append((request, paid_count, operation, money(amount), posted))
                rows["RepaymentAllocation"].append((request, paid_count, number, money(amount)))
        rows["Loan"].append(
            (request, request, activated, "Repaid" if paid == principal else "Active",
             last_payment if paid == principal else None, "Delinquent" if overdue else "Current", AS_OF))
    return rows


def load(conn, fixture):
    with conn.cursor() as cursor:
        cursor.execute("START TRANSACTION")
        for table, columns in COLUMNS.items():
            values = fixture[table]
            placeholders = ",".join(["%s"] * len(values[0]))
            statement = f"INSERT INTO `{table}` ({columns}) VALUES ({placeholders})"
            cursor.executemany(statement, values)
    conn.commit()
