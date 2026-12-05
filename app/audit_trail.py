"""Validate, scope and page the Lending Audit Trail read."""
from datetime import datetime, timezone
import json
import re
import secrets

from page_cursor import make_cursor, open_cursor, read_cursor, seal_cursor, utc


KEY_WIDTHS = {
    'BorrowerProfile': (64,), 'LoanRequest': (64,), 'RequestEvaluation': (64,),
    'FundingCommitment': (64,), 'Loan': (64,), 'Installment': (64, 16),
    'Repayment': (64, 32), 'RepaymentAllocation': (64, 32, 16),
}
SEARCH_FIELDS = ('requestId', 'table', 'recordKey', 'from', 'until', 'at', 'actorId', 'technicalAccount')


def identifier(raw, bits=64):
    if not re.fullmatch(r'[1-9][0-9]{0,19}', raw) or int(raw) >= 2**bits:
        raise ValueError('Invalid audit identifier')
    return int(raw)


def utc_timestamp(raw):
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z', raw):
        raise ValueError('Expected a UTC timestamp')
    value = datetime.fromisoformat(raw[:-1])
    if value.year < 1000:
        raise ValueError('Timestamp precedes database range')
    return value


def make_audit_reader():
    cursor_key = secrets.token_bytes(32)

    def read(database, filters):
        if filters.keys() - {*SEARCH_FIELDS, 'after'} or any(len(values) != 1 for values in filters.values()):
            raise ValueError('Unsupported audit filter')
        values = {name: items[0] for name, items in filters.items() if items[0]}
        request, table, key, start, end, at, actor, technical = (values.get(name) for name in SEARCH_FIELDS)
        if values and not (request or (table and key)):
            raise ValueError('Provide a request ID or table and key')
        if table and table not in KEY_WIDTHS:
            raise ValueError('Unsupported source table')
        if key:
            parts = key.split('/')
            if table is None or len(parts) != len(KEY_WIDTHS[table]):
                raise ValueError('Record key does not match the selected table')
            for part, bits in zip(parts, KEY_WIDTHS[table]):
                identifier(part, bits)
        if technical and (len(technical) > 288 or any(ord(char) < 32 for char in technical)):
            raise ValueError('Invalid technical account')
        if at and (start or end):
            raise ValueError('Choose either as-of time or a date window')
        params = (identifier(request) if request else None, table, key,
                  *(utc_timestamp(value) if value else None for value in (start, end, at)),
                  identifier(actor) if actor else None, technical)
        boundary = (None,) * 4
        scope = (database.actor, *params)
        if 'after' in values:
            timestamp, source, history, field = open_cursor(
                cursor_key, values['after'], *scope, max_encoded=220).split('/')
            boundary = (utc_timestamp(timestamp), source, identifier(history), field)
        args = tuple(value.isoformat(sep=' ', timespec='microseconds') if isinstance(value, datetime)
                     else value for value in (*params, *boundary))
        (metadata,), *pages = database.delegated('audit_trail_page', None, *args, result_sets=True)
        rows = pages[0] if pages else []
        after = None
        if len(rows) > 20:
            last = rows[19]
            marker = '/'.join((utc(datetime.fromisoformat(last['ValidFrom'])),
                               last['SourceTable'], last['HistoryID'], last['FieldName']))
            after = seal_cursor(cursor_key, marker, *scope)
        for row in rows[:20]:
            for name in ('ValidFrom', 'ValidTo'):
                if row[name] is not None:
                    row[name] = utc(datetime.fromisoformat(row[name]))
            for name in ('OldValue', 'NewValue'):
                if row[name] is not None:
                    row[name] = bytes.fromhex(row[name][1:]).decode('utf-8')
            row['Redacted'] = row['Redacted'] == '1'
        return {**metadata, 'CoverageStart':utc(datetime.fromisoformat(metadata['CoverageStart'])),
                'tables':list(KEY_WIDTHS), 'items':rows[:20], 'nextAfter':after}

    return read


def read_attempt(database, filters, telemetry):
    if set(filters) != {'context'} or len(filters['context']) != 1:
        raise ValueError('One attempt correlation is required')
    context, = filters['context']
    if not re.fullmatch(r'[0-9a-fA-F]{32}', context):
        raise ValueError('Invalid attempt correlation')
    context = context.lower()
    _, attempts = database.delegated('audit_trail_page', bytes.fromhex(context), *([None] * 12),
                                     result_sets=True)
    for row in attempts:
        row['OccurredAt'] = utc(datetime.fromisoformat(row['OccurredAt']))
        row['EvidenceSource'] = 'MySQL'
    if not attempts:
        # Check local evidence only after MySQL authorizes this exact lookup.
        with telemetry.lock:
            for event in telemetry.records('audit-fallback.jsonl'):
                if event.get('attempt_context_id') == context:
                    attempts.append({'ContextID': context, 'EvidenceSource': 'Lending fallback',
                                     'OccurredAt': utc(datetime.fromtimestamp(event['time'], timezone.utc)
                                                       .replace(tzinfo=None)),
                                     'Outcome': event['outcome'], 'ReasonCode': event['reason'],
                                     'ActorUserID': event['actor_id'], 'ActingRoleCode': None,
                                     'ActionTarget': event['action'], 'ServiceActor': None, 'TechnicalAccount': None})
                    break
    return {'items': attempts}


def make_history_reader():
    key = secrets.token_bytes(32)
    accepted = {'requestID', 'loanID', 'from', 'until', 'eventType', 'outcome', 'after'}

    def read(database, filters):
        if filters.keys() - accepted or any(len(values) != 1 or not values[0] for values in filters.values()):
            raise ValueError('Invalid event history filters')
        values = {name: items[0] for name, items in filters.items()}
        if ('requestID' in values) == ('loanID' in values):
            raise ValueError('Choose one request or loan')
        request, loan = (identifier(values[name]) if name in values else None for name in ('requestID', 'loanID'))
        start, end = (utc_timestamp(values[name]) if name in values else None for name in ('from', 'until'))
        if start and end and start >= end:
            raise ValueError('Invalid event time range')
        event, outcome = values.get('eventType'), values.get('outcome')
        if event and not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,39}', event):
            raise ValueError('Invalid event type')
        if outcome and len(outcome) > 12:
            raise ValueError('Invalid audit outcome')
        scope = (database.actor, request, loan, start, end, event, outcome)
        boundary = read_cursor(key, values['after'], *scope) if 'after' in values else (None, None)
        args = (request, loan, start, end, event, outcome, *boundary)
        rows = database.delegated('rq08_history', *(
            value.isoformat(sep=' ', timespec='microseconds') if isinstance(value, datetime) else value
            for value in args))
        page = rows[:20]
        after = None
        if len(rows) > len(page):
            last = page[-1]
            after = make_cursor(key, datetime.fromisoformat(last['OccurredAt']), last['AuditEventID'], *scope)
        for row in page:
            row['OccurredAt'] = utc(datetime.fromisoformat(row['OccurredAt']))
            row['Changes'] = json.loads(row['Changes'])
        return {'items': page, 'nextAfter': after}

    return read
