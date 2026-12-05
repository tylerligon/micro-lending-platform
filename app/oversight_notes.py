"""Read and append scoped oversight notes through the Lending runtime."""
from datetime import datetime
import re

from admin_console import literal
from lending_forms import validate
from page_cursor import utc


def note_id(value):
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', value) or int(value) >= 2**64:
        raise ValueError('Invalid oversight identifier')
    return int(value)


def target(data):
    if ('requestID' in data) == ('loanID' in data):
        raise ValueError('Exactly one oversight target is required')
    return tuple(note_id(data[name]) if name in data else None for name in ('requestID', 'loanID'))


def timestamp(row):
    row['createdAt'] = utc(datetime.fromisoformat(row['createdAt']))
    return row


def append(database, data, load_fields=None):
    if data.keys() - {'requestID','loanID','noteText','correctsNoteID'}:
        raise ValueError('Unsupported note input')
    request, loan = target(data)
    text = data.get('noteText')
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        raise ValueError('Enter a note of 1 to 4000 characters')
    correction = data.get('correctsNoteID')
    correction = note_id(correction) if correction is not None else None
    if load_fields:
        validate(load_fields('noteAppend'), {'noteText': text, 'correctsNoteID': str(correction or '')})
    row, = database.delegated('append_note', request, loan, text.strip(), correction)
    return timestamp(row)


def read(database, filters):
    if filters.keys() - {'requestID','loanID','before'} or any(len(values) != 1 for values in filters.values()):
        raise ValueError('Unsupported oversight filter')
    params = {name: entry[0] for name, entry in filters.items()}
    request, loan = target(params) if params else (None, None)
    before = note_id(params['before']) if 'before' in params else None
    args = ','.join(map(literal, (request, loan, before)))
    (scope,), *pages = database.query(f'CALL sp_oversight_notes({args});', result_sets=True)
    rows = pages[0] if pages else []
    for row in rows[:20]:
        timestamp(row)
        row['noteText'] = bytes.fromhex(row['noteText']).decode('utf-8')
    return {'canAppend':scope['CanAppend'] == '1', 'items':rows[:20],
            'nextBefore':rows[19]['noteID'] if len(rows) > 20 else None}
