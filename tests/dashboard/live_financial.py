"""Exercise financial pages using a private MySQL server and real Chromium."""
from decimal import Decimal
import getpass
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'app'), str(ROOT / 'tests/entitlements')]
from dashboard_checks import Client, DashboardChecks, mysql_wrapper
from admin_console import literal
from security import hash_password

DB = 'micro_lending_dev'
DAY = '2026-09-12'
MANY = '2026-09-09'
MOVE_DAY = '2026-09-08'
EMPTY = '2026-09-10'
CUTOFF = f'{DAY} 12:00:00.000000'
LOANS = list(range(701, 726))
PAYMENTS = [(loan, num) for loan, count in [(721, 7), (722, 7), (723, 7), (724, 4)]
            for num in range(1, count + 1)]
METRICS = {
    'loans': (('LoanID', 'ActivatedAt'), 'LoansActivated', 'ActivationRevision'),
    'funded-principal': (('LoanID', 'ActivatedAt', 'Principal'), 'FundedPrincipal', 'ActivationRevision'),
    'repayments': (('LoanID', 'RepaymentNumber', 'PostedAt', 'Amount'), 'RepaymentsPosted', 'RepaymentRevision'),
}
LATE_LOAN = ("INSERT INTO Loan (LoanID, RequestID, ActivatedAt, LastEvaluatedAt) "
             "VALUES (700, 890, '2026-09-09 08:00:00', '2026-09-09 08:00:00')")
LATE_PAYMENT = (
    "INSERT INTO OperationReceipt (OperationID,CallerUserID,OperationReference,ActionCode) "
    "VALUES (1100,1,'late-payment','PostRepayment'); "
    "INSERT INTO Repayment (LoanID,RepaymentNumber,OperationID,Amount,PostedAt) "
    "VALUES (723,8,1100,10.01,'2026-09-09 10:00:00')"
)


def execute(command, sql, error=None):
    result = subprocess.run(command, input=sql, text=True, capture_output=True, timeout=15)
    if error:
        assert result.returncode and not result.stdout and error in result.stderr, result.stderr
        return []
    assert result.returncode == 0, result.stderr
    return [line.split('\t') for line in result.stdout.splitlines()]


def fixture(sql):
    sql((ROOT / 'tests/sql/daily_ods_metrics.sql').read_text())
    requests = [(loan + 100, f'{MANY} 08:00:00') for loan in reversed(LOANS)]
    requests += [(890, f'{MOVE_DAY} 08:00:00'), (105, f'{DAY} 12:00:00.000001')]
    request_values = ','.join(
        f"({req},1,'Financial page fixture',600.01,3,'D1','Funded','2026-09-07','{at}')"
        for req, at in requests
    )
    loan_values = ','.join(f"({loan},{loan + 100},'{MANY} 08:00:00','{MANY} 08:00:00')"
                           for loan in reversed(LOANS))
    receipts = ','.join(f"({1000 + i},1,'page-payment-{i}','PostRepayment')" for i in range(len(PAYMENTS)))
    payments = ','.join(f"({loan},{num},{1000 + i},9.13,'{MANY} 10:00:00')"
                        for i, (loan, num) in reversed(list(enumerate(PAYMENTS))))
    sql(f"""
        START TRANSACTION;
        UPDATE LoanRequest SET RequestState='Rejected', TerminalReason='Fictional review' WHERE RequestID=103;
        INSERT INTO LoanRequest (RequestID,BorrowerID,Purpose,Principal,InstallmentCount,
                                 PolicyCode,RequestState,CreatedAt,SubmittedAt) VALUES {request_values};
        INSERT INTO Loan (LoanID,RequestID,ActivatedAt,LastEvaluatedAt) VALUES {loan_values},
            (505,105,'{DAY} 12:00:00.000001','{DAY} 12:00:00.000001');
        INSERT INTO OperationReceipt (OperationID,CallerUserID,OperationReference,ActionCode)
            VALUES {receipts}, (606,1,'payment-after-cutoff','PostRepayment');
        INSERT INTO Repayment (LoanID,RepaymentNumber,OperationID,Amount,PostedAt) VALUES {payments},
            (501,3,606,2.22,'{DAY} 12:00:00.000001');
        COMMIT;
    """)


def page(client, metric, summary, offset=0, size=20, *, status=200, code=None, **overrides):
    body = dict(context=summary['context'], day=summary['metrics']['DayUTC'], offset=offset, size=size)
    return client.post('/dashboard/' + metric, body | overrides, status, code)


def oracle(sql, metric, day, cutoff):
    fields, _, _ = METRICS[metric]
    table = 'Repayment' if metric == 'repayments' else 'Loan'
    if metric == 'funded-principal':
        table += ' JOIN LoanRequest USING (RequestID)'
    event = 'PostedAt' if metric == 'repayments' else 'ActivatedAt'
    tie = ', RepaymentNumber' if metric == 'repayments' else ''
    result = sql(f"SELECT {', '.join(fields)} FROM {table} "
                 f"WHERE DATE({event})='{day}' AND {event}<='{cutoff}' ORDER BY {event}, LoanID{tie}")
    return [dict(zip(fields, row)) for row in result]


def reconcile(sql, client, metric, summary):
    totals = summary['metrics']
    fields, total_name, _ = METRICS[metric]
    expected = oracle(sql, metric, totals['DayUTC'], totals['CutoffUTC'])
    result = []
    for offset in range(0, max(1, len(expected)), 20):
        value = page(client, metric, summary, offset)
        assert set(value) == {'rows', 'offset', 'next_offset', 'total_rows'}
        assert value['total_rows'] == str(len(expected)) and value['offset'] == offset, value
        assert value['next_offset'] == (offset + 20 if offset + 20 < len(expected) else None), value
        assert len(value['rows']) <= 20 and all(set(row) == set(fields) for row in value['rows']), value
        result.extend(value['rows'])
    assert result == expected, (metric, result, expected)
    total = len(result) if metric == 'loans' else sum((Decimal(row[fields[-1]]) for row in result), Decimal('0.00'))
    assert str(total) == totals[total_name], (metric, total, totals)
    return result


def login(url, user, password):
    client = Client(url)
    client.csrf = client.post('/login', {'login': user, 'password': password})['csrf']
    return client


def sql_checks(sql, runtime):
    for query, error in [
        ('SELECT * FROM Loan', 'ERROR 1142'),
        ('SELECT * FROM Repayment', 'ERROR 1142'),
        ('SELECT * FROM DashboardFinancialDay', 'ERROR 1142'),
        ('CALL sp_dashboard_touch_financial_days(TRUE, NULL, UTC_TIMESTAMP(6))', 'ERROR 1370'),
        (f"CALL sp_dashboard_financial_page(5,'{DAY}','{CUTOFF}',0,0,21,'loans')", 'Invalid dashboard page'),
        (f"CALL sp_dashboard_financial_page(5,'{DAY}','{CUTOFF}',0,0,20,'LOANS')", 'Invalid dashboard page'),
        (f"CALL sp_dashboard_financial_page(1,'{DAY}','{CUTOFF}',0,0,20,'loans')", 'Permission denied'),
        (f"CALL sp_dashboard_financial_page(5,'{DAY}','{CUTOFF}',0,0,20,'loans')", 'Dashboard refresh required'),
    ]:
        execute(runtime + [DB], query, error)
    for day, cutoff, loan_ids, payment_keys in (
        ('2026-09-11', CUTOFF, [501], [(501, 1)]),
        (DAY, f'{DAY} 11:59:59.999999', [502], [(502, 1), (502, 2)]),
        (DAY, CUTOFF, [502, 504], [(502, 1), (502, 2), (501, 2), (504, 1)]),
        (DAY, '2026-09-13 00:00:00.000001', [502, 504, 505],
         [(502, 1), (502, 2), (501, 2), (504, 1), (501, 3), (501, 4)]),
        ('2026-09-13', '2026-09-13 00:00:00.000001', [506, 507], [(501, 5), (501, 6)]),
    ):
        for metric, (fields, _, revision) in METRICS.items():
            current = sql(f"SELECT {revision} FROM DashboardFinancialDay WHERE DayUTC='{day}'")[0][0]
            rows = sql("SET SESSION time_zone='-07:00'; "
                       f"CALL sp_dashboard_financial_page(6,'{day}','{cutoff}',{current},0,20,'{metric}');")
            expected = oracle(sql, metric, day, cutoff)
            assert rows == [[row[field] for field in fields] for row in expected]
            keys = [(int(r[0]), int(r[1])) for r in rows] if metric == 'repayments' else [int(r[0]) for r in rows]
            assert keys == (payment_keys if metric == 'repayments' else loan_ids), (metric, keys)
    print('PASS SQL projections and grains, midnight and inclusive microsecond cutoff, cap, scope and private grants',
          flush=True)


def barrier(process, marker):
    assert select.select([process.stdout], [], [], 25)[0], 'Timed out waiting for ' + marker
    actual = process.stdout.readline().strip()
    assert actual == marker, (marker, actual, process.poll())


def send(process, text):
    process.stdin.write(text + '\n')
    process.stdin.flush()


def stop(process):
    if process.poll() is None:
        process.kill()
        process.communicate()


def stale(client, metric, summary, offset=0):
    page(client, metric, summary, offset, status=409, code='REFRESH_REQUIRED')


def check_corrections(sql, admin, auditor):
    sql(LATE_LOAN)
    old = admin.summary(MANY)
    sql('UPDATE Repayment SET Amount=10.01 WHERE LoanID=723 AND RepaymentNumber=7')
    stale(admin, 'repayments', old, 20)
    assert len(reconcile(sql, admin, 'loans', old)) == 26
    assert admin.summary(MANY)['metrics']['RepaymentsPosted'] == '229.13'

    old = admin.summary(MANY)
    destination = auditor.summary(MOVE_DAY)
    sql("""
        START TRANSACTION;
        UPDATE Loan SET ActivatedAt='2026-09-08 23:59:59.999999' WHERE LoanID=700;
        UPDATE Repayment SET PostedAt='2026-09-08 23:59:59.999999', RepaymentNumber=8
        WHERE LoanID=723 AND RepaymentNumber=7;
        COMMIT;
    """)
    for metric in METRICS:
        stale(admin, metric, old)
        stale(auditor, metric, destination)
    destination = auditor.summary(MOVE_DAY)
    assert reconcile(sql, auditor, 'loans', destination)[0]['LoanID'] == '700'
    assert [r['RepaymentNumber'] for r in reconcile(sql, auditor, 'repayments', destination)] == ['8']
    fresh = admin.summary(MANY)
    assert len(reconcile(sql, admin, 'funded-principal', fresh)) == 25
    assert len(reconcile(sql, admin, 'repayments', fresh)) == 24

    sql("""
        START TRANSACTION;
        DELETE FROM Repayment WHERE LoanID=723 AND RepaymentNumber=8;
        DELETE FROM Loan WHERE LoanID=700;
        COMMIT;
    """)
    for metric in METRICS:
        stale(auditor, metric, destination)
    for metric in METRICS:
        assert reconcile(sql, admin, metric, fresh)

    # Only the fixture can associate a loan with a Draft. This isolates the
    # defensive joined-principal capture without weakening immutability.
    sql("""
        INSERT INTO LoanRequest (RequestID,BorrowerID,Purpose,Principal,InstallmentCount,CreatedAt)
            VALUES (891,1,'Draft for principal capture test',120.01,3,'2026-09-06');
        INSERT INTO Loan (LoanID,RequestID,ActivatedAt,LastEvaluatedAt)
            VALUES (799,891,'2026-09-07 08:00:00','2026-09-07 08:00:00');
        INSERT INTO LoanRequest (RequestID,BorrowerID,Purpose,Principal,InstallmentCount,CreatedAt)
            VALUES (892,1,'Draft without an activation',120.01,3,'2026-09-06');
    """)
    old = admin.summary('2026-09-07')
    sql("UPDATE LoanRequest SET Principal=130.01 WHERE RequestID=892;")
    assert reconcile(sql, admin, 'funded-principal', old)[0]['Principal'] == '120.01'
    sql("UPDATE LoanRequest SET Principal=130.01 WHERE RequestID=891;")
    stale(admin, 'funded-principal', old)
    assert reconcile(sql, admin, 'funded-principal', admin.summary('2026-09-07'))[0]['Principal'] == '130.01'
    print('PASS separate correction fixture: amount-only and key corrections, moves, deletes and joined principal changes',
          flush=True)


def exercise(sql, root, screen):
    for user_id in (1, 5, 6):
        sql(f'UPDATE `User` SET PasswordHash={literal(hash_password(screen.password))} WHERE UserID={user_id}')
    admin, auditor, borrower = [login(screen.url, user, screen.password) for user in ('admin', 'auditor', 'borrower1')]
    anon = Client(screen.url)
    anon.post('/dashboard/summary', {'day': DAY}, 401, 'NOT_AUTHENTICATED')
    borrower.post('/dashboard/summary', {'day': DAY}, 403, 'ROLE_REQUIRED')
    for client in (admin, auditor):
        day = client.summary(DAY)
        assert day['metrics'] == {'DayUTC': DAY, 'CutoffUTC': CUTOFF, 'RequestsSubmitted': '3',
                                  'LoansActivated': '2', 'FundedPrincipal': '1200.02', 'RepaymentsPosted': '420.03'}
        assert [r['RequestID'] for r in client.page(day)['rows']] == ['103', '104', '109']
        for metric in METRICS:
            reconcile(sql, client, metric, day)
        empty = client.summary(EMPTY)
        for metric in METRICS:
            assert reconcile(sql, client, metric, empty) == []

    bulk = auditor.summary(MANY)
    assert [int(row['LoanID']) for row in reconcile(sql, auditor, 'loans', bulk)] == LOANS
    funded = reconcile(sql, auditor, 'funded-principal', bulk)
    assert [int(row['LoanID']) for row in funded] == LOANS and bulk['metrics']['FundedPrincipal'] == '15000.25'
    repaid = reconcile(sql, auditor, 'repayments', bulk)
    assert [(int(r['LoanID']), int(r['RepaymentNumber'])) for r in repaid] == PAYMENTS
    assert bulk['metrics']['RepaymentsPosted'] == '228.25'
    for metric in METRICS:
        for invalid in [{'size': 21}, {'offset': -1}, {'filter': 'LoanID'}, {'operator': 'lt'},
                        {'sort': 'Amount'}, {'actor': 5}, {'cutoff': CUTOFF}]:
            page(auditor, metric, bulk, status=400, code='INVALID_INPUT', **invalid)
        page(auditor, metric + '?sort=Amount', bulk, status=400, code='INVALID_INPUT')
        page(auditor, metric, bulk, status=409, code='REFRESH_REQUIRED', day=DAY)
        page(auditor, metric, bulk, status=409, code='REFRESH_REQUIRED', context='unknown')
        stale(admin, metric, bulk)
    print('PASS HTTP Administrator and Auditor boundary/empty days and 20/5 pages for all three metrics; '
          '25 loans, $15000.25 funded, $228.25 repaid; invalid bounds, filters, sorts and contexts denied', flush=True)

    sql(f'START TRANSACTION; {LATE_LOAN}; {LATE_PAYMENT}; ROLLBACK;')
    for metric in METRICS:
        assert len(reconcile(sql, auditor, metric, bulk)) == 25
    sql("UPDATE Loan SET LastEvaluatedAt='2026-09-09 11:00:00' WHERE LoanID=701")
    assert len(reconcile(sql, auditor, 'loans', bulk)) == 25

    writer = subprocess.Popen(root + ['--unbuffered', DB], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True)
    browser = subprocess.Popen(['node', str(Path(__file__).with_name('financial_browser.cjs')), screen.url],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        send(writer, f"START TRANSACTION; {LATE_LOAN}; {LATE_PAYMENT}; SELECT 'pending';")
        barrier(writer, 'pending')
        for metric in METRICS:
            assert len(reconcile(sql, auditor, metric, bulk)) == 25
        send(browser, screen.password)
        barrier(browser, 'ready')
        _, errors = writer.communicate('COMMIT;\n', timeout=10)
        assert not writer.returncode, errors
        for metric in METRICS:
            stale(auditor, metric, bulk, 20)
        assert len(auditor.page(bulk)['rows']) == 20  # Unchanged submission grain.
        fresh = auditor.summary(MANY)
        assert len(reconcile(sql, auditor, 'loans', fresh)) == 26
        assert reconcile(sql, auditor, 'funded-principal', fresh)[0]['LoanID'] == '700'
        reconcile(sql, auditor, 'repayments', fresh)
        assert fresh['metrics']['FundedPrincipal'] == '15600.26' and fresh['metrics']['RepaymentsPosted'] == '238.26'
        send(browser, 'committed')
        barrier(browser, 'revocation-ready')
        sql("CALL sp_configure_permission(5,'Auditor','loan.read',NULL,0)")
        for metric in METRICS:
            page(auditor, metric, fresh, 20, status=403, code='ROLE_REQUIRED')
        auditor.post('/dashboard/summary', {'day': MANY}, 403, 'ROLE_REQUIRED')
        send(browser, 'revoked')
        out, _ = browser.communicate(timeout=25)
        assert not browser.returncode, out
        print(out.strip(), flush=True)
        sql("CALL sp_configure_permission(5,'Auditor','loan.read','ALL',1)")
        for metric in METRICS:
            reconcile(sql, auditor, metric, fresh)
    finally:
        stop(writer)
        stop(browser)
    print('PASS HTTP fixed-cutoff rollback, staged and committed late loan and repayment, '
          '409 on all affected pages and 403 after revocation', flush=True)


def correction_fixture(root, runtime, path):
    db = 'dashboard_corrections'
    execute(root, f'CREATE DATABASE {db} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci')

    def sql(statement):
        return execute(root + [db], statement)

    # Exercise the defensive correction trigger paths before the financial
    # immutability extension. This private fixture has no role in the main run.
    for name in (
        'schema.sql',
        '02_programmability/010_views.sql',
        '02_programmability/011_midterm_reports.sql',
        '02_programmability/020_functions.sql',
        '02_programmability/024_entitlement_tables.sql',
        '02_programmability/025_entitlements.sql',
        '02_programmability/026_request_workflow.sql',
        '02_programmability/030_procedures.sql',
        '02_programmability/031_draft_cancellation.sql',
        '02_programmability/040_triggers.sql',
        '02_programmability/041_request_delete_guard.sql',
        '02_programmability/012_dashboard_submission_storage.sql',
        '02_programmability/012_daily_ods_metrics.sql',
        '02_programmability/013_quarterly_source.sql',
        '04_seed/010_reference_data.sql',
        '04_seed/015_permissions.sql',
        '04_seed/016_request_workflow.sql',
    ):
        sql((ROOT / 'database' / name).read_text().replace('micro_lending_midterm_demo', db))
    # This pre-immutability schema exposes just the reads used by this fixture.
    for procedure in ('sp_auth_lookup', 'sp_session_user', 'sp_dashboard_summary',
                      'sp_dashboard_requests', 'sp_dashboard_financial_page'):
        sql(f"GRANT EXECUTE ON PROCEDURE {db}.{procedure} TO 'console_operator'@'localhost'")
    fixture(sql)
    with DashboardChecks(path, lambda statement, db: execute(root + [db], statement), db, runtime) as screen:
        for user_id in (5, 6):
            sql(f'UPDATE `User` SET PasswordHash={literal(hash_password(screen.password))} WHERE UserID={user_id}')
        check_corrections(sql, login(screen.url, 'admin', screen.password), login(screen.url, 'auditor', screen.password))


def main():
    mysqld = os.environ.get('MYSQLD_BIN') or shutil.which('mysqld')
    mysql = os.environ.get('MYSQL_CLIENT_BIN') or shutil.which('mysql')
    if not mysqld or not mysql:
        raise SystemExit('Set MYSQLD_BIN and MYSQL_CLIENT_BIN to MySQL 8 binaries.')
    with tempfile.TemporaryDirectory(prefix='dashboard-financial-', dir='/tmp') as temporary, \
            patch.dict(os.environ, {'MYSQL_TEST_LOGIN_FILE': f'{temporary}/login.cnf'}):
        path = Path(temporary)
        sock = path / 'mysql.sock'
        log = path / 'mysql.log'
        options = [mysqld, '--no-defaults', f'--user={getpass.getuser()}',
                   f'--basedir={Path(mysqld).resolve().parents[1]}', f'--datadir={path / "data"}',
                   f'--log-error={log}', f'--pid-file={path / "mysql.pid"}']
        subprocess.run(options + ['--initialize-insecure'], check=True, timeout=40)
        server = subprocess.Popen(options + ['--skip-networking', '--mysqlx=0', f'--socket={sock}'])
        base = [mysql, '--no-defaults', '--protocol=SOCKET', f'--socket={sock}',
                '--batch', '--skip-column-names']
        root = base + ['--user=root']
        runtime = base + ['--user=console_operator']
        try:
            for _ in range(100):
                probe = subprocess.run(root, input='SELECT 1', text=True, capture_output=True, timeout=5)
                if not probe.returncode:
                    break
                assert server.poll() is None, probe.stderr + log.read_text()
                time.sleep(.1)
            else:
                raise AssertionError(probe.stderr + log.read_text())
            print('MySQL ' + execute(root, 'SELECT VERSION()')[0][0], flush=True)
            wrapper = mysql_wrapper(path / 'setup-mysql', root)
            with patch.dict(os.environ, {'MYSQL_BIN': str(wrapper)}):
                for script in ('setup_local.sh', 'build_database.sh'):
                    result = subprocess.run(['bash', 'build/' + script], cwd=ROOT, capture_output=True, text=True)
                    assert not result.returncode, result.stderr
            print('PASS clean manifest build', flush=True)
            execute(root, "CREATE USER 'console_operator'@'localhost'")
            def sql(statement):
                return execute(root + [DB], statement)
            sql((ROOT / 'database/entitlements_console_grants.sql').read_text().replace('micro_lending_midterm_demo', DB))
            if not sql("SHOW TRIGGERS WHERE `Trigger` = 'trg_repayment_fixed_update'"):
                sql((ROOT / 'database/02_programmability/035_repayments.sql').read_text())
            fixture(sql)
            sql_checks(sql, runtime)
            execute(root + [DB], 'UPDATE Repayment SET Amount=10.01 WHERE LoanID=723 AND RepaymentNumber=7',
                    'Immutable repayment')
            execute(root + [DB], "UPDATE Loan SET ActivatedAt='2026-09-08' WHERE LoanID=701",
                    'Immutable loan terms')
            print('PASS canonical-run fixture enforces immutable repayment and activation time', flush=True)
            with DashboardChecks(path, lambda statement, db: execute(root + [db], statement), DB, runtime) as screen:
                exercise(sql, root, screen)
            correction_fixture(root, runtime, path)
        finally:
            server.terminate()
            server.wait(timeout=30)


if __name__ == '__main__':
    main()
