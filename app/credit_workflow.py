"""Keep review and funding eligibility on one private Lending DB connection."""
import base64
from contextlib import suppress
import json
import os
from pathlib import Path

import pymysql

from delegated_identity import DelegatedIdentity, configured_key, service_connection
from financial_envelopes import encrypt_envelope, snapshot_decryptor


class CreditCipherError(Exception):
    """A retained or generated envelope could not be used."""


def load_credit_keys(keyring_path):
    config = json.loads(Path(keyring_path).read_text(encoding='utf-8'))
    keys = {name: base64.b64decode(value, validate=True) for name, value in config['keys'].items()}
    current = config['current']
    if current not in keys or len(current) > 70:
        raise ValueError('Invalid current Lending key')
    return current, keys


def credit_connection():
    return service_connection('CREDIT_')


def delegated(identity, cursor, operation, *arguments):
    identity.execute(cursor, operation, *arguments)
    row = cursor.fetchone()
    while cursor.nextset():
        pass
    return row


def make_credit_handler(keyring_path):
    current, keys = load_credit_keys(keyring_path)
    decrypt = snapshot_decryptor(keys)
    # Check required configuration before the process accepts requests.
    if not os.environ.get('LENDING_CREDIT_MYSQL_USER'):
        raise ValueError('Configure the private Lending credit login')

    def handle(actor, context, action, request_id, version=None, reason=None, amount=None, reference=None):
        with credit_connection() as connection, connection.cursor() as cursor:
            try:
                cursor.execute('SET SESSION innodb_lock_wait_timeout=3')
                identity = DelegatedIdentity(connection, configured_key('CREDIT_'), actor, context)
                prepared = delegated(identity, cursor, 'prepare_credit',
                                     action, request_id, version, reason, amount, reference)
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
                    burden, = delegated(identity, cursor, 'calculate_credit', income, obligations)
                    try:
                        envelope = encrypt_envelope(current, keys[current], 'RequestEvaluation',
                                                    f'{request_id}/{kind}/{context_hex}',
                                                    'PlatformBurdenCipher', burden)
                    except ValueError:
                        raise CreditCipherError() from None
                    receipt, = delegated(identity, cursor, 'finish_credit', envelope)
            except Exception:
                with suppress(pymysql.MySQLError):
                    connection.rollback()
                raise
        if isinstance(receipt, bytes):
            receipt = receipt.decode('utf-8')
        status, document = receipt.split('\n', 1)
        return int(status), json.loads(document)

    return handle
