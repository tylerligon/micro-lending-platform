"""Role-scoped operational reports served by Lending."""
from datetime import date, datetime
import json
import re
import secrets

from admin_console import ActionError, literal
from page_cursor import open_cursor, seal_cursor, utc

PAGE = '/operational-reports'
MONTHLY = '/reports/monthly'
PARTICIPATION = '/lender/participation'
WORKLIST = '/reports/installments'
DELINQUENCY = '/reports/delinquency'
DETAIL = re.compile(r'/loans/([1-9][0-9]{0,19})/schedule')
LISTS = (MONTHLY, PARTICIPATION, WORKLIST, DELINQUENCY)
COUNTS = {'TotalRows', 'TotalRepaymentCount', 'RepaymentCount', 'DistinctLoans',
          'InstallmentCount', 'CommitmentCount', 'LoanCount', 'OverdueInstallmentCount',
          'DaysPastDue', 'InstallmentNumber', 'RepaymentNumber'}


def route(path):
    if path in (*LISTS, PAGE):
        return path
    if DETAIL.fullmatch(path):
        return '/loans/schedule'
    return None


def day(value, *, month=False):
    if value is None:
        return None
    pattern = r'[0-9]{4}-[0-9]{2}' if month else r'[0-9]{4}-[0-9]{2}-[0-9]{2}'
    if not re.fullmatch(pattern, value):
        raise ValueError('Invalid UTC date')
    result = date.fromisoformat(value + '-01' if month else value)
    if result.year < 1000:
        raise ValueError('Invalid UTC date')
    return result


def interval(filters, names, *, month=False, required=False):
    start, end = (day(filters.pop(name, None), month=month) for name in names)
    if (required and (start is None or end is None)) or (start and end and start > end):
        raise ValueError('Invalid UTC interval')
    return start, end


def number(value, maximum=2**64-1, minimum=1):
    if value is None:
        return None
    if not re.fullmatch(r'[0-9]{1,20}', value) or not minimum <= int(value) <= maximum:
        raise ValueError('Invalid number')
    return int(value)


def database_datetime(value):
    # MySQL XML emits both native DATETIME text and UTC ISO text from derived rows.
    return datetime.fromisoformat(value).replace(tzinfo=None)


def wire(row):
    for name in ('AsOf', 'ActivatedAt', 'CompletedAt', 'PostedAt', 'LastEvaluatedAt',
                 'CreatedAt', 'AppliedAt', 'ReleasedAt', 'StateAt'):
        if row.get(name):
            row[name] = utc(database_datetime(row[name]))
    return {key: int(value) if key in COUNTS and value is not None else value
            for key, value in row.items()}



def make_reader():
    secret = secrets.token_bytes(32)

    def read(database, path, roles, query):
        if len(roles) != 1 or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,15}', roles[0]):
            raise ActionError('ROLE_REQUIRED', 403)
        if any(len(values) != 1 for values in query.values()):
            raise ValueError('Duplicate report filter')
        role = roles[0]
        filters = {key: values[0] for key, values in query.items()}

        def call(name, *args):
            arguments = ','.join(map(literal, (role, *args)))
            return database.query(f'CALL {name}({arguments});', result_sets=True)

        detail = DETAIL.fullmatch(path)
        if detail:
            before = number(filters.pop('beforePayment', None), 2**32-1)
            if filters:
                raise ValueError('Unsupported schedule filter')
            (summary,), schedule, payments, allocations = call('sp_report_loan_detail', number(detail[1]), before)
            loan = wire(summary)
            return {'asOf': loan.pop('AsOf'), 'loan': loan, 'schedule': list(map(wire, schedule)),
                    'repayments': list(map(wire, payments[:20])), 'allocations': list(map(wire, allocations)),
                    'nextBeforePayment': payments[19]['RepaymentNumber'] if len(payments) > 20 else None}

        limit = number(filters.pop('limit', '25'), 100)
        token = filters.pop('cursor', None)
        loan_token = filters.pop('loanCursor', None) if path == PARTICIPATION else None
        scope = (database.actor, role, path, sorted(filters.items()))

        def boundary(token, fields, kind='rows'):
            if token is None:
                return (None,) * len(fields)
            return tuple(convert(value) for convert, value in zip(
                fields, json.loads(open_cursor(secret, token, *scope, kind, max_encoded=120)), strict=True))

        def next_token(rows, keys, kind='rows'):
            if len(rows) <= limit:
                return None
            position = [rows[limit-1][key] for key in keys]
            return seal_cursor(secret, json.dumps(position, separators=(',', ':')), *scope, kind)

        if path == MONTHLY:
            args = interval(filters, ('monthFrom', 'monthTo'), month=True, required=True)
            routine, converters, ordering = 'sp_rq06_monthly', (day,), ('MonthUTC',)
            totals = ('TotalRows', 'TotalRepaymentCount', 'GrandTotalPrincipal')
        else:
            args = tuple(number(filters.pop(name, None)) for name in ('borrowerID', 'loanID'))
            if path == WORKLIST:
                args += interval(filters, ('dueFrom', 'dueTo'))
                routine, converters = 'sp_rq04_worklist', (day, number, number)
                ordering, totals = ('DueDate', 'LoanID', 'InstallmentNumber'), ('InstallmentCount', 'TotalRemaining')
            elif path == DELINQUENCY:
                args += (number(filters.pop('minDaysPastDue', None), 2**31-1, 0),)
                routine, converters = 'sp_rq05_delinquency', (number, number)
                ordering, totals = ('DaysPastDue', 'LoanID'), ('LoanCount', 'TotalOverdue')
            else:
                state = filters.pop('state', None)
                if state not in (None, 'Pending', 'Applied', 'Released'):
                    raise ValueError('Unsupported commitment state')
                args += (state, *interval(filters, ('committedFrom', 'committedTo')))
                routine, converters = 'sp_rq03_participation', (database_datetime, number)
                ordering = ('CreatedAt', 'CommitmentID')
                totals = ('CommitmentCount', 'PendingPrincipal', 'AppliedPrincipal', 'ReleasedPrincipal')
        if filters:
            raise ValueError('Unsupported report filter')

        position = boundary(token, converters)
        if path == PARTICIPATION:
            position += boundary(loan_token, (database_datetime, number), 'loans')
        rows, *extra = call(routine, *args, *position, limit+1)
        page = {'asOf': wire(rows[0])['AsOf'], 'totals': wire({name: rows[0][name] for name in totals}),
                'items': [wire({key: value for key, value in row.items() if key != 'AsOf' and key not in totals})
                          for row in rows[:limit] if row[ordering[0]] is not None],
                'nextCursor': next_token(rows, ordering)}
        if path == PARTICIPATION:
            loans, = extra
            page.update(loans=list(map(wire, loans[:limit])),
                        nextLoanCursor=next_token(loans, ('ActivatedAt', 'LoanID'), 'loans'))
        return page

    return read
