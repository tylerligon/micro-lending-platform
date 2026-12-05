"""Borrower repayment routes for the authenticated lending console."""
import json
import os
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from lending_form_fields import field_definition, validate_fields


PAGE = '/borrower/repayments'
LOANS = '/api/v1/me/repayment-loans'
LOAN_ROUTE = re.compile(r'/api/v1/loans/(?P<loan>[^/]+)/(?P<action>repayment-form|repayments)')
PAGE_SIZE = 50
U64_MAX = 2**64 - 1
POSTING_ERRORS = {
    'Loan unavailable': ('OWNER_REQUIRED', 403),
    'Loan already settled': ('INVALID_STATE', 409),
    'Operation reference conflict': ('OPERATION_CONFLICT', 409),
    'Payment exceeds outstanding principal': ('OVERPAYMENT', 422),
    'Incomplete operation receipt': ('INTEGRITY_FAILURE', 503),
    'Repayment reconciliation failed': ('INTEGRITY_FAILURE', 503),
    'Insufficient schedule': ('INTEGRITY_FAILURE', 503),
}


def matches(method, path):
    if method == 'GET' and path in (PAGE, LOANS):
        return True
    match = LOAN_ROUTE.fullmatch(path)
    return bool(match and method == {'repayment-form': 'GET', 'repayments': 'POST'}[match['action']])


def uint(value):
    if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', value):
        raise ValueError('Positive decimal identifier required')
    result = int(value)
    if result > U64_MAX:
        raise ValueError('Identifier out of range')
    return result


def _read_form(db, actor, loan, reference):
    # Identifiers are bounded integers and a reference is strictly ASCII before
    # reaching the legacy console adapter. No form value is interpolated here.
    sql_reference = 'NULL' if reference is None else "CONVERT(X'" + reference.encode('ascii').hex() + "' USING ascii)"
    loan_row, field = db.query(f'CALL sp_read_repayment_form({actor},NULL,{loan},{sql_reference});')
    return loan_row, field['Revision'], [field_definition(field)]


def _delegated_post(actor, loan, amount, reference, *, context, error_type):
    from delegated_identity import post_repayment
    from pymysql import MySQLError

    try:
        return post_repayment(actor, loan, amount, reference, context=context)
    except MySQLError as exc:
        if len(exc.args) == 2 and exc.args[0] == 1644 and exc.args[1] in POSTING_ERRORS:
            code, status = POSTING_ERRORS[exc.args[1]]
            raise error_type(code, status, uncertain=status >= 500) from exc
        raise
    except (KeyError, ValueError) as exc:
        raise error_type('DB_ERROR', 503, uncertain=True) from exc


def handle(handler, session=None, *, error_type):
    """Call after session authentication and, for POST, the console's CSRF check."""
    query = urlsplit(handler.target).query
    if handler.path == PAGE:
        if query:
            raise ValueError('Unexpected query parameters')
        handler.reply(200, Path(__file__).with_name('borrower_repayments.html').read_text(encoding='utf-8'),
                      'text/html; charset=utf-8')
        return

    if session is None:
        raise error_type('NOT_AUTHENTICATED', 401)
    actor = int(session['user'])
    if handler.path == LOANS:
        params = parse_qs(query, keep_blank_values=True)
        if params and (set(params) != {'after'} or len(params['after']) != 1):
            raise ValueError('Unexpected loan list parameters')
        after = uint(params['after'][0]) if params else 0
        rows = handler.db.query(f'CALL sp_list_repayment_loans({actor},NULL,{after});')
        loans = [{'loanID': row['LoanID'], 'loanState': row['LoanState']} for row in rows[:PAGE_SIZE]]
        handler.reply(200, {
            'accountID': str(actor),
            'loans': loans,
            'nextCursor': loans[-1]['loanID'] if len(rows) > PAGE_SIZE else None,
        })
        return

    if query:
        raise ValueError('Unexpected query parameters')
    loan = uint(LOAN_ROUTE.fullmatch(handler.path)['loan'])
    if handler.command == 'GET':
        row, revision, fields = _read_form(handler.db, actor, loan, None)
        handler.reply(200, {
            'loanID': row['LoanID'],
            'loanState': row['LoanState'],
            'outstandingPrincipal': row['OutstandingPrincipal'],
            'formRevision': revision,
            'fields': fields,
        })
        return

    origin = handler.headers.get('Origin')
    if origin and origin != os.environ.get('ENTITLEMENTS_PUBLIC_ORIGIN', 'http://' + handler.headers.get('Host', '')):
        raise error_type('INVALID_INPUT', 403)
    headers = handler.headers.get_all('Idempotency-Key') or []
    if len(headers) != 1 or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', headers[0]):
        raise ValueError('Invalid operation reference')
    reference = headers[0]
    data = handler.body()
    if not {'amount'} <= data.keys() <= {'amount', 'formRevision'}:
        raise ValueError('Unsupported repayment parameters')
    submitted_revision = data.get('formRevision')
    if 'formRevision' in data:
        uint(submitted_revision)
    amount = data['amount']
    if not isinstance(amount, str) or len(amount) > 19:
        raise ValueError('Invalid repayment amount')

    row, revision, fields = _read_form(handler.db, actor, loan, reference)
    if row['HasReference'] != '1':
        if submitted_revision is not None and submitted_revision != revision:
            raise error_type('STALE_VERSION', 409)
        validate_fields(fields, {'amount': amount})

    # The stored command rechecks current authorization and owns all business
    # effects, including old-reference conflicts and replay after settlement.
    snapshot = _delegated_post(actor, loan, amount, reference, context=handler.db.context, error_type=error_type)
    try:
        if isinstance(snapshot, bytes):
            snapshot = snapshot.decode('utf-8')
        status, separator, body = snapshot.partition('\n')
        if status != '201' or not separator or not isinstance(json.loads(body), dict):
            raise ValueError('Invalid repayment snapshot')
    except (AttributeError, ValueError) as exc:
        raise error_type('INTEGRITY_FAILURE', 503, uncertain=True) from exc
    handler.reply(201, body)
