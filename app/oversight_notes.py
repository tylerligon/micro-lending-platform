"""Authenticated routes for the append-only oversight note history."""
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit


PAGE = '/oversight/notes'
API = '/notes'
PAGE_SIZE = 50
TEXT_LIMIT = 4000


def matches(method, path):
    return (method, path) in {('GET', PAGE), ('GET', API), ('POST', API)}


def _identifier(value):
    if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,19}', value):
        value = int(value)
    if type(value) is not int or not 1 <= value <= 2**64 - 1:
        raise ValueError('Invalid note identifier')
    return value


def _target(data):
    target_fields = data.keys() & {'requestID', 'loanID'}
    if len(target_fields) != 1:
        raise ValueError('Exactly one note target required')
    field, = target_fields
    identifier = _identifier(data[field])
    return (identifier, None) if field == 'requestID' else (None, identifier)


def _note(row):
    return {
        'noteID': row['NoteID'],
        'requestID': row['RequestID'],
        'loanID': row['LoanID'],
        'administratorID': row['AdministratorID'],
        'correctsNoteID': row['CorrectsNoteID'],
        'createdAt': row['CreatedAt'],
        'noteText': bytes.fromhex(row['NoteTextHex']).decode('utf-8'),
    }


def handle(handler, session, *, literal):
    """Dispatch after the console authenticates the session and checks POST CSRF."""
    query = urlsplit(handler.target).query
    if handler.path == PAGE:
        if query:
            raise ValueError('Unexpected page parameters')
        handler.reply(200, Path(__file__).with_name('oversight_notes.html').read_text(encoding='utf-8'),
                      'text/html; charset=utf-8')
        return

    actor = session['user']
    if handler.command == 'GET':
        params = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
        if params.keys() - {'requestID', 'loanID', 'after'} or any(len(v) != 1 for v in params.values()):
            raise ValueError('Unexpected note history parameters')
        data = {field: values[0] for field, values in params.items()}
        request, loan = _target(data)
        after = _identifier(data['after']) if 'after' in data else 0
        arguments = ','.join(map(literal, (actor, request, loan, after)))
        permissions, *rows = handler.db.query(f'CALL sp_read_notes({arguments});')
        notes = [_note(row) for row in rows[:PAGE_SIZE]]
        handler.reply(200, {
            'notes': notes,
            'canAppend': permissions['CanAppend'] == '1',
            'nextCursor': notes[-1]['noteID'] if len(rows) > PAGE_SIZE else None,
        })
        return

    if query:
        raise ValueError('Unexpected append parameters')
    # A JSON encoder can use twelve bytes for one non-BMP character.
    data = handler.body(max_bytes=TEXT_LIMIT * 12 + 1024)
    if data.keys() - {'requestID', 'loanID', 'noteText', 'correctsNoteID'}:
        raise ValueError('Unexpected note fields')
    request, loan = _target(data)
    note = data['noteText']
    if not isinstance(note, str) or not 1 <= len(note.strip()) <= TEXT_LIMIT:
        raise ValueError('A follow-up reason of 1–4000 characters is required')
    corrects = data.get('correctsNoteID')
    if corrects is not None:
        corrects = _identifier(corrects)
    arguments = ','.join(map(literal, (actor, request, loan, note.strip(), corrects)))
    row, = handler.db.query(f'CALL sp_append_note({arguments});')
    handler.reply(201, {'noteID': row['NoteID'], 'createdAt': row['CreatedAt']})
