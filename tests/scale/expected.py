"""Reference results calculated from fixture rows without executing SQL."""

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from fixture import money, plus_months


def unpaid(fixture):
    paid = defaultdict(lambda: Decimal("0.00"))
    for loan, _, number, allocated in fixture["RepaymentAllocation"]:
        paid[loan, number] += allocated
    balances = defaultdict(list)
    for loan, number, due, scheduled in fixture["Installment"]:
        balances[loan].append((due, scheduled - paid[loan, number]))
    return balances


def overdue(fixture, balances, params):
    borrowers = {row[0]: row[1] for row in fixture["LoanRequest"]}
    result = []
    for loan, request, _, state, _, _, observed_at in fixture["Loan"]:
        if state != "Active":
            continue
        installments = balances[loan]
        late = [(due, amount) for due, amount in installments if due < params["as_of"] and amount > 0]
        if not late:
            continue
        oldest = min(due for due, _ in late)
        days = (params["as_of"] - oldest).days
        if days >= params["min_days"]:
            result.append((loan, borrowers[request], observed_at, sum(amount for _, amount in installments),
                           sum(amount for _, amount in late), len(late), oldest, days))
    grand_total = sum(row[4] for row in result)
    return tuple((*row, len(result), grand_total) for row in sorted(result, key=lambda row: (-row[7], row[0])))


def funding(fixture, balances, params):
    active_users = {row[0]: row[3] for row in fixture["User"] if row[6] == "Active"}
    borrowers = {row[0]: row[1] for row in fixture["LoanRequest"]}
    blocked = {
        borrowers[request] for loan, request, _, state, _, _, _ in fixture["Loan"]
        if state == "Active" and any(due < params["as_of"].date() and amount > 0
                                    for due, amount in balances[loan])
    }
    approved = {row[1]: row[12] for row in fixture["RequestEvaluation"] if row[10] == "Approve"}
    pending = defaultdict(lambda: Decimal("0.00"))
    for _, request, _, _, amount, state, *_ in fixture["FundingCommitment"]:
        if state == "Pending":
            pending[request] += amount
    result = []
    for request, borrower, purpose, principal, term, policy, state, _, _, deadline, *_ in fixture["LoanRequest"]:
        if (state != "OpenFunding" or policy != "D1" or borrower not in active_users
                or borrower == params["actor"] or borrower in blocked or request not in approved
                or deadline <= params["as_of"] or (deadline, request) <= (params["after_time"], params["after_id"])
                or term != params["term"] or not params["minimum"] <= principal <= params["maximum"]
                or principal <= pending[request]):
            continue
        cents = int(principal * 100)
        largest = money(cents - cents // term * (term - 1))
        result.append((request, active_users[borrower], purpose, principal, term, largest, approved[request],
                       deadline, pending[request], principal - pending[request]))
    return tuple(sorted(result, key=lambda row: (row[7], row[0]))[:50])


def monthly(fixture, params):
    first, last = params["first"], params["last"]
    grouped = defaultdict(list)
    for loan, _, _, amount, posted in fixture["Repayment"]:
        month = posted.date().replace(day=1)
        if first <= month <= last and posted <= params["as_of"]:
            grouped[month].append((loan, amount))
    total_count = sum(map(len, grouped.values()))
    grand_total = sum(amount for group in grouped.values() for _, amount in group)
    running = Decimal("0.00")
    result = []
    month = first
    while month <= last:
        entries = grouped[month]
        count = len(entries)
        total = sum((amount for _, amount in entries), Decimal("0.00"))
        average = (total / count).quantize(Decimal(".01"), rounding=ROUND_HALF_UP) if count else None
        running += total
        result.append((month, count, len({loan for loan, _ in entries}), total, average,
                       running, total_count, grand_total))
        month = plus_months(month, 1)
    return tuple(result)


def results(fixture, cases):
    balances = unpaid(fixture)
    readers = {"funding": lambda params: funding(fixture, balances, params),
               "overdue": lambda params: overdue(fixture, balances, params),
               "monthly": lambda params: monthly(fixture, params)}
    return {name: readers[report](params) for name, (report, params) in cases.items()}
