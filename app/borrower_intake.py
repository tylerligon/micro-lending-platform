"""Borrower workspace, scoped writes and post-commit assessment dispatch."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from decimal import Decimal
import base64
import json
import logging
import os
from pathlib import Path
import re

import pymysql
from pymysql.cursors import DictCursor
from delegated_identity import DelegatedIdentity, configured_key

from admin_console import ActionError, classify
from assessment import assess_request
from financial_envelopes import decrypt_envelope, encrypt_envelope, snapshot_decryptor


def connect(account):
    return pymysql.connect(
        user=os.environ[f'LENDING_{account}_MYSQL_USER'],
        password=os.environ.get(f'LENDING_{account}_MYSQL_PASSWORD', ''),
        database=os.environ.get('ENTITLEMENTS_DATABASE', 'micro_lending_midterm_demo'),
        unix_socket=os.environ.get('MYSQL_UNIX_SOCKET') or '/tmp/mysql.sock',
        charset='utf8mb4', autocommit=True, binary_prefix=True, connect_timeout=5, read_timeout=15, write_timeout=10)


def collect(cursor):
    result = []
    while True:
        if cursor.description:
            result.append(cursor.fetchall())
        if not cursor.nextset():
            return result


def unsigned(value, minimum=0):
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,20}', value):
        raise ValueError('Invalid identifier or version')
    number = int(value)
    if not minimum <= number <= 2**64 - 1:
        raise ValueError('Invalid identifier or version')
    return number


def serialize(row):
    return {name: (str(value) if isinstance(value, Decimal) or
                   (value is not None and name in ('RequestID','EvaluationID','RowVersion'))
                   else value.isoformat() + 'Z' if isinstance(value, datetime) else value)
            for name, value in row.items()}


def form_fields(fields, choices):
    options = defaultdict(list)
    for item in choices:
        options[item['IndicatorCode']].append({'value': item['ValueCode'], 'label': item['Label']})
    forms = defaultdict(list)
    for field in fields:
        forms[field['FormCode']].append({
            'name': field['FieldCode'], 'label': field['Label'], 'type': field['FieldType'],
            'required': bool(field['IsRequired']), 'maxLength': field['MaxLength'],
            'min': str(field['MinAmount']) if field['MinAmount'] is not None else None,
            'max': str(field['MaxAmount']) if field['MaxAmount'] is not None else None,
            'options': options[field['IndicatorCode']],
        })
    return forms


def validate(fields, data, extra=()):
    if data.keys() - {field['name'] for field in fields} - set(extra):
        raise ValueError('Unexpected input')
    result = {}
    for field in fields:
        name = field['name']
        value = data.get(name, '')
        valid = isinstance(value, str)
        if valid:
            value = value.strip()
            if not value and not field['required']:
                result[name] = value
                continue
            if field['type'] == 'select':
                valid = value in {option['value'] for option in field['options']}
            elif field['type'] == 'money':
                valid = bool(re.fullmatch(r'(0|[1-9][0-9]{0,15})(\.[0-9]{1,2})?', value))
                if valid:
                    amount = Decimal(value)
                    valid = Decimal(field['min']) <= amount <= Decimal(field['max'])
                    value = format(amount, '.2f')
            else:
                valid = bool(value) and len(value) <= field['maxLength']
        if not valid:
            raise ActionError('INVALID_FIELD', 422, details={'field': name})
        result[name] = value
    return result


def make_borrower_handler(keyring_path):
    intake_user = os.environ.get('LENDING_INTAKE_MYSQL_USER')
    worker_user = os.environ.get('LENDING_ASSESSMENT_MYSQL_USER')
    if not intake_user or not worker_user or intake_user == worker_user:
        raise ValueError('Configure distinct intake and assessment MySQL accounts')
    config = json.loads(Path(keyring_path).read_text(encoding='utf-8'))
    keys = {name: base64.b64decode(value, validate=True) for name, value in config['keys'].items()}
    current = config['current']
    if current not in keys or len(current) > 70:
        raise ValueError('Invalid intake encryption key')
    snapshot = snapshot_decryptor(keys)

    def encrypt(table, binding, field, value):
        return encrypt_envelope(current, keys[current], table, binding, field, value)

    profile_fields = ('MonthlyIncomeCipher', 'ExternalObligationsCipher')

    def open_profile(actor, income, obligations):
        try:
            return tuple(decrypt_envelope(keys, value, 'BorrowerProfile', actor, field)
                         for field, value in zip(profile_fields, (income, obligations)))
        except ValueError:
            raise ActionError('PROFILE_ENVELOPE_INVALID', 409) from None

    def assess(request_id):
        try:
            # The worker has its own grant set and no signed-in human context.
            with closing(connect('ASSESSMENT')) as worker:
                with worker.cursor() as cursor:
                    cursor.execute('SET SESSION innodb_lock_wait_timeout=3')
                assess_request(worker, request_id, snapshot)
        except (ValueError, pymysql.MySQLError):
            # The committed request and its original evaluation are safe to resume.
            return False
        return True

    def recover(stop):
        after, through = 0, None
        while not stop.is_set():
            try:
                with closing(connect('ASSESSMENT')) as worker, worker.cursor() as cursor:
                    ((through,),), candidates = call(cursor, 'CALL sp_pending_assessment_requests(%s,%s)',
                                                     after, through)
            except pymysql.MySQLError as error:
                logging.error('Assessment recovery scan failed (MySQL %s)', error.args[0])
            else:
                for (request_id,) in candidates:
                    if stop.is_set():
                        return
                    if not assess(request_id):
                        logging.warning('Assessment recovery did not finish request %d', request_id)
                if candidates:
                    after = candidates[-1][0]
                else:
                    after, through = 0, None
            stop.wait(5)

    def delegated(identity, cursor, operation, *args):
        identity.execute(cursor, operation, *args)
        return collect(cursor)

    def workspace(identity, cursor, request_id=None, before=None):
        fields, options, transitions, (access,), requests = delegated(
            identity, cursor, 'borrower_workspace', request_id, before)
        return form_fields(fields, options), transitions, access, requests

    def handle(actor, context, method, route, data, request_id=None, before=None):
        try:
            with closing(connect('INTAKE')) as connection, connection.cursor(DictCursor) as cursor:
                cursor.execute('SET SESSION innodb_lock_wait_timeout=3')
                identity = DelegatedIdentity(connection, configured_key('INTAKE_'), actor, context)
                forms, transitions, access, requests = workspace(identity, cursor, request_id, before)
                if request_id is not None and not requests:
                    raise ActionError('UNKNOWN_TARGET', 404)

                if method == 'GET':
                    profile = None
                    if access['RowVersion'] is not None:
                        try:
                            income, obligations = open_profile(actor, *(access[field] for field in profile_fields))
                        except ActionError:
                            profile = {'RowVersion': str(access['RowVersion']), 'needsReplacement': True}
                        else:
                            profile = {'RowVersion': str(access['RowVersion']), 'monthlyIncome': income,
                                       'externalObligations': obligations}
                    return 200, {
                        'forms': forms, 'transitions': transitions, 'profile': profile,
                        'canSaveProfile': bool(access['CanSaveProfile']),
                        'canResume': bool(access['CanResume']),
                        'canReadRequests': bool(access['CanReadRequests']),
                        'requests': [serialize(row) for row in requests[:20]],
                        'nextBefore': str(requests[19]['RequestID']) if len(requests) > 20 else None,
                    }

                if route == 'profile':
                    if not access['CanSaveProfile']:
                        raise ActionError('ROLE_REQUIRED', 403)
                    profile = validate(forms['profile'], data, ('expectedVersion',))
                    version = data['expectedVersion']
                    amounts = (profile['monthlyIncome'], profile['externalObligations'])
                    [[row]] = delegated(identity, cursor, 'save_profile', None if version is None else unsigned(version), *amounts,
                                   *(encrypt('BorrowerProfile', actor, field, value)
                                     for field, value in zip(profile_fields, amounts)))
                    return 200, serialize(row)

                if route in ('create', 'edit'):
                    fields = forms['draft']
                    preset = data.get('purposePreset', '')
                    if preset != '':
                        options = next((field['options'] for field in fields
                                        if field['name'] == 'purposePreset'), ())
                        label = next((option['label'] for option in options if option['value'] == preset), None)
                        if label is None:
                            raise ActionError('INVALID_FIELD', 422, details={'field': 'purposePreset'})
                        data = {**data, 'purpose': label}
                    draft = validate(fields, data, ('expectedVersion',) if route == 'edit' else ())
                    terms = (draft['purpose'], draft['principal'], int(draft['installmentCount']))
                    if preset:
                        version = unsigned(data['expectedVersion']) if route == 'edit' else None
                        [[row]] = delegated(identity, cursor, 'save_draft_with_purpose_preset',
                                            request_id, version, preset, *terms)
                        return (201 if route == 'create' else 200), serialize(row)
                    if route == 'create':
                        [[row]] = delegated(identity, cursor, 'create_loan_request', *terms)
                        return 201, serialize(row)
                    [[row]] = delegated(identity, cursor, 'update_loan_request', request_id, unsigned(data['expectedVersion']), *terms)
                    return 200, serialize(row)

                if data.keys() != {'expectedVersion'}:
                    raise ValueError('Expected version required')
                version = unsigned(data['expectedVersion'])
                request = requests[0]
                if request['RequestState'] == 'Submitted':
                    delegated(identity, cursor, 'borrower_resume_assessment', request_id, version)
                else:
                    [[prepared]] = delegated(identity, cursor, 'prepare_submission', request_id, version)
                    prepared_context = prepared['ContextHex'].lower()
                    income, obligations = open_profile(actor, prepared['IncomeCipher'], prepared['ObligationsCipher'])
                    delegated(identity, cursor, 'submit_request', request_id,
                         bytes.fromhex(prepared_context), income, obligations,
                         encrypt('LoanRequest', request_id, 'SubmittedIncomeCipher', income),
                         encrypt('LoanRequest', request_id, 'SubmittedObligationsCipher', obligations),
                         encrypt('RequestEvaluation', f'{request_id}/Submission/{prepared_context}',
                                 'PlatformBurdenCipher', format(prepared['PlatformBurden'], '.2f')))
            finished = assess(request_id)
            with closing(connect('INTAKE')) as connection, connection.cursor(DictCursor) as cursor:
                identity = DelegatedIdentity(connection, configured_key('INTAKE_'), actor, context)
                *_, records = workspace(identity, cursor, request_id)
                if not records:
                    raise ActionError('UNKNOWN_TARGET', 404)
                row = serialize(records[0])
            return (200 if finished or row['CompletedAt'] else 202), row
        except pymysql.MySQLError as error:
            if error.args == (1644, 'Purpose preset unavailable or changed'):
                raise ActionError('INVALID_FIELD', 422, 1644, details={'field': 'purposePreset'}) from None
            raise classify(int(error.args[0]), str(error)) from None

    return handle, recover
