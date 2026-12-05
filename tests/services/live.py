"""Exercise three actual processes against one disposable MySQL and DuckDB setup."""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/reporting'))
sys.path.insert(0, str(ROOT / 'app'))
from live_quarterly import ODS, connect, denied, rows, server
from repayment_flow import reporting_services
from security import hash_password


def install_clock(root, *overrides):
    # Only disposable DB fixtures change the clock used by signed connections.
    rows(root, 'CREATE TABLE TestClock (CurrentAt DATETIME(6) NOT NULL) ENGINE=InnoDB')
    rows(root, 'INSERT INTO TestClock VALUES (fn_temporal_utc())')
    rows(root, 'DROP FUNCTION fn_temporal_utc')
    rows(root, """CREATE FUNCTION fn_temporal_utc() RETURNS DATETIME(6)
        NOT DETERMINISTIC READS SQL DATA SQL SECURITY DEFINER RETURN (SELECT CurrentAt FROM TestClock)""")
    for routine, wall_clock in overrides:
        definition = rows(root, f'SHOW CREATE PROCEDURE {routine}')[0][2]
        assert wall_clock in definition
        rows(root, f'DROP PROCEDURE {routine}')
        rows(root, definition.replace(wall_clock, 'fn_temporal_utc()'))


def set_clock(root, value):
    timestamp = datetime.fromisoformat(value).replace(tzinfo=None)
    rows(root, 'UPDATE TestClock SET CurrentAt=%s', (timestamp,))


def service_ports():
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(3)]
        for probe in sockets:
            probe.bind(('127.0.0.1', 0))
        return [probe.getsockname()[1] for probe in sockets]


def request(port, path, method='GET', data=None, headers=None):
    connection = HTTPConnection('127.0.0.1', port, timeout=35)
    headers = dict(headers or {})
    if data is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(data)
    try:
        connection.request(method, path, data, headers)
        response = connection.getresponse()
        return response.status, response.read(), response.getheader('Set-Cookie')
    finally:
        connection.close()


def api(port, path, method='GET', data=None, headers=None, *, status=200):
    actual, body, _ = request(port, path, method, data, headers)
    assert actual == status, (path, actual, body)
    return json.loads(body)


def login(port, user):
    status, body, cookie = request(port, '/login', 'POST',
                                   {'login': user, 'password': 'Fictional test password'},
                                   {'Origin': f'http://127.0.0.1:{port}'})
    assert status == 200, (status, body)
    return {'Cookie': cookie.split(';', 1)[0], 'X-CSRF-Token': json.loads(body)['csrf']}


@contextmanager
def process(directory, name, port, script, env, *args):
    if name == 'lending':
        fixture = directory / 'delegation-env.json'
        if fixture.exists():
            env = {**env, **json.loads(fixture.read_text())}
    logfile = directory / f'{name}.log'
    with logfile.open('wb') as log:
        with subprocess.Popen([sys.executable, script, '--port', str(port), *args],
                              cwd=ROOT, env=env, stdout=log, stderr=log) as child:
            try:
                for _ in range(100):
                    if child.poll() is not None:
                        raise RuntimeError(f'{name} exited during startup')
                    try:
                        assert api(port, '/healthz')['service'] == name
                        break
                    except OSError:
                        time.sleep(0.05)
                else:
                    raise RuntimeError(f'{name} did not start')
                yield
            except Exception:
                print(logfile.read_text(), file=sys.stderr)
                raise
            finally:
                if child.poll() is None:
                    child.terminate()


def install(directory, mysql, root):
    for path in (ROOT / 'database/manifest.txt').read_text().splitlines():
        if path.startswith('database/'):
            mysql(ROOT / path, None if path.endswith('/00_create_database.sql') else ODS)
    mysql(ROOT / 'tests/reporting/quarterly_seed.sql', ODS)
    reporting_services(mysql, root)
    root.select_db(ODS)
    rows(root, "CREATE USER 'console_operator'@'localhost', 'repay_gateway'@'localhost'")
    for filename in ('entitlements_console_grants.sql', 'lending_service_grants.sql', 'repayment_grants.sql'):
        path = directory / filename
        path.write_text((ROOT / 'database' / filename).read_text().replace('micro_lending_midterm_demo', ODS))
        mysql(path, ODS)
    delegation = {'LENDING_REPAYMENT_MYSQL_USER': 'repay_gateway'}
    for service, login in (('', 'console_operator'), ('INTAKE_', 'borrower_gateway'),
                           ('CREDIT_', 'credit_gateway'), ('REPAYMENT_', 'repay_gateway'),
                           ('FORM_', 'repayment_form_admin')):
        key = secrets.token_hex(32)
        rows(root, 'INSERT INTO DelegationSigner VALUES (%s,UNHEX(%s))', (login + '@localhost', key))
        delegation[f'LENDING_{service}DELEGATION_KEY_HEX'] = key
    fixture = directory / 'delegation-env.json'
    fixture.touch(mode=0o600)
    fixture.write_text(json.dumps(delegation))
    password_hash = hash_password('Fictional test password')
    rows(root, 'UPDATE `User` SET PasswordHash=%s WHERE UserID IN (1,5)', (password_hash,))
    # Verify the populated upgrade preserves both history and operational data.
    before = rows(root, 'SELECT * FROM RepaymentHistory ORDER BY HistoryID')
    mysql(ROOT / 'database/migrations/060_service_audit.sql', ODS)
    assert rows(root, 'SELECT * FROM RepaymentHistory ORDER BY HistoryID') == before
    for filename in ('entitlements_console_grants.sql', 'lending_service_grants.sql'):
        mysql(directory / filename, ODS)


def exercise(directory, sock, root):
    lending, dashboard, reporting = service_ports()
    origin = f'http://127.0.0.1:{lending}'
    day = datetime.now(timezone.utc).date()
    quarter = f'{day.year}-Q{(day.month - 1)//3 + 1}'
    common = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock))
    token = secrets.token_urlsafe(32)
    run_token = secrets.token_urlsafe(32)
    lending_env = dict(common, MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
                       MYSQL_LOGIN_PATH='cs437-isolated-no-login-path',
                       ENTITLEMENTS_LOG_DIR=str(directory / 'telemetry'), ODS_USER='quarterly_extract',
                       ODS_PASSWORD='', REPORTING_EXTRACT_TOKEN=token)
    reporting_env = dict(common, ODS_USER='unused_no_ods_login', REPORT_USER='quarterly_publish', REPORT_PASSWORD='',
                         BI_USER='quarterly_auditor', BI_PASSWORD='', REPORTING_EXTRACT_TOKEN=token,
                         REPORTING_RUN_TOKEN=run_token)
    report_args = ('--lending-url', origin, '--warehouse', str(directory / 'store.duckdb'),
                   '--quarters', *sorted({'2026-Q2', quarter}))
    report_auth = {'Authorization': f'Bearer {run_token}'}
    load_report = lambda: api(reporting, '/v1/loads', 'POST', headers=report_auth)
    report_rows = lambda: api(reporting, '/v1/quarters', headers=report_auth)['quarters']

    with connect(sock, 'console_operator', ODS) as runtime:
        denied(runtime, 'UPDATE Loan SET LoanState=LoanState')
        denied(runtime, 'SELECT * FROM RepaymentHistory')
        rows(runtime, 'SET @ml_signed_in_user=5')
        try:
            rows(runtime, "CALL sp_post_repayment(1,NULL,401,'1.00','mismatched-context')")
        except pymysql.MySQLError as error:
            assert error.args[0] == 1370, error
        else:
            raise AssertionError('Unsigned repayment routine was callable')
    assert rows(root, 'SELECT COUNT(*) FROM RepaymentHistory') == ((1,),)
    with process(directory, 'reporting', reporting, 'reporting/service.py', reporting_env, *report_args):
        with process(directory, 'lending', lending, 'app/lending_service.py', lending_env):
            api(lending, '/internal/v1/reporting-snapshot', status=401)
            api(reporting, '/v1/loads', 'POST', status=401)
            load_report()
            before = report_rows()

            with process(directory, 'dashboard', dashboard, 'app/dashboard_service.py', {},
                         '--lending-url', origin):
                assert request(dashboard, '/dashboard')[0] == 200
                api(lending, '/dashboard', status=404)
                auditor = login(dashboard, 'auditor')
                api(dashboard, '/dashboard/summary', 'POST', {'day': str(day)}, auditor)
                api(dashboard, '/repayments', 'POST', {}, auditor, status=404)
                api(lending, '/repayments', 'POST',
                    {'loan_id': 401, 'amount': '1.00', 'reference': 'auditor-denied'},
                    auditor, status=404)
                rows(root, "UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=1")
                borrower = login(lending, 'borrower')
                api(lending, '/repayments', 'POST',
                    {'loan_id': 401, 'amount': '1.00', 'reference': 'forged', 'actor': 5},
                    borrower, status=400)
                api(lending, '/repayments', 'POST',
                    {'loan_id': 401, 'amount': '900.00', 'reference': 'overpayment'},
                    borrower, status=400)
                assert rows(root, 'SELECT COUNT(*) FROM RepaymentHistory') == ((1,),)

            # Lending and reporting continue while the dashboard process is stopped.
            api(reporting, '/healthz')
            assert report_rows() == before
            payment = {'loan_id': '401', 'amount': '102.04', 'reference': 'service-settlement'}
            receipt = api(lending, '/repayments', 'POST', payment, borrower, status=201)
            assert receipt['loanState'] == 'Repaid' and receipt['outstandingAfter'] == '0.00'
            assert api(lending, '/repayments', 'POST', payment, borrower, status=201) == receipt
            conflict = api(lending, '/repayments', 'POST', dict(payment, amount='1.00'), borrower, status=409)
            assert conflict['error']['code'] == 'OPERATION_REFERENCE_CONFLICT'
            db_audit = rows(root, """SELECT ActorUserID, TechnicalAccount, OccurredAt, ContextID
                FROM AuditEvent WHERE EventType='RepaymentPosted' AND SubjectKey='401/2'""")
            assert len(db_audit) == 1
            actor, technical, occurred, context = db_audit[0]
            assert actor == 1 and technical == 'repay_gateway@localhost' and occurred.date() == day
            for table, where, count in (
                ('Repayment', 'RepaymentNumber=2', 1),
                ('RepaymentAllocation', 'RepaymentNumber=2', 3),
                ('Loan', "LoanState='Repaid'", 1),
            ):
                history = rows(root, f"""SELECT VerifiedUserID,TechnicalAccount,CorrelationID,ValidFrom
                    FROM {table}History WHERE LoanID=401 AND {where}""")
                assert len(history) == count
                assert all(row[:3] == (1, technical, context) and row[3].date() == day for row in history)
            assert rows(root, 'SELECT VerifiedUserID FROM RepaymentHistory WHERE RepaymentNumber=1') == ((None,),)
            assert rows(root, "SELECT COUNT(*) FROM AuditEvent WHERE Outcome='Denied' AND ActorUserID=5")[0][0]
            load_report()
            published = report_rows()
            assert sum(int(r['repaid_principal_cents']) for r in published) == 12549
            assert published != before
            load_report()
            assert report_rows() == published
            with process(directory, 'dashboard', dashboard, 'app/dashboard_service.py', {},
                         '--lending-url', origin):
                summary = api(dashboard, '/dashboard/summary', 'POST', {'day': str(day)}, auditor)
                details = api(dashboard, '/dashboard/repayments', 'POST',
                              {'day': str(day), 'context': summary['context'], 'offset': 0, 'size': 1}, auditor)
                assert details['rows'][0]['RepaymentNumber'] == '2'

        # Published data remains available with the lending process stopped.
        api(reporting, '/v1/loads', 'POST', headers=report_auth, status=503)
        assert report_rows() == published
    with process(directory, 'lending', lending, 'app/lending_service.py', lending_env):
        with process(directory, 'dashboard', dashboard, 'app/dashboard_service.py', {},
                     '--lending-url', origin):
            # Finished reports survive a restart, and lending/dashboard can run with reporting stopped.
            auditor = login(dashboard, 'auditor')
            api(dashboard, '/dashboard/summary', 'POST', {'day': str(day)}, auditor)
            api(lending, '/session', headers=auditor)
        with process(directory, 'reporting', reporting, 'reporting/service.py', reporting_env, *report_args):
            assert report_rows() == published
            load_report()
            assert report_rows() == published


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lending-services-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock, mysql), connect(sock) as root:
            install(directory, mysql, root)
            exercise(directory, sock, root)
    print('PASS process lifecycle, HTTP authorization, temporal attribution and quarterly publication')
