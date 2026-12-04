"""List currently fundable requests without disclosing the eligibility inputs."""
from decimal import Decimal
import re
import secrets

from pymysql import MySQLError
from pymysql.cursors import DictCursor

from admin_console import ActionError, classify
from credit_workflow import credit_connection, load_credit_keys
from financial_envelopes import snapshot_decryptor
from page_cursor import make_cursor, read_cursor, serialize, utc


def filters_for(query, names):
    if query.keys() - names or any(len(values) != 1 for values in query.values()):
        raise ValueError('Unsupported marketplace filters')
    return {name: values[0] for name, values in query.items() if values[0]}


def principal(raw):
    if raw is not None:
        if not re.fullmatch(r'(0|[1-9][0-9]{0,15})(\.[0-9]{1,2})?', raw):
            raise ValueError('Invalid principal filter')
        return Decimal(raw).quantize(Decimal('0.01'))
    return None


def result_sets(cursor, sql, args=()):
    cursor.execute(sql, args)
    result = []
    while True:
        if cursor.description:
            result.append(cursor.fetchall())
        if not cursor.nextset():
            return result


def make_marketplace_reader(keyring_path):
    _, keys = load_credit_keys(keyring_path)
    decrypt = snapshot_decryptor(keys)
    cursor_key = secrets.token_bytes(32)

    def list_fundable(cursor, query):
        filters = filters_for(query, {'minPrincipal', 'maxPrincipal', 'installmentCount', 'after'})
        minimum = principal(filters.get('minPrincipal'))
        maximum = principal(filters.get('maxPrincipal'))
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError('Invalid principal filter range')

        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        [(clock,), terms] = result_sets(cursor, 'CALL sp_marketplace_options()')
        as_of = clock['AsOfUtc']
        term = filters.get('installmentCount')
        if term is not None and term not in {item['ValueCode'] for item in terms}:
            raise ValueError('Unsupported installment count')
        order_filter = (minimum, maximum, term)
        boundary = read_cursor(cursor_key, filters['after'], *order_filter) if 'after' in filters else (None, None)

        passing = []
        while len(passing) < 21:
            [(workflow,), candidates] = result_sets(cursor, 'CALL sp_marketplace_candidates(%s,%s,%s,%s,%s,%s)',
                                                     (as_of, minimum, maximum, term, *boundary))
            for row in candidates:
                fields = ('SubmittedIncomeCipher', 'SubmittedObligationsCipher')
                try:
                    income, obligations = (decrypt(row.pop(field), request_id=row['RequestID'],
                                                   context_hex=None, field=field) for field in fields)
                except ValueError:
                    raise ActionError('MARKETPLACE_UNAVAILABLE', 503) from None
                [[check]] = result_sets(cursor, 'CALL sp_marketplace_eligible(%s,%s,%s,%s)',
                                        (row['RequestID'], as_of, income, obligations))
                if check['Eligible']:
                    passing.append(row)
                    if len(passing) == 21:
                        break
            if len(candidates) < 50 or len(passing) == 21:
                break
            boundary = candidates[-1]['Deadline'], candidates[-1]['RequestID']

        next_after = None
        if len(passing) == 21:
            last = passing[19]
            next_after = make_cursor(cursor_key, last['Deadline'], last['RequestID'], *order_filter)
        return {'asOf': utc(as_of), 'terms': terms, 'canActivate': bool(workflow['CanActivate']),
                'items': [serialize(row) for row in passing[:20]], 'nextAfter': next_after}

    def read(actor, receipt_page, query):
        try:
            with credit_connection() as connection, connection.cursor(DictCursor) as cursor:
                cursor.execute('SET @ml_signed_in_user=%s', (actor,))
                if receipt_page:
                    before = filters_for(query, {'before'}).get('before')
                    if before and (not re.fullmatch(r'[0-9]{1,20}', before) or not 0 < int(before) < 2**64):
                        raise ValueError('Invalid commitment cursor')
                    [page] = result_sets(cursor, 'CALL sp_marketplace_receipts(%s)', (before,))
                    return {'lenderID': str(actor), 'items': [serialize(row) for row in page[:20]],
                            'nextBefore': page[19]['CommitmentID'] if len(page) > 20 else None}
                return list_fundable(cursor, query)
        except MySQLError as error:
            raise classify(int(error.args[0]), str(error)) from None

    return read
