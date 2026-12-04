"""Keep review and funding eligibility on one private Lending DB connection."""
import base64
from contextlib import suppress
import json
import os
from pathlib import Path

import pymysql

from financial_envelopes import encrypt_envelope, snapshot_decryptor


class CreditCipherError(Exception):
    """A retained or generated envelope could not be used."""


def call(cursor, statement, arguments):
    cursor.execute(statement, arguments)
    row = cursor.fetchone()
    while cursor.nextset():
        pass
    return row


def load_credit_keys(keyring_path):
    config = json.loads(Path(keyring_path).read_text(encoding='utf-8'))
    keys = {name: base64.b64decode(value, validate=True) for name, value in config['keys'].items()}
    current = config['current']
    if current not in keys or len(current) > 70:
        raise ValueError('Invalid current Lending key')
    return current, keys


def credit_connection():
    return pymysql.connect(
        user=os.environ['LENDING_CREDIT_MYSQL_USER'], password=os.environ.get('LENDING_CREDIT_MYSQL_PASSWORD', ''),
        database=os.environ.get('ENTITLEMENTS_DATABASE', 'micro_lending_midterm_demo'),
        autocommit=True, charset='utf8mb4',
        unix_socket=os.environ.get('MYSQL_UNIX_SOCKET') or '/tmp/mysql.sock',
        connect_timeout=5, read_timeout=25, write_timeout=10,
    )


def make_credit_handler(keyring_path):
    current, keys = load_credit_keys(keyring_path)
    decrypt = snapshot_decryptor(keys)
    # Check required configuration before the process accepts requests.
    if not os.environ.get('LENDING_CREDIT_MYSQL_USER'):
        raise ValueError('Configure the private Lending credit login')

    def handle(actor, context, action, request_id, version=None, reason=None, amount=None, reference=None):
        with credit_connection() as connection, connection.cursor() as cursor:
            try:
                cursor.execute('SET @ml_signed_in_user=%s, @ml_context=UNHEX(%s)', (actor, context))
                prepared = call(cursor, 'CALL sp_prepare_credit(%s,%s,%s,%s,%s,%s)',
                                (action, request_id, version, reason, amount, reference))
                if len(prepared) == 1:
                    receipt, = prepared
                else:
                    income, obligations, context_hex, kind = prepared
                    try:
                        income = decrypt(income, request_id=request_id, context_hex=context_hex,
                                         field='SubmittedIncomeCipher')
                        obligations = decrypt(obligations, request_id=request_id, context_hex=context_hex,
                                               field='SubmittedObligationsCipher')
                    except ValueError:
                        raise CreditCipherError() from None
                    burden, = call(cursor, 'CALL sp_calculate_credit(%s,%s)', (income, obligations))
                    try:
                        envelope = encrypt_envelope(current, keys[current], 'RequestEvaluation',
                                                    f'{request_id}/{kind}/{context_hex}',
                                                    'PlatformBurdenCipher', burden)
                    except ValueError:
                        raise CreditCipherError() from None
                    receipt, = call(cursor, 'CALL sp_finish_credit(%s)', (envelope,))
            except Exception:
                with suppress(pymysql.MySQLError):
                    connection.rollback()
                raise
        if isinstance(receipt, bytes):
            receipt = receipt.decode('utf-8')
        status, document = receipt.split('\n', 1)
        return int(status), json.loads(document)

    return handle
