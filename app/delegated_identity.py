"""Authenticate an operation and its arguments on the reserved Lending connection."""
import hashlib
import hmac
import os


def _field(value):
    if value is None:
        return '-'
    if type(value) is bool:
        value = int(value)
    if not isinstance(value, bytes):
        value = str(value).encode('utf-8')
    return hashlib.sha256(value).hexdigest().upper()


def signature(key, challenge, actor, context, operation, arguments):
    message = '|'.join((challenge, str(actor), context.upper(), operation, *map(_field, arguments)))
    return hmac.digest(key, message.encode('ascii'), 'sha256')


def configured_key(service):
    import pymysql

    try:
        key = bytes.fromhex(os.environ[f'LENDING_{service}DELEGATION_KEY_HEX'])
        if len(key) == 32:
            return key
    except (ValueError, KeyError):
        pass
    raise pymysql.OperationalError(2003, 'Delegation configuration unavailable')


def service_connection(service='', *, database=None):
    import pymysql

    prefix = f'LENDING_{service}MYSQL_'
    user = os.environ.get(prefix + 'USER')
    if not user:
        raise pymysql.OperationalError(2003, 'Private Lending database login unavailable')
    return pymysql.connect(
        user=user, password=os.environ.get(prefix + 'PASSWORD', ''),
        database=database or os.environ.get('ENTITLEMENTS_DATABASE', 'micro_lending_midterm_demo'),
        autocommit=True, charset='utf8mb4', binary_prefix=True,
        unix_socket=os.environ.get('MYSQL_UNIX_SOCKET') or '/tmp/mysql.sock',
        connect_timeout=3, read_timeout=25, write_timeout=10,
    )


class DelegatedIdentity:
    def __init__(self, connection, key, actor, context):
        if type(actor) is not int or not 0 < actor < 2**64:
            raise ValueError('Invalid authenticated user')
        if not isinstance(context, str) or len(context) != 32 or len(bytes.fromhex(context)) != 16:
            raise ValueError('Invalid delegation context')
        self.connection = connection
        self.key = key
        self.actor = actor
        self.context = context

    def execute(self, cursor, operation, *arguments):
        # The connection belongs exclusively to this request, including across phases.
        with self.connection.cursor() as challenge_cursor:
            challenge_cursor.execute('CALL sp_delegation_begin()')
            challenge, = challenge_cursor.fetchone()
            while challenge_cursor.nextset():
                pass
        proof = signature(self.key, challenge, self.actor, self.context, operation, arguments)
        # Operation names are fixed by the calling route. Values always use driver binding.
        placeholders = ','.join(['%s'] * (3 + len(arguments)))
        cursor.execute(f'CALL sp_delegated_{operation}({placeholders})',
                       (self.actor, bytes.fromhex(self.context), proof, *arguments))
