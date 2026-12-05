"""On-demand evaluation and scoped current-state loan reports."""
from base64 import b64decode, urlsafe_b64encode
import binascii
import configparser
from contextlib import closing
from datetime import date
from decimal import Decimal
import hmac
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

import pymysql

from lending import LendingError, ROLE_HEADER, _call, _connect_setting, classify, fields, uint, wire

API = '/api/v1'
WORKLIST = API + '/installments'
EXCEPTIONS = API + '/delinquency'
DETAIL = re.compile(API + r'/loans/([1-9][0-9]{0,19})')
EVALUATE = re.compile(API + r'/admin/loans/([1-9][0-9]{0,19})/evaluate')
TOTALS = {
    WORKLIST: ('InstallmentCount', 'TotalRemaining'),
    EXCEPTIONS: ('LoanCount', 'TotalOverdue'),
}


def operation(method, path):
    """Return a stable route name for dispatch and telemetry."""
    if method == 'GET':
        if path in TOTALS:
            return path
        if DETAIL.fullmatch(path):
            return API + '/loans/{id}'
    if method == 'POST' and EVALUATE.fullmatch(path):
        return API + '/admin/loans/{id}/evaluate'
    return None


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise LendingError('INVALID_INPUT')
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise LendingError('INVALID_INPUT') from None
    if parsed.year < 1000:
        raise LendingError('INVALID_INPUT')
    return parsed


def _wire_row(row):
    result = {}
    for key, value in row.items():
        name = key[0].lower() + key[1:]
        if key in ('BorrowerID', 'LoanID'):
            value = str(value)
        elif isinstance(value, Decimal):
            value = format(value, '.2f')
        result[name] = wire(value)
    return result


def _cursor_signature(key, binding, payload):
    return hmac.digest(key, binding + b'\0' + payload, 'sha256')


def _cursor_key():
    try:
        key = bytes.fromhex(os.environ['LENDING_KEY_HEX'])
        if len(key) == 32:
            return hmac.digest(key, b'micro-lending/delinquency/cursor/v1', 'sha256')
    except (KeyError, ValueError):
        pass
    raise LendingError('DB_ERROR', 0)


def _decode_cursor(token, key, binding, worklist):
    length = 3 if worklist else 2
    if token is None:
        return [None] * length
    if not isinstance(token, str) or len(token) > 200:
        raise LendingError('INVALID_INPUT')
    try:
        raw = b64decode(token, altchars=b'-_', validate=True)
        payload, signature = raw[:-32], raw[-32:]
        if not hmac.compare_digest(signature, _cursor_signature(key, binding, payload)):
            raise ValueError
        position = json.loads(payload)
        if not isinstance(position, list) or len(position) != length:
            raise ValueError
    except (ValueError, TypeError, binascii.Error):
        raise LendingError('INVALID_INPUT') from None
    return [_date(position[0]), uint(position[1]), uint(position[2])] if worklist else [
        uint(position[0]), uint(position[1])]


def _report(conn, path, actor, role, data):
    worklist = path == WORKLIST
    optional = ('dueFrom', 'dueTo') if worklist else ('minDaysPastDue',)
    fields(data, optional=(*optional, 'borrowerID', 'loanID', 'limit', 'cursor'))
    filters = [uint(data[name]) if name in data else None for name in ('borrowerID', 'loanID')]
    if worklist:
        due_from, due_to = [_date(data[name]) if name in data else None for name in optional]
        if due_from and due_to and due_from > due_to:
            raise LendingError('INVALID_INPUT')
        filters.extend([due_from, due_to])
    else:
        minimum = uint(data.get('minDaysPastDue', 1), zero=True)
        if minimum > 2**31 - 1:
            raise LendingError('INVALID_INPUT')
        filters.append(minimum)
    limit = uint(data.get('limit', 25))
    if limit > 100:
        raise LendingError('INVALID_INPUT')
    binding = json.dumps([path, actor, role, [wire(v) for v in filters]]).encode()
    key = _cursor_key()
    after = _decode_cursor(data.get('cursor'), key, binding, worklist)
    procedure = 'sp_rq04_worklist' if worklist else 'sp_rq05_delinquency'
    result, = _call(conn, procedure, actor, role, *filters, *after, limit + 1)
    heading = result[0]
    totals = _wire_row({name: heading[name] for name in TOTALS[path]})
    items = [_wire_row({name: value for name, value in row.items()
                       if name != 'AsOf' and name not in TOTALS[path]})
             for row in result[:limit] if row['LoanID'] is not None]
    token = None
    if len(result) > limit:
        last = items[-1]
        position = [last['dueDate'], last['loanID'], last['installmentNumber']] if worklist else [
            last['daysPastDue'], last['loanID']]
        payload = json.dumps(position, separators=(',', ':')).encode()
        token = urlsafe_b64encode(payload + _cursor_signature(key, binding, payload)).decode('ascii')
    return {'asOf': wire(heading['AsOf']), 'items': items, 'totals': totals, 'nextCursor': token}


def dispatch(method, path, actor, role, data, *, context=None, connect=None):
    """Execute a matched route using the verified session actor and selected role."""
    actor = uint(actor)
    if not isinstance(role, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,15}', role):
        raise LendingError('ROLE_REQUIRED')
    evaluation = EVALUATE.fullmatch(path) if method == 'POST' else None
    detail = DETAIL.fullmatch(path) if method == 'GET' else None
    if evaluation or detail:
        fields(data)
        loan = uint((evaluation or detail)[1])
    if not operation(method, path):
        raise LendingError('UNKNOWN_TARGET')
    if context is not None and not re.fullmatch(r'[0-9A-Fa-f]{32}', context):
        raise LendingError('INVALID_INPUT')
    try:
        with closing(connect() if connect else _connect_setting('LENDING_MYSQL_CNF')) as conn:
            with conn.cursor() as cursor:
                cursor.execute("SET SESSION time_zone='+00:00', @ml_context=UNHEX(%s)", (context,))
                if not evaluation:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                    cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
            if evaluation:
                result, = _call(conn, 'sp_evaluate_delinquency', actor, role, loan)
                row = _wire_row(result[0])
                row['condition'] = row.pop('conditionCode')
                return row
            if detail:
                rows, schedule, repayments, allocations = _call(conn, 'sp_delinquency_loan', actor, role, loan)
                if not rows:
                    raise LendingError('INTEGRITY_FAILURE')
                summary = _wire_row(rows[0])
                as_of = summary.pop('asOf')
                return {'asOf': as_of, 'data': {'loan': summary, 'schedule': list(map(_wire_row, schedule)),
                        'repayments': list(map(_wire_row, repayments)), 'allocations': list(map(_wire_row, allocations))}}
            return _report(conn, path, actor, role, data)
    except pymysql.MySQLError as exc:
        raise classify(exc) from None
    except (OSError, KeyError, configparser.Error):
        raise LendingError('DB_ERROR', 0) from None


def handle(handler, session, *, error_type):
    """Use the common console session, CSRF gate and response handling."""
    query = urlsplit(handler.target).query
    roles = handler.headers.get_all(ROLE_HEADER) or ()
    try:
        if len(roles) != 1:
            raise LendingError('ROLE_REQUIRED')
        if handler.command == 'GET':
            params = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=6)
            if any(len(values) != 1 for values in params.values()):
                raise LendingError('INVALID_INPUT')
            data = {name: values[0] for name, values in params.items()}
        else:
            if query:
                raise LendingError('INVALID_INPUT')
            data = handler.body()
        payload = dispatch(handler.command, handler.path, session['user'], roles[0], data,
                           context=handler.db.context)
    except LendingError as exc:
        raise error_type(exc.code, exc.status, exc.number, exc.number in (2006, 2013)) from exc
    handler.reply(200, payload)
