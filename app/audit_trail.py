"""Audit Trail request validation and route hooks for the shared console."""

from datetime import datetime
import json
from pathlib import Path
import re

PAGE_PATH = '/audit'
CHANGES_PATH = '/audit/changes'
AS_OF_PATH = '/audit/as-of'
POST_PATHS = frozenset((CHANGES_PATH, AS_OF_PATH))
ROW_LIMIT = 200
KEY_PARTS = {
    'BorrowerProfile': 1, 'LoanRequest': 1, 'RequestEvaluation': 1,
    'FundingCommitment': 1, 'Loan': 1, 'Installment': 2,
    'Repayment': 2, 'RepaymentAllocation': 3,
}
UINT64_MAX = (1 << 64) - 1


def reader_paths(setting):
    """Return a server-configured map of application user IDs to MySQL login paths."""
    value = json.loads(setting)
    if not isinstance(value, dict):
        raise ValueError('Audit reader configuration must be a JSON object')
    for user, path in value.items():
        positive_id(user)
        if not isinstance(path, str) or not re.fullmatch(r'[a-zA-Z0-9_.-]{1,64}', path):
            raise ValueError('Invalid audit reader login path')
    if len(set(value.values())) != len(value):
        raise ValueError('Each audit reader requires a distinct login path')
    return value


def page():
    return Path(__file__).with_name('audit_trail.html').read_text(encoding='utf-8')


def positive_id(value):
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', value):
        raise ValueError('Expected a positive ID')
    result = int(value)
    if result > UINT64_MAX:
        raise ValueError('ID out of range')
    return result


def utc_timestamp(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(
        r'[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?Z?', value
    ):
        raise ValueError('Expected a UTC timestamp')
    parsed = datetime.fromisoformat(value.removesuffix('Z'))
    if parsed.year < 1000:
        raise ValueError('Timestamp out of range')
    return parsed.isoformat(sep=' ', timespec='microseconds')


def search(path, data, *, user_id, query, literal):
    """Call a scoped reader using the authenticated session ID as a consistency check."""
    as_of = path == AS_OF_PATH
    allowed = {'request_id', 'table', 'key'}
    allowed.update({'at'} if as_of else {'from', 'until', 'technical_account', 'verified_user_id'})
    if path not in POST_PATHS or data.keys() - allowed:
        raise ValueError('Unsupported audit filters')

    request_id = data.get('request_id')
    if request_id is not None:
        request_id = positive_id(request_id)
    table, key = data.get('table'), data.get('key')
    if table is not None and (not isinstance(table, str) or table not in KEY_PARTS):
        raise ValueError('Unknown audit source table')
    if key is not None:
        if table is None or not isinstance(key, str) or len(key) > 62:
            raise ValueError('Record key requires a source table')
        parts = key.split('/')
        if len(parts) != KEY_PARTS[table]:
            raise ValueError('Wrong number of components in the record key')
        for part in parts:
            positive_id(part)
    if request_id is None and (table is None or key is None):
        raise ValueError('Enter a request ID or both table and key')

    values = [request_id, table, key]
    if as_of:
        at = utc_timestamp(data.get('at'))
        if at is None:
            raise ValueError('As-of time is required')
        values.append(at)
        procedure = 'sp_temporal_as_of'
    else:
        start, until = (utc_timestamp(data.get(key)) for key in ('from', 'until'))
        if start and until and until <= start:
            raise ValueError('Until must be after From')
        technical, verified = data.get('technical_account'), data.get('verified_user_id')
        if technical is not None and (
            not isinstance(technical, str) or not 1 <= len(technical) <= 288
            or not all(ch.isprintable() for ch in technical)
        ):
            raise ValueError('Invalid technical account')
        values.extend((start, until, technical, positive_id(verified) if verified is not None else None))
        procedure = 'sp_temporal_changes'

    args = ','.join(map(literal, values))
    rows = query(
        f'SET @ml_temporal_expected_user={positive_id(user_id)}, @ml_temporal_row_limit={ROW_LIMIT + 1}; '
        f'CALL {procedure}({args});'
    )
    return {'rows': rows[:ROW_LIMIT], 'truncated': len(rows) > ROW_LIMIT, 'limit': ROW_LIMIT}
