"""Scoped Lending reads for the review and stalled-funding queue."""
from datetime import date, datetime, time, timedelta
import re
import secrets

from pymysql import MySQLError
from pymysql.cursors import DictCursor

from admin_console import ActionError, classify
from credit_workflow import credit_connection, load_credit_keys
from financial_envelopes import snapshot_decryptor
from page_cursor import make_cursor, read_cursor, serialize


def cursor_values(filters, secret, actor):
    if filters.keys() - {'category', 'submittedFrom', 'submittedTo', 'after', 'limit'}:
        raise ValueError('Unsupported review queue filter')
    if any(len(values) != 1 for values in filters.values()):
        raise ValueError('Duplicate review queue filter')

    def value(name):
        return filters.get(name, [''])[0] or None

    category = value('category')
    if category and not re.fullmatch(r'[A-Za-z]{1,20}', category):
        raise ValueError('Invalid review category')
    dates = []
    for name in ('submittedFrom', 'submittedTo'):
        bound = value(name)
        is_end = name == 'submittedTo'
        if bound is None:
            dates.append(None)
            continue
        if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', bound):
            parsed = datetime.combine(date.fromisoformat(bound), time.max if is_end else time.min)
        elif re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z', bound):
            parsed = datetime.fromisoformat(bound[:-1])
            if is_end and parsed.year >= 1000:
                parsed -= timedelta(microseconds=1)
        else:
            raise ValueError('Invalid UTC date')
        if parsed.year < 1000:
            raise ValueError('Invalid UTC date')
        dates.append(parsed)
    if dates[0] and dates[1] and dates[0] > dates[1]:
        raise ValueError('Invalid UTC date range')

    after = value('after')
    if not after:
        return category, *dates, None, None
    timestamp, request_id = read_cursor(secret, after, actor, category, *dates)
    return category, *dates, timestamp, request_id


def make_review_reader(keyring_path):
    _, keys = load_credit_keys(keyring_path)
    decrypt = snapshot_decryptor(keys)
    cursor_key = secrets.token_bytes(32)

    def read(actor, request_id, filters):
        if request_id is not None and (filters or not 0 < request_id < 2**64):
            raise ValueError('Invalid review detail request')
        limit = filters.get('limit', ['20'])[0]
        if not re.fullmatch(r'[0-9]{1,2}', limit) or not 1 <= int(limit) <= 20:
            raise ValueError('Invalid page size')
        limit = int(limit)
        args = (request_id,) if request_id is not None else cursor_values(filters, cursor_key, actor)
        try:
            with credit_connection() as connection, connection.cursor(DictCursor) as cursor:
                cursor.execute('SET @ml_signed_in_user=%s', (actor,))
                if request_id is None:
                    cursor.execute('CALL sp_review_queue_page(%s,%s,%s,%s,%s)', args)
                    access = cursor.fetchone()
                    cursor.nextset()
                    categories = cursor.fetchall()
                    cursor.nextset()
                    page = cursor.fetchall()
                    totals = {'TotalRows': page[0]['TotalRows']}
                    items = [serialize({key: value for key, value in row.items() if key != 'TotalRows'})
                             for row in page[:limit] if row['RequestID'] is not None]
                    next_after = None
                    if len(page) > limit:
                        last = page[limit-1]
                        next_after = make_cursor(cursor_key, last['StateEnteredAt'], last['RequestID'], actor, *args[:3])
                    return {**serialize(access), 'categories': categories, 'items': items,
                            'totals': totals, 'nextAfter': next_after}

                cursor.execute('CALL sp_review_request_detail(%s)', args)
                row = cursor.fetchone()
                if row is None:
                    raise ActionError('UNKNOWN_TARGET', 404)
                cursor.nextset()
                actions = cursor.fetchall()
        except MySQLError as error:
            if error.args == (1644, 'Unsupported review category'):
                raise ActionError('INVALID_INPUT', 400) from None
            raise classify(int(error.args[0]), str(error)) from None

        context = row.pop('ContextHex')
        fields = {'monthlyIncome': 'SubmittedIncomeCipher', 'externalObligations': 'SubmittedObligationsCipher',
                  'platformBurden': 'PlatformBurdenCipher'}
        envelopes = {key: row.pop(key) for key in fields.values()}
        try:
            inputs = {name: decrypt(envelopes[field], request_id=request_id, context_hex=context, field=field)
                      for name, field in fields.items()}
        except ValueError:
            # Legacy fixtures can report their assessment even when their private input bytes are unreadable.
            inputs, actions = None, ()
        return {'request': serialize(row), 'inputs': inputs, 'actions': actions}

    return read
