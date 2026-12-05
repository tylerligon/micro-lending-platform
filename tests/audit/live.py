"""Exercise the Audit Trail against a disposable MySQL server and Chromium."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / path) for path in ('app', 'tests/entitlements', 'tests/temporal')]
from admin_console import literal, make_server
from dashboard_checks import Client
from audit_trail import AS_OF_PATH, CHANGES_PATH
from run import FIXTURE, Server, UPGRADE
from security import hash_password
from telemetry import Telemetry

REASON = 'Fictional <review> detail'


def mysql_selector(directory, db):
    """Use isolated option files to emulate named login-path connection settings."""
    users = {'console': 'console_operator', 'audit-admin': 'ta_admin', 'audit-auditor': 'ta_auditor',
             'audit-mismatch': 'ta_auditor'}
    files = {}
    for path, user in users.items():
        file = directory / (path + '.cnf')
        fd = os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as handle:
            handle.write(f'[client]\nprotocol=SOCKET\nsocket={db.socket}\nuser={user}\n'
                         f'password={db.users[user]}\ndefault-character-set=utf8mb4\n')
        files[path] = str(file)
    wrapper = directory / 'mysql-selector'
    unused_login_file = str(directory / 'unused-login.cnf')
    client = str(db.home / 'bin/mysql')
    wrapper.write_text(f'''#!{sys.executable}
import os
import sys
args = sys.argv[1:]
name = next(arg.split('=', 1)[1] for arg in args if arg.startswith('--login-path='))
options = {files!r}[name]
client = {client!r}
args = [arg for arg in args if not arg.startswith('--login-path=')]
os.environ['MYSQL_TEST_LOGIN_FILE'] = {unused_login_file!r}
os.execv(client, [client, '--defaults-file=' + options, *args])
''')
    wrapper.chmod(0o700)
    probe = subprocess.run([str(wrapper), '--login-path=console', '--batch', '--skip-column-names', UPGRADE],
                           input='SELECT USER()', text=True, capture_output=True, check=True)
    assert probe.stdout.strip() == 'console_operator@localhost', probe.stdout
    return wrapper


def prepare(db, password):
    db.sql(f'CREATE DATABASE {UPGRADE} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci', database=None)
    for entry in (ROOT / 'database/manifest.txt').read_text().splitlines():
        if entry == '# database/04_seed/020_midterm_sample_data.sql':
            db.sql(FIXTURE.read_text())
        elif entry.startswith('database/') and not entry.endswith('/00_create_database.sql'):
            # The release census is verified by the shared evaluator.
            if '/05_validation/' not in entry:
                db.sql((ROOT / entry).read_text())
    for name in ('ta_admin', 'ta_auditor', 'console_operator', 'repay_gateway'):
        db.login(name)
    db.sql((ROOT / 'database/temporal_reader_grants.sql').read_text())
    db.sql((ROOT / 'database/entitlements_console_grants.sql').read_text().replace('micro_lending_midterm_demo', UPGRADE))
    db.sql((ROOT / 'database/repayment_grants.sql').read_text().replace('micro_lending_dev', UPGRADE))
    db.sql(f'UPDATE `User` SET PasswordHash={literal(hash_password(password))} WHERE UserID IN (1,4,5,6)')
    db.sql("CALL sp_post_repayment(1,'Borrower',502,'200','audit-screen-settlement')", user='repay_gateway')
    paid_at, correlation = db.sql(
        'SELECT ValidFrom,BIN_TO_UUID(CorrelationID) FROM RepaymentHistory '
        'WHERE LoanID=502 AND RepaymentNumber=3'
    ).split('\t')
    events = db.sql(
        f"SELECT EventType,Outcome FROM AuditEvent WHERE ContextID=UUID_TO_BIN('{correlation}') ORDER BY AuditEventID"
    ).splitlines()
    assert events == ['LoanCompleted\tSuccess', 'RepaymentPosted\tSuccess'], events

    db.sql(f'UPDATE LoanRequest SET TerminalReason={literal(REASON)} WHERE RequestID=102')
    start = db.sql('SELECT MAX(ValidFrom) FROM LoanRequestHistory WHERE RequestID=102')
    db.sql('UPDATE LoanRequest SET TerminalReason=NULL WHERE RequestID=102')
    end = db.sql('SELECT MAX(ValidFrom) FROM LoanRequestHistory WHERE RequestID=102')
    assert start < end
    db.sql('\n'.join(
        f'UPDATE LoanRequest SET RowVersion=RowVersion+1, TerminalReason={literal(f"Fixture {i}")} '
        'WHERE RequestID=102;' for i in range(110)
    ))

    for user in ('ta_admin', 'ta_auditor', 'console_operator'):
        db.sql('SELECT * FROM LoanHistory', user=user, error='denied')
        db.sql('UPDATE LoanHistory SET LoanState=LoanState', user=user, error='denied')
    db.sql("CALL sp_temporal_changes(102,NULL,NULL,NULL,NULL,NULL,NULL)", user='console_operator', error='denied')
    db.sql("SET @ml_temporal_expected_user=5; CALL sp_temporal_as_of(102,NULL,NULL,UTC_TIMESTAMP(6))",
           user='ta_auditor', error='permission denied')
    rows = db.sql(
        'SET @ml_temporal_row_limit=201; CALL sp_temporal_changes(102,NULL,NULL,NULL,NULL,NULL,NULL)',
        user='ta_admin',
    ).splitlines()
    assert len(rows) == 201, len(rows)
    print('PASS dedicated reader grants, raw access denial, mismatched binding denial and 201-row SQL cap')
    return dict(paid_at=paid_at, correlation=correlation, start=start, end=end, reason=REASON)


def login(url, user, password):
    client = Client(url)
    client.csrf = client.post('/login', {'login': user, 'password': password})['csrf']
    return client


def check_http(url, password, fixture):
    admin = login(url, 'demo5', password)
    auditor = login(url, 'demo6', password)
    borrower = login(url, 'demo1', password)
    mismatch = login(url, 'demo4', password)
    for path, body in (
        (CHANGES_PATH, {'request_id': '102'}),
        (AS_OF_PATH, {'request_id': '102', 'at': fixture['paid_at']}),
    ):
        Client(url).post(path, body, 401, 'NOT_AUTHENTICATED')
        borrower.post(path, body, 403)
        mismatch.post(path, body, 403)
    token, admin.csrf = admin.csrf, ''
    admin.post(CHANGES_PATH, {'request_id': 102}, 403)
    admin.csrf = token
    for path, body in (
        (CHANGES_PATH, {'request_id': '102', 'user_id': 6}),
        (CHANGES_PATH, {'table': 'Repayment', 'key': '502'}),
        (CHANGES_PATH, {'request_id': True}),
        (CHANGES_PATH, {'request_id': '18446744073709551616'}),
        (CHANGES_PATH, {'request_id': 102, 'until': '2026-02-31 00:00:00'}),
        (CHANGES_PATH, {'request_id': 102, 'from': fixture['end'], 'until': fixture['start']}),
        (AS_OF_PATH, {'request_id': 102, 'at': '2001-01-01 00:00:00'}),
    ):
        admin.post(path, body, 400, 'INVALID_INPUT')
    broad = admin.post(CHANGES_PATH, {'request_id': 102})
    assert broad['truncated'] and broad['limit'] == len(broad['rows']) == 200
    assert broad == admin.post(CHANGES_PATH, {'request_id': 102})
    paid = auditor.post(CHANGES_PATH, {'request_id': 102, 'from': fixture['paid_at'],
                                      'technical_account': 'repay_gateway@localhost'})['rows']
    assert {r['CorrelationID'] for r in paid} == {fixture['correlation']}
    assert {(r['SourceTable'], r['RecordKey']) for r in paid} == {
        ('Loan', '502'), ('Repayment', '502/3'), ('RepaymentAllocation', '502/3/3')
    }
    assert any(row['FieldName'] == 'LoanState' and (row['OldValue'], row['NewValue']) == ('Active', 'Repaid')
               for row in paid)
    payment = admin.post(CHANGES_PATH, {'table': 'Repayment', 'key': '502/3'})['rows']
    assert any(row['FieldName'] == 'Amount' and row['NewValue'] == '200.00' for row in payment)
    assert admin.post(CHANGES_PATH, {'request_id': 101, 'table': 'Repayment', 'key': '502/3'})['rows'] == []
    assert admin.post(CHANGES_PATH, {'request_id': 102, 'verified_user_id': 1})['rows'] == []
    base = {'request_id': 102, 'table': 'LoanRequest', 'key': '102'}
    period = base | {'from': fixture['start'], 'until': fixture['end']}
    before = next(r for r in admin.post(CHANGES_PATH, period)['rows'] if r['FieldName'] == 'TerminalReason')
    remaining = [r for r in admin.post(CHANGES_PATH, base | {'from': fixture['end']})['rows']
                 if r['FieldName'] == 'TerminalReason']
    hidden = next(r for r in auditor.post(CHANGES_PATH, period)['rows'] if r['FieldName'] == 'TerminalReason')
    assert (before['OldValue'], before['NewValue']) == (None, REASON), before
    assert (remaining[0]['OldValue'], remaining[0]['NewValue']) == (REASON, None), remaining[0]
    assert (hidden['OldValue'], hidden['NewValue']) == (None, None), hidden
    for client, at, expected in [(admin, fixture['start'], REASON), (admin, fixture['end'], None),
                                 (auditor, fixture['start'], None), (auditor, fixture['end'], None)]:
        fields = {r['FieldName']: r['FieldValue'] for r in client.post(AS_OF_PATH, base | {'at': at})['rows']}
        assert fields['TerminalReason'] == expected
        assert fields['SubmittedIncomeCipher'] is None and fields['SubmittedObligationsCipher'] is None
    print('PASS authenticated HTTP filters, linked $200 settlement, half-open NULL transitions, both redaction paths and bounded output')
    return auditor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mysql-home', required=True, type=Path)
    parser.add_argument('--browser', action='store_true')
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit('Run without Python -O so assertions execute.')
    with tempfile.TemporaryDirectory(prefix='cs437-audit-', dir='/tmp') as private:
        directory = Path(private)
        db = Server(args.mysql_home, directory, 23439)
        try:
            result = subprocess.run(db.args + ['--initialize-insecure'], timeout=45)
            if result.returncode:
                raise RuntimeError((directory / 'mysql.log').read_text())
            db.start()
            print('Private MySQL', db.sql('SELECT VERSION()', database=None))
            password = secrets.token_urlsafe(24)
            fixture = prepare(db, password)
            env = {
                'MYSQL_BIN': str(mysql_selector(directory, db)), 'MYSQL_LOGIN_PATH': 'console',
                'ENTITLEMENTS_DATABASE': UPGRADE,
                'AUDIT_READER_LOGIN_PATHS': '{"4":"audit-mismatch","5":"audit-admin","6":"audit-auditor"}',
            }
            with ExitStack() as resources:
                resources.enter_context(patch.dict(os.environ, env))
                server = make_server(0, telemetry=Telemetry(directory/'telemetry'))
                resources.callback(server.server_close)
                threading.Thread(target=server.serve_forever, daemon=True).start()
                resources.callback(server.shutdown)
                url = f'http://127.0.0.1:{server.server_port}'
                auditor = check_http(url, password, fixture)
                if args.browser:
                    subprocess.run(['node', str(Path(__file__).with_name('browser.cjs')), url],
                                   input=json.dumps(fixture | {'password': password}), text=True, timeout=90, check=True)
                db.sql("CALL sp_configure_permission(5,'Auditor','loan.read',NULL,0)")
                auditor.post(CHANGES_PATH, {'request_id': 102}, 403)
                auditor.post(AS_OF_PATH, {'request_id': 102, 'at': fixture['paid_at']}, 403)
                print('PASS already signed-in Auditor denied both read modes after live grant revocation')
        finally:
            db.stop()


if __name__ == '__main__':
    main()
