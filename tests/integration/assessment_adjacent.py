"""Verify assessment-adjacent integration on disposable MySQL and real Chromium."""

import argparse
from contextlib import contextmanager
from decimal import Decimal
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
sys.path[:0] = [str(ROOT / name) for name in ('app', 'tests/reporting', 'tests/lending')]
from admin_console import make_server
from fixtures import seed_pending
from lending import FrozenMoney
from live_quarterly import ODS, connect, rows, server
from repayment_flow import dashboard, load_and_reconcile, reporting_services, selected_quarters
from security import hash_password
from telemetry import Telemetry

BASE = 'f2b85ac'
DEMO = 'micro_lending_midterm_demo'
FIXTURE = 'database/04_seed/020_midterm_sample_data.sql'
POLICY_TABLES = {'permission', 'rolepermission', 'requestworkflowaction', 'requestworkflowtransition'}


def install(directory, script, database=ODS, baseline=None):
    def source(name):
        if isinstance(baseline, Path):
            return (baseline / name).read_text()
        if baseline:
            return subprocess.check_output(['git', 'show', f'{baseline}:{name}'], cwd=ROOT).decode()
        return (ROOT / name).read_text()

    scratch = directory / 'install.sql'
    for line in source('database/manifest.txt').splitlines():
        if line == f'# {FIXTURE}' and database == DEMO:
            line = FIXTURE
        if line.startswith('database/'):
            create = line.endswith('/00_create_database.sql')
            sql = source(line)
            scratch.write_text(sql.replace(f'CREATE DATABASE {ODS}', f'CREATE DATABASE {database}') if create else sql)
            script(scratch, None if create else database)


def grant(directory, script, database, filename, original_schema=ODS):
    path = directory / filename
    path.write_text((ROOT / 'database' / filename).read_text().replace(original_schema, database))
    script(path, database)


def login_paths(directory, sock, accounts):
    client = Path(os.environ['MYSQL_CLIENT_BIN']).resolve()
    env = {'MYSQL_BIN': str(client), 'MYSQL_TEST_LOGIN_FILE': str(directory / 'login.cnf')}
    for profile, user in accounts.items():
        subprocess.run([str(client.with_name('mysql_config_editor')), 'set', f'--login-path={profile}',
                        f'--user={user}', f'--socket={sock}'], env={**os.environ, **env}, check=True)
    return env


def upgrade(directory, sock, script, root, baseline=BASE):
    install(directory, script, DEMO, baseline=baseline)
    root.select_db(DEMO)
    for account in ('ta_admin', 'ta_auditor', 'repay_gateway'):
        rows(root, f"CREATE USER '{account}'@'localhost'")
    grant(directory, script, DEMO, 'temporal_reader_grants.sql', 'micro_lending_midterm_test')
    grant(directory, script, DEMO, 'repayment_grants.sql')
    with connect(sock, 'repay_gateway', DEMO) as repay:
        original_repay_grants = rows(repay, 'SHOW GRANTS')
    with connect(sock, 'ta_admin', DEMO) as reader:
        before_audit = rows(reader, 'CALL sp_temporal_changes(101,NULL,NULL,NULL,NULL,NULL,NULL)')
        assert before_audit
    before = {name: set(rows(root, f'SELECT * FROM `{name}`'))
              for name, _ in rows(root, "SHOW FULL TABLES WHERE Table_type='BASE TABLE'")}
    env = {**os.environ, **login_paths(directory, sock, {'integration': 'root'}),
           'MYSQL_LOGIN_PATH': 'integration', 'MYSQL_DATABASE': DEMO}
    command = ['bash', 'build/upgrade_assessment_adjacent.sh']
    subprocess.run(command, cwd=ROOT, env=env, check=True)
    for name, original in before.items():
        after = set(rows(root, f'SELECT * FROM `{name}`'))
        assert (original <= after if name.lower() in POLICY_TABLES else original == after), name
    rejected = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    assert rejected.returncode and not rejected.stdout and 'Inspect the target' in rejected.stderr, rejected
    with connect(sock, 'ta_admin', DEMO) as reader:
        assert rows(reader, 'CALL sp_temporal_changes(101,NULL,NULL,NULL,NULL,NULL,NULL)') == before_audit
    with connect(sock, 'repay_gateway', DEMO) as repay:
        assert rows(repay, 'SHOW GRANTS') == original_repay_grants
    source = 'the Dec 2 source snapshot' if isinstance(baseline, Path) else baseline
    print(f'PASS upgrade from {source}: {len(before)} prior tables, old audit results, reader and posting grants, '
          'and early rerun refusal')


@contextmanager
def console(directory, env):
    with patch.dict(os.environ, env):
        app = make_server(0, Telemetry(directory / 'telemetry'))
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{app.server_port}'
        finally:
            app.shutdown()
            app.server_close()
            thread.join(timeout=10)


def browser(url, mode, **fixture):
    for setting in ('NODE_PATH', 'CHROMIUM_BIN'):
        if not os.environ.get(setting):
            raise SystemExit(f'Set {setting} to run the Chromium integration.')
    return json.loads(subprocess.run(
        [os.environ.get('NODE_BIN', 'node'), str(Path(__file__).with_name('assessment_adjacent.cjs')), url, mode],
        input=json.dumps(fixture), capture_output=False, stdout=subprocess.PIPE, text=True, check=True, timeout=90
    ).stdout)


def exercise(directory, sock, script, root):
    install(directory, script)
    root.select_db(ODS)
    script(ROOT / 'tests/reporting/quarterly_seed.sql', ODS)
    reporting_services(script, root)
    password, delegation_key, lending_key = secrets.token_urlsafe(18), secrets.token_bytes(32), secrets.token_bytes(32)
    for account in ('console_operator', 'identity_gateway', 'identity_pruner', 'ta_admin', 'ta_auditor',
                    'lending_gateway', 'lending_expirer', 'repayment_form_admin'):
        rows(root, f"CREATE USER '{account}'@'localhost'")
    grant(directory, script, ODS, 'entitlements_console_grants.sql', DEMO)
    for filename in ('delegated_identity_grants.sql', 'lending_grants.sql', 'repayment_form_grants.sql'):
        grant(directory, script, ODS, filename)
    rows(root, "INSERT INTO DelegationSigner VALUES ('identity_gateway@localhost',%s)", (delegation_key,))
    rows(root, "INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash) VALUES "
               "(6,'admin','Fictional Administrator','admin6',X'01','fixture'),"
               "(7,'new-borrower','Fictional Applicant','borrower7',X'01','fixture'),"
               "(8,'other-borrower','Fictional Other','borrower8',X'01','fixture')")
    rows(root, "INSERT INTO UserRole (UserID,RoleCode) VALUES (6,'Administrator'),(7,'Borrower'),(8,'Borrower')")
    rows(root, 'UPDATE `User` SET PasswordHash=%s', (hash_password(password),))
    rows(root, "INSERT INTO TemporalReaderBinding VALUES ('ta_admin@localhost',6),('ta_auditor@localhost',5)")
    for routine in ('sp_temporal_changes', 'sp_temporal_as_of'):
        rows(root, f"GRANT EXECUTE ON PROCEDURE {ODS}.{routine} TO 'ta_admin'@'localhost','ta_auditor'@'localhost'")
    profiles = {'console': 'console_operator', 'audit-admin': 'ta_admin', 'audit-auditor': 'ta_auditor'}
    lending_config = directory / 'lending.cnf'
    lending_config.write_text(f'[client]\nuser=lending_gateway\nsocket={sock}\ndatabase={ODS}\n')
    lending_config.chmod(0o600)
    env = {**login_paths(directory, sock, profiles), 'MYSQL_LOGIN_PATH': 'console',
           'ENTITLEMENTS_DATABASE': ODS, 'MYSQL_UNIX_SOCKET': str(sock),
           'DELEGATION_DB_USER': 'identity_gateway', 'DELEGATION_DB_PASSWORD': '',
           'DELEGATION_KEY_HEX': delegation_key.hex(),
           'LENDING_MYSQL_CNF': str(lending_config), 'LENDING_KEY_ID': 'integration',
           'LENDING_KEY_HEX': lending_key.hex(),
           'AUDIT_READER_LOGIN_PATHS': json.dumps({'5': 'audit-auditor', '6': 'audit-admin'})}

    request = 202
    seed_pending(root, FrozenMoney('integration', lending_key), request, 7)
    day, quarter = rows(root, "SELECT UTC_DATE(), CONCAT(YEAR(UTC_DATE()),'-Q',QUARTER(UTC_DATE()))")[0]
    quarters = selected_quarters(quarter)
    warehouse = directory / 'warehouse.duckdb'
    with console(directory, env) as url:
        activation = browser(url, 'lending', password=password, request=str(request))
        (loan,), = rows(root, 'SELECT LoanID FROM Loan WHERE RequestID=%s', (request,))
        assert str(loan) == activation['loanID']
        assert rows(root, 'SELECT Amount,CommitmentState FROM FundingCommitment WHERE RequestID=%s '
                          'ORDER BY CommitmentID', (request,)) == ((350, 'Applied'), (100, 'Applied'), (150, 'Applied'))
        assert rows(root, 'SELECT ScheduledPrincipal FROM Installment WHERE LoanID=%s ORDER BY InstallmentNumber',
                    (loan,)) == ((200,), (200,), (200,))
        before = load_and_reconcile(sock, warehouse, quarters, root)
        day_before, _ = dashboard(sock, root, day)
        rows(root, "CALL sp_set_account_status(6,7,0,'Restricted','Fictional integration restriction')")
        receipt = browser(url, 'repayment', password=password, borrower='new-borrower', borrowerId=7,
                          loan=str(loan), request=str(request), amount='600.00')
    assert receipt['amount'] == '600.00' and receipt['outstandingAfter'] == '0.00'
    assert receipt['loanState'] == 'Repaid' and receipt['repaymentNumber'] == 1, receipt
    actual = rows(root, 'SELECT InstallmentNumber,AllocatedPrincipal FROM RepaymentAllocation '
                       'WHERE LoanID=%s AND RepaymentNumber=1 ORDER BY InstallmentNumber', (loan,))
    assert actual == ((1, 200), (2, 200), (3, 200)), actual
    history = rows(root, 'SELECT BIN_TO_UUID(CorrelationID),TechnicalAccount,VerifiedUserID '
                         'FROM RepaymentHistory WHERE LoanID=%s AND RepaymentNumber=1', (loan,))
    (correlation, account, actor), = history
    assert (account, actor) == ('identity_gateway@localhost', 7), history
    events = rows(root, 'SELECT EventType,TechnicalAccount,ActorUserID,InitiatingUserID,ServiceActor FROM AuditEvent '
                        'WHERE ContextID=UUID_TO_BIN(%s) ORDER BY EventType', (correlation,))
    assert events == (('LoanCompleted', account, None, actor, 'RepaymentCompletion'),
                      ('RepaymentPosted', account, actor, None, None)), events
    day_after, details = dashboard(sock, root, day)
    assert day_after - day_before == Decimal('600.00') and (loan, 1) in [row[:2] for row in details]
    after = load_and_reconcile(sock, warehouse, quarters, root)
    paid = lambda report: next(row['repaid_principal_cents'] for row in report[2] if row['quarter'] == quarter)
    assert paid(after) - paid(before) == 60000
    assert len(after[0]['repayments']) == len(before[0]['repayments']) + 1
    assert load_and_reconcile(sock, warehouse, quarters, root) == after
    print(f'PASS seeded PendingReview {request} through review, three contributions and loan {loan}, '
          'then a Restricted borrower browser repayment/replay/denials, linked Audit Trail and two actor identities. '
          'Dashboard and quarterly increased 60000 cents and publication replay was unchanged.')


def exercise_operational(directory, sock, script, root, database):
    root.select_db(database)
    accounts = ('console_operator', 'lending_gateway', 'lending_expirer', 'delinquency_worker',
                'identity_gateway', 'identity_pruner', 'repayment_form_admin')
    for account in accounts:
        rows(root, f"CREATE USER '{account}'@'localhost'")
    for filename in ('entitlements_console_grants.sql', 'oversight_notes_grants.sql'):
        grant(directory, script, database, filename, DEMO)
    for filename in ('lending_grants.sql', 'delinquency_grants.sql',
                     'operational_report_grants.sql', 'delegated_identity_grants.sql',
                     'repayment_form_grants.sql'):
        grant(directory, script, database, filename)

    users = {'admin': 'ops_admin', 'lender1': 'ops_lender1', 'lender2': 'ops_lender2',
             'borrower': 'ops_borrower', 'auditor': 'ops_auditor', 'outsider': 'ops_outsider'}
    roles = ('Administrator', 'Lender', 'Lender', 'Borrower', 'Auditor', 'Lender')
    password, delegation_key, lending_key = secrets.token_urlsafe(18), secrets.token_bytes(32), secrets.token_bytes(32)
    hashed_password = hash_password(password)
    for actor, (login, role) in enumerate(zip(users.values(), roles, strict=True), start=901):
        rows(root, 'INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash) '
                   'VALUES (%s,%s,%s,%s,X\'01\',%s)', (actor, login, login, f'ops-{actor}', hashed_password))
        rows(root, 'INSERT INTO UserRole (UserID,RoleCode) VALUES (%s,%s)', (actor, role))
    rows(root, "INSERT INTO DelegationSigner VALUES ('identity_gateway@localhost',%s)", (delegation_key,))
    config = directory / 'operational-lending.cnf'
    config.write_text(f'[client]\nuser=lending_gateway\nsocket={sock}\ndatabase={database}\n')
    config.chmod(0o600)
    env = {**login_paths(directory, sock, {'console': 'console_operator'}), 'MYSQL_LOGIN_PATH': 'console',
           'ENTITLEMENTS_DATABASE': database, 'MYSQL_UNIX_SOCKET': str(sock),
           'LENDING_MYSQL_CNF': str(config), 'LENDING_KEY_ID': 'operations', 'LENDING_KEY_HEX': lending_key.hex(),
           'DELEGATION_DB_USER': 'identity_gateway', 'DELEGATION_DB_PASSWORD': '',
           'DELEGATION_KEY_HEX': delegation_key.hex()}
    request = 902
    seed_pending(root, FrozenMoney('operations', lending_key), request, 904)
    (month,), = rows(root, "SELECT DATE_FORMAT(UTC_DATE(),'%Y-%m')")
    month_start = month + '-01'
    (baseline,), = rows(root, 'SELECT COALESCE(SUM(Amount),0) FROM Repayment '
                        'WHERE PostedAt>=%s AND PostedAt<DATE_ADD(%s, INTERVAL 1 MONTH)', (month_start, month_start))
    fixture = {'password': password, 'request': str(request), 'users': users, 'month': month,
               'monthlyTotal': f'{baseline + Decimal(600):.2f}'}
    with console(directory, env) as url:
        note = browser(url, 'operational-request', **fixture)
        assert rows(root, 'SELECT NoteText FROM OversightNote WHERE NoteID=%s', (note['noteID'],))
        activation = browser(url, 'lending', **fixture)
        result = browser(url, 'operational-loan', loan=activation['loanID'], **fixture)
    (loan,), = rows(root, 'SELECT LoanID FROM Loan WHERE RequestID=%s', (request,))
    assert str(loan) == activation['loanID'] and result['outstandingAfter'] == '0.00'
    assert rows(root, 'SELECT COUNT(*),SUM(Amount) FROM Repayment WHERE LoanID=%s', (loan,)) == ((1, 600),)
    assert rows(root, 'SELECT NoteText,CorrectsNoteID FROM OversightNote WHERE LoanID=%s ORDER BY NoteID',
                (loan,)) == (('Check repayment progress.', None), ('Correction: borrower contacted.', int(result['originalNote'])))
    print(f'PASS Chrome on {database}: request note appears in queue, review and funding create loan {loan}, '
          'loan correction keeps original, administrator evaluates, lender scope holds, borrower repays $600, '
          'and Auditor monthly total includes that payment')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upgrade', action='store_true', help='upgrade the populated f2b85ac ODS')
    parser.add_argument('--dec2-baseline', type=Path,
                        help='upgrade the populated pre-operations Dec 2 source checkout at this path')
    parser.add_argument('--operational', action='store_true', help='exercise all three operational pages in Chrome')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='ml-verify-', dir='/tmp') as tmp:
        directory = Path(tmp)
        with server(directory) as (sock, script), connect(sock) as root:
            if args.dec2_baseline or args.upgrade:
                upgrade(directory, sock, script, root, args.dec2_baseline or BASE)
                if args.operational:
                    exercise_operational(directory, sock, script, root, DEMO)
            elif args.operational:
                install(directory, script)
                exercise_operational(directory, sock, script, root, ODS)
            else:
                exercise(directory, sock, script, root)


if __name__ == '__main__':
    main()
