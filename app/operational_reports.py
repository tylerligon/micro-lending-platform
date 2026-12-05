"""Authenticated ODS reports RQ-06 and RQ-07 for the shared console."""

import base64
import binascii
from datetime import date, datetime, time, timedelta
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
from urllib.parse import parse_qs, urlsplit

from audit_trail import utc_timestamp
from lending import Lending, LendingError, ROLE_HEADER, _call, fields, uint, wire

PAGE = '/operational-reports'
MONTHLY = '/reports/monthly'
QUEUE = '/review-queue'
REVIEW_INPUTS = re.compile(r'/review-queue/([1-9][0-9]{0,19})')
CURSOR_KEY = secrets.token_bytes(32)


def operation(path):
    if path in (PAGE, MONTHLY, QUEUE):
        return path
    if REVIEW_INPUTS.fullmatch(path):
        return '/review-queue/{id}'
    return None


def matches(method, path):
    return method == 'GET' and operation(path) is not None


def month(value):
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}', value) or value < '1000-01':
        raise ValueError('Expected YYYY-MM')
    return date.fromisoformat(value + '-01')


def submission_bound(value, *, through=False):
    if value is None:
        return None
    if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        day = date.fromisoformat(value)
        if day.year < 1000:
            raise ValueError('Date out of range')
        return datetime.combine(day, time.max if through else time.min)
    bound = datetime.fromisoformat(utc_timestamp(value))
    # MySQL DATETIME(6) has microsecond resolution. Timestamp end filters are exclusive.
    return bound - timedelta(microseconds=1) if through else bound


def cursor_token(scope, position):
    body = json.dumps(position, separators=(',', ':')).encode()
    signature = hmac.digest(CURSOR_KEY, scope + body, 'sha256')
    return base64.urlsafe_b64encode(signature + body).rstrip(b'=').decode()


def cursor_position(scope, token):
    if token is None:
        return None
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,240}', token):
        raise ValueError('Invalid cursor')
    signed = base64.urlsafe_b64decode(token + '=' * (-len(token) % 4))
    signature, body = signed[:32], signed[32:]
    if not hmac.compare_digest(signature, hmac.digest(CURSOR_KEY, scope + body, 'sha256')):
        raise ValueError('Invalid cursor')
    return json.loads(body)


def report(service, path, actor, role, params, *, context=None):
    actor = uint(actor)
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,15}', role or ''):
        raise LendingError('ROLE_REQUIRED')
    detail = REVIEW_INPUTS.fullmatch(path)
    if detail:
        fields(params)
        request = uint(detail[1])

        def read_inputs(conn, _context):
            records, = _call(conn, 'sp_rq07_review_inputs', actor, role, request)
            if not records:
                raise LendingError('UNKNOWN_TARGET')
            record = records[0]
            record['RequestID'] = str(record['RequestID'])
            for field, label in (('SubmittedIncomeCipher', 'SubmittedIncome'),
                                 ('SubmittedObligationsCipher', 'SubmittedObligations')):
                envelope = record.pop(field)
                record[label] = service.money.decrypt(envelope, request, field) if envelope is not None else None
            return {'asOf': record.pop('AsOf'), 'data': record}

        return wire(service.run(actor, 'ReviewInputs', context, read_inputs))

    monthly = path == MONTHLY
    filter_names = ('monthFrom', 'monthTo') if monthly else ('category', 'submittedFrom', 'submittedTo')
    fields(params, filter_names if monthly else (), (*filter_names, 'limit', 'cursor'))
    limit = uint(params.get('limit', '25'))
    if limit > 100:
        raise LendingError('INVALID_INPUT')
    filters = [params.get(name) for name in filter_names]
    scope = hashlib.sha256(json.dumps([actor, role, path, *filters]).encode()).digest()
    try:
        position = cursor_position(scope, params.get('cursor'))
        if monthly:
            first, last = map(month, filters)
            if first > last:
                raise ValueError('Reversed interval')
            args = (first, last, date.fromisoformat(position) if position else None)
        else:
            category, start, end = filters
            start, end = submission_bound(start), submission_bound(end, through=True)
            if (category not in (None, 'PendingReview', 'OpenFunding')
                    or (start is not None and end is not None and start > end)
                    or (end is not None and end.year < 1000)):
                raise ValueError('Invalid queue filter')
            entered, request = position if position else (None, None)
            args = (category, start, end, utc_timestamp(entered), request)
    except (ValueError, binascii.Error, OverflowError):
        raise LendingError('INVALID_INPUT') from None

    routine = 'sp_rq06_monthly' if monthly else 'sp_rq07_review_queue'
    action = 'MonthlyRepaymentReport' if monthly else 'ReviewQueue'
    records, = service.run(actor, action, context, lambda conn, _:
                           _call(conn, routine, actor, role, *args, limit + 1))
    summary = records[0]
    totals = {'TotalRows': summary['TotalRows']}
    if monthly:
        totals.update({key: summary[key] for key in ('TotalRepaymentCount', 'GrandTotalPrincipal')})
    items = [{key: value for key, value in row.items() if key not in totals and key != 'AsOf'}
             for row in records[:limit] if row['MonthUTC' if monthly else 'RequestID'] is not None]
    if not monthly:
        for row in items:
            for key in ('RequestID', 'BorrowerID'):
                row[key] = str(row[key])
    next_cursor = None
    if len(records) > limit:
        last_item = wire(items[-1])
        position = last_item['MonthUTC'] if monthly else [last_item['StateEnteredAt'], last_item['RequestID']]
        next_cursor = cursor_token(scope, position)
    return wire({'asOf': summary['AsOf'], 'items': items, 'totals': totals, 'nextCursor': next_cursor})


def handle(http, session=None, *, error_type):
    """Route hook. The shared console supplies the authenticated session for data GETs."""
    if http.path == PAGE:
        html = Path(__file__).with_name('operational_reports.html').read_text(encoding='utf-8')
        http.reply(200, html, 'text/html; charset=utf-8')
        return
    roles = http.headers.get_all(ROLE_HEADER) or ()
    if len(roles) != 1:
        raise error_type('ROLE_REQUIRED', 403)
    try:
        query = parse_qs(urlsplit(http.target).query, keep_blank_values=True,
                         strict_parsing=True, max_num_fields=5)
        if any(len(values) != 1 for values in query.values()):
            raise ValueError('Repeated filter')
    except ValueError:
        raise error_type('INVALID_INPUT', 422) from None
    try:
        result = report(Lending.from_env(), http.path, session['user'], roles[0],
                        {key: values[0] for key, values in query.items()}, context=http.db.context)
    except LendingError as exc:
        raise error_type(exc.code, exc.status, exc.number) from exc
    http.reply(200, result)
