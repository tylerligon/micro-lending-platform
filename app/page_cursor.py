"""Signed UTC timestamp and row-ID cursors for paged Lending reads."""
import base64
from datetime import datetime
from decimal import Decimal
import hmac
import json
import re


def signature(secret, boundary, filters):
    identity = json.dumps([boundary, *(str(value) for value in filters)], separators=(',', ':'))
    return hmac.digest(secret, identity.encode(), 'sha256').hex()


def utc(value):
    return value.isoformat(timespec='microseconds') + 'Z'


def seal_cursor(secret, boundary, *filters):
    encoded = base64.urlsafe_b64encode(boundary.encode()).decode().rstrip('=')
    return encoded + '.' + signature(secret, boundary, filters)


def open_cursor(secret, token, *filters, max_encoded=70):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,' + str(max_encoded) + r'}\.[a-f0-9]{64}', token):
        raise ValueError('Invalid page cursor')
    encoded, received = token.split('.')
    boundary = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)).decode('ascii')
    if not hmac.compare_digest(received, signature(secret, boundary, filters)):
        raise ValueError('Cursor does not match the filters')
    return boundary


def make_cursor(secret, timestamp, row_id, *filters):
    return seal_cursor(secret, utc(timestamp) + '/' + str(row_id), *filters)


def read_cursor(secret, token, *filters):
    boundary = open_cursor(secret, token, *filters)
    match = re.fullmatch(r'([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6})Z/([0-9]{1,20})', boundary)
    if not match or not 0 < int(match[2]) < 2**64:
        raise ValueError('Invalid page cursor')
    timestamp = datetime.fromisoformat(match[1])
    if timestamp.year < 1000:
        raise ValueError('Invalid page cursor')
    return timestamp, int(match[2])


def serialize(row):
    return {key: utc(value) if isinstance(value, datetime) else
            str(value) if isinstance(value, Decimal) else value for key, value in row.items()}
