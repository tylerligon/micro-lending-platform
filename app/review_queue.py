"""Scoped Lending reads for the review and stalled-funding queue."""
import base64
from datetime import date, datetime
from decimal import Decimal
import hmac
import json
import re
import secrets

from pymysql import MySQLError
from pymysql.cursors import DictCursor

from admin_console import ActionError, classify
from credit_workflow import credit_connection, load_credit_keys
from financial_envelopes import snapshot_decryptor


def cursor_signature(secret, boundary, category, submitted_from, submitted_to):
    identity = json.dumps([boundary, category, str(submitted_from), str(submitted_to)], separators=(',', ':'))
    return hmac.digest(secret, identity.encode(), 'sha256').hex()


def cursor_values(filters, secret):
    if filters.keys() - {'category', 'submittedFrom', 'submittedTo', 'after'}:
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
        day = value(name)
        if day and not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day):
            raise ValueError('Invalid UTC date')
        parsed = date.fromisoformat(day) if day else None
        if parsed and parsed.year < 1000:
            raise ValueError('Invalid UTC date')
        dates.append(parsed)
    if dates[0] and dates[1] and dates[0] > dates[1]:
        raise ValueError('Invalid UTC date range')

    after = value('after')
    if not after:
        return category, *dates, None, None
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,70}\.[a-f0-9]{64}', after):
        raise ValueError('Invalid review queue cursor')
    encoded, signature = after.split('.')
    boundary = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)).decode('ascii')
    if not hmac.compare_digest(signature, cursor_signature(secret, boundary, category, *dates)):
        raise ValueError('Review queue cursor does not match the filters')
    match = re.fullmatch(r'([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6})Z/([0-9]{1,20})', boundary)
    if not match or not 0 < int(match[2]) < 2**64:
        raise ValueError('Invalid review queue cursor')
    timestamp = datetime.fromisoformat(match[1])
    if timestamp.year < 1000:
        raise ValueError('Invalid review queue cursor')
    return category, *dates, timestamp, int(match[2])


def utc(value):
    return value.isoformat(timespec='microseconds') + 'Z'


def serialize(row):
    return {key: utc(value) if isinstance(value, datetime) else
            str(value) if isinstance(value, Decimal) else value for key, value in row.items()}


def make_review_reader(keyring_path):
    _, keys = load_credit_keys(keyring_path)
    decrypt = snapshot_decryptor(keys)
    cursor_key = secrets.token_bytes(32)

    def read(actor, request_id, filters):
        if request_id is not None and (filters or not 0 < request_id < 2**64):
            raise ValueError('Invalid review detail request')
        args = (request_id,) if request_id is not None else cursor_values(filters, cursor_key)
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
                    next_after = None
                    if len(page) > 20:
                        last = page[19]
                        boundary = utc(last['StateEnteredAt']) + '/' + last['RequestID']
                        encoded = base64.urlsafe_b64encode(boundary.encode()).decode().rstrip('=')
                        next_after = encoded + '.' + cursor_signature(cursor_key, boundary, *args[:3])
                    return {**serialize(access), 'categories': categories,
                            'items': [serialize(row) for row in page[:20]], 'nextAfter': next_after}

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
