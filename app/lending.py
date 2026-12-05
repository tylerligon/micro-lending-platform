"""Trusted coordination for review and lending. Route callers supply session identity."""
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
import configparser
import json
import os
from pathlib import Path
import re
import secrets

PAGE = '/lending'
ROLE_HEADER = 'X-Acting-Role'
REQUEST = re.compile(r'/requests/([1-9][0-9]{0,19})/(review|contributions|cancel)')
OWN = re.compile(r'/me/requests/([1-9][0-9]{0,19})')
MONEY = re.compile(r'[0-9]{1,16}(?:\.[0-9]{1,2})?')
STATUS = {
    'INVALID_INPUT': 422, 'REQUEST_NOT_FUNDABLE': 409, 'CIPHER_INVALID': 503, 'ROLE_REQUIRED': 403,
    'OWNER_REQUIRED': 403, 'ACCOUNT_RESTRICTED': 403, 'SELF_FUNDING': 403,
    'UNKNOWN_TARGET': 404, 'STALE_VERSION': 409, 'INVALID_STATE': 409,
    'CAPACITY_EXCEEDED': 409, 'OPERATION_CONFLICT': 409, 'DEADLINE_REACHED': 409,
    'AFFORDABILITY_FAIL': 409, 'DELINQUENCY_PRESENT': 409,
    'INTEGRITY_FAILURE': 503, 'DB_ERROR': 503, 'DB_LOCK_TIMEOUT': 503, 'DB_DEADLOCK': 503,
}


class LendingError(Exception):
    def __init__(self, code, number=1644):
        self.code, self.status, self.number = code, STATUS[code], number
        super().__init__(code)


def page():
    return Path(__file__).with_name('lending.html').read_text(encoding='utf-8')


def matches(method, path):
    if method == 'GET':
        return path in (PAGE, '/fundable-requests', '/me/contributions') or bool(OWN.fullmatch(path))
    return method == 'POST' and bool(REQUEST.fullmatch(path))


def classify(exc):
    if isinstance(exc, LendingError):
        return exc
    number = exc.args[0] if exc.args and type(exc.args[0]) is int else 0
    message = exc.args[1] if len(exc.args) > 1 else ''
    codes = {'Permission denied': 'ROLE_REQUIRED', 'Stale request version': 'STALE_VERSION',
             'Workflow transition unavailable': 'INVALID_STATE',
             'Account is not eligible for this action': 'ACCOUNT_RESTRICTED',
             'Required active role is missing': 'ROLE_REQUIRED'}
    reason = {1205: 'DB_LOCK_TIMEOUT', 1213: 'DB_DEADLOCK'}.get(number, 'DB_ERROR')
    if number == 1644:
        reason = message if message in STATUS else codes.get(message, 'INVALID_INPUT')
    return LendingError(reason, number)


def _call(conn, procedure, *args):
    # Procedure names are implementation constants. Values are driver-bound.
    with conn.cursor() as cursor:
        cursor.execute(f"CALL {procedure}({','.join(['%s'] * len(args))})", args)
        sets = []
        while True:
            if cursor.description:
                names = [col[0] for col in cursor.description]
                sets.append([dict(zip(names, row)) for row in cursor.fetchall()])
            if not cursor.nextset():
                return sets


def aad(table, binding, field):
    return json.dumps([table, str(binding), field], separators=(',', ':')).encode()


class FrozenMoney:
    """TDD ML1 field-bound envelopes. The key is injected into the trusted process."""
    def __init__(self, key_id, key):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', key_id) or len(key) != 32:
            raise ValueError('Invalid lending key configuration')
        kid = key_id.encode('ascii')
        self.prefix = b'ML1' + bytes([len(kid)]) + kid
        self.aes = AESGCM(key)

    def encrypt(self, value, table, binding, field):
        nonce = secrets.token_bytes(12)
        return self.prefix + nonce + self.aes.encrypt(nonce, value.encode('ascii'), aad(table, binding, field))

    def decrypt(self, envelope, request, field):
        from cryptography.exceptions import InvalidTag
        start = len(self.prefix)
        if not isinstance(envelope, bytes) or not envelope.startswith(self.prefix) or len(envelope)<start+28:
            raise LendingError('CIPHER_INVALID')
        try:
            value = self.aes.decrypt(envelope[start:start+12], envelope[start+12:],
                                     aad('LoanRequest', request, field)).decode('ascii')
        except (InvalidTag, UnicodeError, ValueError):
            raise LendingError('CIPHER_INVALID') from None
        if not re.fullmatch(r'(?:0|[1-9][0-9]{0,15})\.[0-9]{2}', value):
            raise LendingError('CIPHER_INVALID')
        if field == 'SubmittedIncomeCipher' and Decimal(value) == 0:
            raise LendingError('CIPHER_INVALID')
        return value


def _connect_setting(setting):
    import pymysql
    # Require an explicit, readable client file and a local Unix socket.
    config = configparser.ConfigParser(interpolation=None)
    with open(os.environ[setting], encoding='utf-8') as source:
        config.read_file(source)
    options = config['client']
    return pymysql.connect(user=options['user'], password=options.get('password', ''),
                           unix_socket=options['socket'], database=options['database'],
                           charset='utf8mb4', binary_prefix=True, autocommit=True,
                           connect_timeout=3, read_timeout=30, write_timeout=10)


class Lending:
    def __init__(self, connect, money=None):
        self.connect, self.money = connect, money

    @classmethod
    def from_env(cls, *, worker=False):
        try:
            if worker:
                return cls(lambda: _connect_setting('LENDING_WORKER_MYSQL_CNF'))
            money = FrozenMoney(os.environ['LENDING_KEY_ID'], bytes.fromhex(os.environ['LENDING_KEY_HEX']))
            return cls(lambda: _connect_setting('LENDING_MYSQL_CNF'), money)
        except (ImportError, KeyError, ValueError):
            raise LendingError('DB_ERROR', 0) from None

    def run(self, actor, action, context, callback):
        import pymysql
        context = secrets.token_hex(16) if context is None else context
        if not isinstance(context, str) or not re.fullmatch('[0-9A-Fa-f]{32}', context):
            raise LendingError('INVALID_INPUT')
        try:
            conn = self.connect()
        except (OSError, KeyError, ValueError, configparser.Error, pymysql.MySQLError):
            raise LendingError('DB_ERROR', 0) from None
        with closing(conn):
            try:
                with conn.cursor() as cursor:
                    cursor.execute("SET SESSION time_zone='+00:00', @ml_context=UNHEX(%s)", (context,))
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                conn.begin()
                result = callback(conn, context.lower())
                conn.commit()
            except (pymysql.MySQLError, LendingError) as exc:
                error = classify(exc)
                try:
                    conn.rollback()
                    _call(conn, 'sp_record_failure', actor, action, error.code, bytes.fromhex(context),
                          error.status >= 500)
                except pymysql.MySQLError:
                    raise LendingError('DB_ERROR', error.number) from None
                raise error from None
        # A completed failed eligibility evaluation and its denial committed together.
        if isinstance(result, dict) and 'Denied' in result:
            raise LendingError(result['Denied'])
        return result

    def _frozen(self, request, row):
        return tuple(self.money.decrypt(row[field], request, field)
                     for field in ('SubmittedIncomeCipher', 'SubmittedObligationsCipher'))

    def decision(self, actor, role, request, action, *, version=None, reason=None,
                 amount=None, reference=None, context=None):
        def execute(conn, correlation):
            prepared = _call(conn, 'sp_prepare_lending', actor, role, request, action,
                             version, amount, reference)[0]
            if not prepared:
                raise LendingError('CIPHER_INVALID')
            row = prepared[0]
            if 'ReceiptSnapshot' in row:
                return row
            income, external = self._frozen(request, row)
            funding = action == 'CommitFunding'
            binding = f"{request}/{'Funding' if funding else 'Review'}/{correlation}"
            burden = self.money.encrypt(format(row['Burden'], '.2f'), 'RequestEvaluation', binding, 'PlatformBurdenCipher')
            if funding:
                return _call(conn, 'sp_commit_funding', income, external, burden)[0][0]
            return _call(conn, 'sp_review_request', income, external, burden, reason)[0][0]
        return self.run(actor, action, context, execute)

    def list_fundable(self, actor, role, filters, context=None):
        def listing(conn, _context):
            candidates, cut = _call(conn, 'sp_rq01_fundable', actor, role, filters.get('minPrincipal'),
                                    filters.get('maxPrincipal'), filters.get('installmentCount'))
            visible = []
            for row in candidates:
                request = row['RequestID']
                income, external = self._frozen(request, row)
                if _call(conn, 'sp_lending_list_check', request, income, external)[0][0]['Eligible']:
                    visible.append({k: row[k] for k in ('RequestID','PublicAlias','Purpose','Principal',
                        'PendingTotal','RemainingAmount','InstallmentCount','LargestInstallment','ApprovedAt','FundingDeadlineAt')})
            return {'asOf': cut[0]['AsOf'], 'items': visible}
        return self.run(actor, 'ListFundable', context, listing)

    def expire(self, request, *, context=None):
        result = self.run(None, 'ExpireRequest', context,
                          lambda conn, _: _call(conn, 'sp_expire_request', request)[0])
        return result[0] if result else None


def fields(data, required=(), optional=()):
    if not isinstance(data, dict) or not set(required) <= data.keys() <= set(required) | set(optional):
        raise LendingError('INVALID_INPUT')


def uint(value, zero=False):
    if type(value) not in (str, int) or not re.fullmatch(r'0|[1-9][0-9]{0,19}', str(value)):
        raise LendingError('INVALID_INPUT')
    number = int(value)
    if number >= 2**64 or (not zero and number == 0):
        raise LendingError('INVALID_INPUT')
    return number


def wire(value):
    if isinstance(value, dict):
        return {k: wire(v) for k, v in value.items()}
    if isinstance(value, list):
        return list(map(wire, value))
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(timespec='microseconds')+'Z'
    if isinstance(value, date):
        return value.isoformat()
    return value


def dispatch_lending(service, method, path, actor, role, data, headers, *, context=None):
    """Pass parsed GET filters or POST JSON, on a route already matched by the router."""
    actor = uint(actor)
    if not isinstance(role, str) or not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,15}', role):
        raise LendingError('ROLE_REQUIRED')
    if method == 'GET' and path == '/fundable-requests':
        fields(data, optional=('minPrincipal','maxPrincipal','installmentCount'))
        filters = dict(data)
        for key in ('minPrincipal','maxPrincipal'):
            if key in data and (not isinstance(data[key], str) or not MONEY.fullmatch(data[key])):
                raise LendingError('INVALID_INPUT')
        if 'installmentCount' in data:
            filters['installmentCount'] = uint(data['installmentCount'])
            if filters['installmentCount'] not in (3,6):
                raise LendingError('INVALID_INPUT')
        return 200, wire(service.list_fundable(actor, role, filters, context))
    if method == 'GET' and path == '/me/contributions':
        fields(data)
        detail, totals, loans = service.run(actor, 'LenderStatement', context,
            lambda conn, _: _call(conn, 'sp_lender_statement', actor, role))
        return 200, wire({'commitments': detail, 'totals': totals, 'loans': loans})
    own = OWN.fullmatch(path)
    if method == 'GET' and own:
        fields(data)
        header, evaluations, schedule = service.run(actor, 'OwnRequest', context,
            lambda conn, _: _call(conn, 'sp_lending_own_request', actor, role, uint(own[1])))
        return 200, wire({'request': header[0], 'evaluations': evaluations, 'schedule': schedule})
    target = REQUEST.fullmatch(path)
    if method != 'POST' or not target:
        raise LendingError('UNKNOWN_TARGET')
    request, action = uint(target[1]), target[2]
    if action == 'contributions':
        fields(data, ('amount',))
        if not isinstance(data['amount'], str):
            raise LendingError('INVALID_INPUT')
        try:
            row = service.decision(actor, role, request, 'CommitFunding', amount=data['amount'],
                                   reference=headers.get('Idempotency-Key'), context=context)
        except LendingError as exc:
            if exc.code in ('AFFORDABILITY_FAIL', 'DELINQUENCY_PRESENT', 'ACCOUNT_RESTRICTED'):
                raise LendingError('REQUEST_NOT_FUNDABLE', exc.number) from None
            raise
        status, body = row['ReceiptSnapshot'].split(b'\n', 1)
        return int(status), body.decode('utf-8')
    fields(data, ('expectedVersion','reason','decision') if action == 'review' else ('expectedVersion','reason'))
    version = uint(data['expectedVersion'], zero=True)
    if not isinstance(data['reason'], str) or not data['reason'].strip() or len(data['reason'])>1000:
        raise LendingError('INVALID_INPUT')
    if action == 'review':
        if data['decision'] not in ('Approve','Reject'):
            raise LendingError('INVALID_INPUT')
        row = service.decision(actor, role, request, data['decision']+'Request', version=version,
                               reason=data['reason'], context=context)
    else:
        row = service.run(actor, 'CancelRequest', context, lambda conn, _:
            _call(conn, 'sp_cancel_request', actor, role, request, version, data['reason'])[0][0])
    return 200, wire(row)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Expire due funding requests in deadline order.')
    parser.add_argument('command', choices=['expire-due'])
    parser.add_argument('--limit', type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.limit <= 1000:
        parser.error('--limit must be between 1 and 1000')
    worker = Lending.from_env(worker=True)
    count = 0
    while count < args.limit and worker.expire(None):
        count += 1
    print(f'Expired {count} requests')
