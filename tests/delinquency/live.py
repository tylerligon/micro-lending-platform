"""Verify the lending gates and delinquency routes on a private MySQL server."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ('app', 'tests/lending', 'tests/reporting')]
from delinquency import dispatch, EXCEPTIONS, WORKLIST
from fixtures import seed_pending, seed_users
from lending import Lending, LendingError, FrozenMoney, _call, dispatch_lending
from live_quarterly import rows, server
from admin_console import make_server
from security import hash_password
from telemetry import Telemetry

DB = 'micro_lending_dev'
FRAGMENT = 'database/02_programmability/037_delinquency.sql'
ADMIN = (5, 'Administrator')
AUDITOR = (6, 'Auditor')
LENDER = (3, 'Lender')
OWNER = (8, 'Borrower')


def scalar(conn, query, *args):
    return rows(conn, query, args)[0][0]


def install(script):
    paths = [line for line in (ROOT / 'database/manifest.txt').read_text().splitlines()
             if line.startswith('database/') and '/05_validation/' not in line]
    for name in paths:
        script(ROOT / name, None if name.endswith('/00_create_database.sql') else DB)
    if FRAGMENT not in paths:
        script(ROOT / FRAGMENT, DB)


def set_clock(root, utc):
    epoch = int(datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).timestamp())
    # Only the private server starts with --sysdate-is-now. This also freezes the
    # real repayment routine and fresh runtime connections, without a test hook.
    rows(root, 'SET SESSION timestamp=%s', (epoch,))
    rows(root, 'SET GLOBAL init_connect=%s', (f'SET SESSION timestamp={epoch}',))


def snapshot(root, loan):
    return rows(root, 'SELECT * FROM Loan WHERE LoanID=%s', (loan,))[0]


def changes(root, loan):
    return rows(root, """SELECT e.OccurredAt,e.InitiatingUserID,e.OperationID,e.ContextID,e.TechnicalAccount,
                                a.OldValue,a.NewValue
                         FROM AuditEvent e JOIN AuditChange a USING(AuditEventID)
                         WHERE e.EventType='DelinquencyChanged' AND e.SubjectType='Loan' AND e.SubjectKey=%s
                           AND a.FieldName='ObservedCondition' ORDER BY e.AuditEventID""", (str(loan),))


def expect_error(action, code, status):
    try:
        action()
    except LendingError as exc:
        assert (exc.code, exc.status) == (code, status), exc
    else:
        raise AssertionError(f'Expected {code}')


def expect_sql(action, errno):
    try:
        action()
    except pymysql.MySQLError as exc:
        assert exc.args[0] == errno, exc
    else:
        raise AssertionError(f'Expected MySQL error {errno}')


def check_http(directory, sock, root, loan):
    password = secrets.token_urlsafe(20)
    rows(root, 'UPDATE `User` SET PasswordHash=%s WHERE UserID IN (3,5)', (hash_password(password),))
    mysql = Path(os.environ.get('MYSQL_CLIENT_BIN') or shutil.which('mysql')).resolve()
    env = {'MYSQL_TEST_LOGIN_FILE': str(directory / 'console.mylogin.cnf'),
           'MYSQL_BIN': str(mysql), 'MYSQL_LOGIN_PATH': 'delinquency-test', 'ENTITLEMENTS_DATABASE': DB,
           'LENDING_MYSQL_CNF': str(directory / 'lending.cnf')}
    cnf = Path(env['LENDING_MYSQL_CNF'])
    cnf.touch(mode=0o600)
    cnf.write_text(f'[client]\nuser=lending_gateway\nsocket={sock}\ndatabase={DB}\n')
    with patch.dict(os.environ, env):
        subprocess.run([str(mysql.with_name('mysql_config_editor')), 'set', '--login-path=delinquency-test',
                        '--user=console_operator', f'--socket={sock}'], check=True)
        http = make_server(0, Telemetry(directory / 'http'))
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()

        def request(path, role='Administrator', cookie=None, csrf=None, body=None):
            headers = {'X-Acting-Role': role, 'Content-Type': 'application/json'}
            if cookie is not None:
                headers['Cookie'] = cookie
            if csrf is not None:
                headers['X-CSRF-Token'] = csrf
            target = Request(f'http://127.0.0.1:{http.server_port}' + path,
                             data=None if body is None else json.dumps(body).encode(), headers=headers)
            try:
                result = urlopen(target, timeout=10)
            except HTTPError as exc:
                result = exc
            with result:
                raw = result.read()
                payload = json.loads(raw) if result.headers.get('Content-Type') == 'application/json' else raw
                return result.status, result.headers.get('Set-Cookie', '').partition(';')[0], payload

        try:
            assert request('/loan-delinquency')[0] == 200
            assert request(WORKLIST)[0] == 401
            admin_status, admin_cookie, admin_session = request('/login', body={'login': 'lending5', 'password': password})
            assert admin_status == 200 and admin_cookie
            lender_status, lender_cookie, lender_session = request('/login', body={'login': 'lending3', 'password': password})
            assert lender_status == 200 and lender_cookie
            route = f'/api/v1/admin/loans/{loan}/evaluate'
            assert request(route, cookie=admin_cookie, body={})[0] == 403
            assert request(route, cookie=lender_cookie, csrf=lender_session['csrf'], body={})[0] == 403
            assert request(route, cookie=admin_cookie, csrf=admin_session['csrf'], body={'asOf': '2020-01-01'})[0] == 422
            status, _, payload = request(route, cookie=admin_cookie, csrf=admin_session['csrf'], body={})
            assert status == 200 and payload['overduePrincipal'] == '200.00', payload
            status, _, payload = request(f'{WORKLIST}?loanID={loan}', 'Lender', lender_cookie)
            assert status == 200 and payload['items'][0]['dueStatus'] == 'Overdue'
            status, _, payload = request(f'/api/v1/loans/{loan}', 'Lender', lender_cookie)
            assert status == 200 and len(payload['data']['schedule']) == 3
        finally:
            http.shutdown()
            http.server_close()
            thread.join(timeout=10)
    print('PASS registered console HTTP routes use real sessions, CSRF, verified role and server-controlled time')


def exercise(root, client, script, money, directory, sock):
    loan_service = Lending(lambda: client('lending_gateway'), money)

    def api(path, identity=ADMIN, data=None, method='GET', context=None):
        return dispatch(method, path, *identity, {} if data is None else data,
                        context=context, connect=loan_service.connect)

    def eval_loan(loan, identity=ADMIN, **kwargs):
        return api(f'/api/v1/admin/loans/{loan}/evaluate', identity, method='POST', **kwargs)

    def summary(loan, identity=ADMIN):
        return api(f'/api/v1/loans/{loan}', identity)['data']

    def review(req):
        return dispatch_lending(loan_service, 'POST', f'/requests/{req}/review', *ADMIN,
                                {'expectedVersion': 2, 'decision': 'Approve', 'reason': 'Fixture review'}, {})

    def fund(req, lender, amount, ref):
        status, result = dispatch_lending(loan_service, 'POST', f'/requests/{req}/contributions',
                                          lender, 'Lender', {'amount': amount}, {'Idempotency-Key': ref})
        assert status == 201
        return json.loads(result)

    def pay(loan, borrower, amount, ref):
        with closing(client('repay_gateway')) as runtime:
            response = _call(runtime, 'sp_post_repayment', borrower, 'Borrower', loan, amount, ref)[0][0]
            return response['ReceiptSnapshot']

    def sweep():
        with closing(client('delinquency_worker')) as runtime:
            return _call(runtime, 'sp_evaluate_due_delinquency', None)[0][0]

    def status(new):
        version = scalar(root, 'SELECT RowVersion FROM `User` WHERE UserID=8')
        _call(root, 'sp_set_account_status', 5, 8, version, new, 'Credit restriction fixture')

    set_clock(root, '2024-12-15T13:00:00')
    for req, borrower in ((101, 7), (201, 8), (202, 8)):
        seed_pending(root, money, req, borrower)
        assert review(req)[0] == 200
    loan = int(fund(101, 3, '600.00', 'fixture-101')['loanID'])
    fund(201, 3, '250.00', 'fixture-201-a')
    first = int(fund(201, 3, '350.00', 'fixture-201-b')['loanID'])
    second = int(fund(202, 4, '600.00', 'fixture-202')['loanID'])
    assert [item['dueDate'] for item in summary(loan)['schedule']] == [
        '2025-01-15', '2025-02-15', '2025-03-15']

    set_clock(root, '2025-01-10T12:00:00')
    for req in (203, 204):
        seed_pending(root, money, req, 8)
    assert review(204)[0] == 200
    original_pledge = fund(204, 3, '100.00', 'existing-pledge')
    originals = rows(root, """SELECT * FROM RequestEvaluation WHERE RequestID IN (203,204)
                              AND EvaluationKind='Submission' ORDER BY RequestID""")
    prior_commitments = rows(root, 'SELECT * FROM FundingCommitment WHERE RequestID=204')
    original_terms = rows(root, 'SELECT RequestID,Principal,InstallmentCount,RequestState,RowVersion FROM LoanRequest '
                                'WHERE RequestID IN (203,204) ORDER BY RequestID')

    set_clock(root, '2025-01-15T23:59:59')
    on_due = eval_loan(loan)
    assert on_due['condition'] == 'Current' and on_due['overduePrincipal'] == '0.00' and on_due['daysPastDue'] == 0
    assert not changes(root, loan)
    work = api(WORKLIST, data={'loanID': loan})
    assert [item['dueStatus'] for item in work['items']] == ['DueToday', 'Upcoming', 'Upcoming']
    assert work['asOf'] == '2025-01-15T23:59:59.000000Z'

    set_clock(root, '2025-01-16T00:00:00')
    stale = [snapshot(root, item) for item in (first, second)]
    assert [r[-2] for r in stale] == ['Current', 'Current']
    expect_error(lambda: review(203), 'DELINQUENCY_PRESENT', 409)
    for lender, amount, ref in ((4, '50', 'blocked-first'), (3, '50', 'blocked-add'), (3, '500', 'blocked-final')):
        expect_error(lambda: fund(204, lender, amount, ref), 'REQUEST_NOT_FUNDABLE', 409)
    assert fund(204, 3, '100.00', 'existing-pledge') == original_pledge
    assert all(item['RequestID'] != 204 for item in loan_service.list_fundable(3, 'Lender', {})['items'])
    assert [snapshot(root, item) for item in (first, second)] == stale
    assert rows(root, 'SELECT * FROM FundingCommitment WHERE RequestID=204') == prior_commitments
    assert rows(root, 'SELECT RequestID,Principal,InstallmentCount,RequestState,RowVersion FROM LoanRequest '
                      'WHERE RequestID IN (203,204) ORDER BY RequestID') == original_terms
    assert rows(root, """SELECT EvaluationKind,COUNT(*),SUM(Result='Fail' AND AffordabilityPass=1
                                AND NoDelinquencyPass=0 AND Decision IS NULL)
                         FROM RequestEvaluation WHERE RequestID IN (203,204) AND NoDelinquencyPass=0
                         GROUP BY EvaluationKind ORDER BY EvaluationKind""") == (('Funding', 3, 3), ('Review', 1, 1))
    print('PASS approval, fundable listing, first, additional and final funding use live due dates with stale Current observations')

    # Each lender sees one AC-30 loan even though they share a borrower. The
    # two Applied commitments on the first loan cannot multiply report amounts.
    filtered = {'borrowerID': 8}
    visible = api(EXCEPTIONS, LENDER, filtered)
    assert visible['totals'] == {'loanCount': 1, 'totalOverdue': '200.00'}
    assert [row['loanID'] for row in visible['items']] == [str(first)]
    visible_all = api(EXCEPTIONS, AUDITOR, {**filtered, 'limit': 1})
    assert visible_all['totals'] == {'loanCount': 2, 'totalOverdue': '400.00'}
    assert visible_all['items'][0]['loanID'] == str(first)
    page2 = api(EXCEPTIONS, AUDITOR, {**filtered, 'limit': 1, 'cursor': visible_all['nextCursor']})
    assert page2['items'][0]['loanID'] == str(second) and page2['totals'] == visible_all['totals']
    expect_error(lambda: api(EXCEPTIONS, LENDER, {**filtered, 'cursor': visible_all['nextCursor']}),
                 'INVALID_INPUT', 422)
    assert api(EXCEPTIONS, ADMIN, {**filtered, 'minDaysPastDue': 2})['items'] == []
    assert api(WORKLIST, LENDER, {**filtered, 'dueFrom': '2025-01-01', 'dueTo': '2025-01-31'})['totals'] == {
        'installmentCount': 1, 'totalRemaining': '200.00'}
    assert api(WORKLIST, OWNER, filtered)['totals'] == {'installmentCount': 6, 'totalRemaining': '1200.00'}
    assert api(WORKLIST, (7, 'Borrower'), filtered)['items'] == []
    expect_error(lambda: api(EXCEPTIONS, OWNER, filtered), 'ROLE_REQUIRED', 403)
    expect_error(lambda: summary(second, LENDER), 'UNKNOWN_TARGET', 404)
    expect_error(lambda: summary(second, (7, 'Borrower')), 'UNKNOWN_TARGET', 404)
    for identity in (LENDER, AUDITOR, OWNER, (3, 'Administrator')):
        expect_error(lambda: eval_loan(second, identity), 'ROLE_REQUIRED', 403)
    assert set(summary(first, LENDER)) == {'loan', 'schedule', 'repayments', 'allocations'}
    assert set(summary(first, LENDER)['loan']) == {
        'borrowerID', 'loanID', 'loanState', 'activatedAt', 'completedAt', 'lastEvaluatedAt', 'principal',
        'totalRepaid', 'outstandingPrincipal', 'nextUnpaidDueDate', 'overduePrincipal', 'oldestOverdueDueDate',
        'daysPastDue'}
    print('PASS scoped worklist, exception totals, signed page cursors, exact loan scope and safe detail projection')

    detection_context = '01' * 16
    past_due = eval_loan(loan, context=detection_context)
    assert past_due == {'loanID': str(loan), 'asOf': '2025-01-16T00:00:00.000000Z', 'condition': 'Delinquent',
                        'overduePrincipal': '200.00', 'oldestOverdueDueDate': '2025-01-15', 'daysPastDue': 1}
    assert changes(root, loan)[0][1:4] == (5, None, bytes.fromhex(detection_context))
    set_clock(root, '2025-01-16T00:00:01')
    again = eval_loan(loan)
    assert len(changes(root, loan)) == 1 and again['asOf'].endswith('00:00:01.000000Z')
    assert snapshot(root, loan)[-1].isoformat() == '2025-01-16T00:00:01'
    check_http(directory, sock, root, loan)

    rows(root, f"""CREATE TRIGGER test_delinquency_failure BEFORE INSERT ON AuditEvent FOR EACH ROW
                  BEGIN IF NEW.EventType='DelinquencyChanged' AND NEW.SubjectKey='{first}' THEN
                    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INTEGRITY_FAILURE';
                  END IF; END""")
    expect_error(lambda: eval_loan(first), 'INTEGRITY_FAILURE', 503)
    assert snapshot(root, first) == stale[0] and changes(root, first) == ()
    assert sweep() == {'Evaluated': 1, 'Failed': 1}
    assert snapshot(root, first) == stale[0] and changes(root, first) == ()
    assert changes(root, second)[0][1:3] == (None, None)
    assert scalar(root, "SELECT COUNT(*) FROM AuditEvent WHERE EventType='TransactionFailed' "
                        "AND SubjectKey=%s", f'EvaluateDelinquency/{first}') == 1
    rows(root, 'DROP TRIGGER test_delinquency_failure')
    assert sweep() == {'Evaluated': 1, 'Failed': 0}
    assert sweep() == {'Evaluated': 0, 'Failed': 0}
    assert len(changes(root, first)) == len(changes(root, second)) == 1
    print('PASS manual attribution, unchanged refresh, manual rollback, per-loan daily rollback and same-day retry')

    receipt = pay(loan, 7, '250.00', 'jan-payment')
    assert pay(loan, 7, '250', 'jan-payment') == receipt
    loan_summary = summary(loan)
    assert loan_summary['loan']['outstandingPrincipal'] == '350.00' and loan_summary['loan']['overduePrincipal'] == '0.00'
    assert loan_summary['loan']['loanState'] == 'Active'
    assert [item['remainingPrincipal'] for item in loan_summary['schedule']] == ['0.00', '150.00', '200.00']
    assert len(api(WORKLIST, data={'loanID': loan})['items']) == 2
    repayment_event = changes(root, loan)[1]
    assert (repayment_event[1], repayment_event[-2:]) == (7, ('Delinquent', 'Current'))
    assert len(changes(root, loan)) == 2
    assert scalar(root, "SELECT ContextID FROM AuditEvent WHERE OperationID=%s AND EventType='RepaymentPosted'",
                  repayment_event[2]) == repayment_event[3]

    pay(first, 8, '200.00', 'one-loan-clear')
    assert summary(first)['loan']['overduePrincipal'] == '0.00'
    assert api(EXCEPTIONS, LENDER, filtered)['items'] == []
    assert [item['loanID'] for item in api(EXCEPTIONS, (4, 'Lender'), filtered)['items']] == [str(second)]
    expect_error(lambda: review(203), 'DELINQUENCY_PRESENT', 409)
    expect_error(lambda: fund(204, 3, '500', 'blocked-after-one'), 'REQUEST_NOT_FUNDABLE', 409)
    status('Restricted')
    pay(second, 8, '200.00', 'other-loan-clear')
    assert not api(EXCEPTIONS, ADMIN, filtered)['items']
    assert scalar(root, 'SELECT AccountStatus FROM `User` WHERE UserID=8') == 'Restricted'
    expect_error(lambda: review(203), 'ACCOUNT_RESTRICTED', 403)
    expect_error(lambda: fund(204, 3, '500', 'blocked-while-restricted'), 'REQUEST_NOT_FUNDABLE', 409)
    status('Active')
    assert review(203)[0] == 200
    assert fund(204, 3, '500', 'blocked-final')['loanID'] is not None
    assert rows(root, """SELECT * FROM RequestEvaluation WHERE RequestID IN (203,204)
                         AND EvaluationKind='Submission' ORDER BY RequestID""") == originals
    assert rows(root, """SELECT OldValue,NewValue FROM AuditEvent JOIN AuditChange USING(AuditEventID)
                          WHERE EventType='AccountStatusChanged' AND SubjectKey='8' AND FieldName='AccountStatus'
                          ORDER BY AuditEventID""") == (('Active', 'Restricted'), ('Restricted', 'Active'))
    print('PASS only that loan clears on repayment, two-loan credit block, Restricted repayment and explicit reactivation')

    set_clock(root, '2025-02-16T00:00:00')
    assert snapshot(root, loan)[-2] == 'Current'
    feb = api(EXCEPTIONS, ADMIN, {'loanID': loan})['items'][0]
    assert feb['overduePrincipal'] == '150.00' and feb['daysPastDue'] == 1
    assert feb['oldestOverdueDueDate'] == '2025-02-15' and feb['lastEvaluatedAt'].startswith('2025-01-16')
    assert eval_loan(loan)['condition'] == 'Delinquent'
    assert len(changes(root, loan)) == 3
    print('PASS Jan 15 $0, Jan 16 $200/day 1, $250 repayment leaves Active/$350, Feb 16 $150/day 1')

    # Execute the shipped schedule itself on the same private server. Restore
    # the live server time for this phase so the event uses its own UTC clock.
    rows(root, "SET GLOBAL init_connect=''")
    rows(root, 'SET SESSION timestamp=DEFAULT')
    rows(root, 'SET GLOBAL event_scheduler=ON')
    script(ROOT / 'database/delinquency_schedule.sql', DB)
    for _ in range(100):
        if scalar(root, """SELECT LAST_EXECUTED FROM information_schema.EVENTS
                           WHERE EVENT_SCHEMA=DATABASE() AND EVENT_NAME='ev_daily_delinquency'"""):
            if rows(root, """SELECT 1 FROM AuditEvent WHERE EventType='DelinquencyChanged'
                             AND TechnicalAccount LIKE 'delinquency_worker@%' AND OccurredAt>=UTC_DATE()"""):
                break
        time.sleep(.1)
    else:
        raise AssertionError('Scheduled event did not commit a transition')
    assert rows(root, """SELECT DEFINER,TIME_ZONE,INTERVAL_VALUE,INTERVAL_FIELD FROM information_schema.EVENTS
                          WHERE EVENT_SCHEMA=DATABASE() AND EVENT_NAME='ev_daily_delinquency'""") == (
                              ('delinquency_worker@localhost', '+00:00', '15', 'MINUTE'),)
    assert scalar(root, "SELECT COUNT(*) FROM Loan WHERE LoanState='Active' AND LastEvaluatedAt<UTC_DATE()") == 0
    print('PASS the installed UTC event ran as its dedicated worker and refreshed all outstanding loans')


def main():
    mysqld = os.environ.get('MYSQLD_BIN') or shutil.which('mysqld')
    if not mysqld:
        raise SystemExit('Set MYSQLD_BIN to MySQL 8 mysqld')
    with tempfile.TemporaryDirectory(prefix='delinq-', dir='/tmp') as tmp:
        directory = Path(tmp)
        binary = Path(mysqld).resolve()
        wrapper = directory / 'mysqld-clock'
        wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(str(binary))} "$@" '
                           f'--basedir={shlex.quote(str(binary.parents[1]))} --sysdate-is-now\n')
        wrapper.chmod(0o700)
        key = secrets.token_bytes(32)
        with patch.dict(os.environ, {'MYSQLD_BIN': str(wrapper), 'LENDING_KEY_HEX': key.hex()}), \
                server(directory) as (sock, script), closing(pymysql.connect(unix_socket=str(sock), user='root',
                                                                            autocommit=True, binary_prefix=True)) as root:
            install(script)
            root.select_db(DB)
            rows(root, "SET SESSION time_zone='+00:00'")
            for user in ('lending_gateway', 'lending_expirer', 'delinquency_worker', 'repay_gateway', 'console_operator'):
                rows(root, f"CREATE USER '{user}'@'localhost'")
            for grants in ('lending_grants.sql', 'repayment_grants.sql', 'delinquency_grants.sql'):
                script(ROOT / 'database' / grants, DB)
            console_grants = directory / 'console-grants.sql'
            console_grants.write_text((ROOT / 'database/entitlements_console_grants.sql')
                                      .read_text().replace('micro_lending_midterm_demo', DB))
            script(console_grants, DB)
            seed_users(root)

            def client(user):
                return pymysql.connect(unix_socket=str(sock), user=user, database=DB, autocommit=True,
                                       binary_prefix=True, read_timeout=20)

            with closing(client('lending_gateway')) as gateway, closing(client('delinquency_worker')) as worker:
                expect_sql(lambda: rows(gateway, 'SELECT * FROM Loan'), 1142)
                expect_sql(lambda: _call(gateway, 'sp_evaluate_due_delinquency', None), 1370)
                expect_sql(lambda: _call(worker, 'sp_evaluate_delinquency', 5, 'Administrator', 1), 1370)
                expect_sql(lambda: rows(worker, 'UPDATE Loan SET LastEvaluatedAt=CURRENT_TIMESTAMP'), 1142)
            print(f'MySQL {scalar(root, "SELECT VERSION()")} on a disposable socket-only server')
            try:
                exercise(root, client, script, FrozenMoney('delinquency-test', key), directory, sock)
            except AssertionError as exc:
                if str(exc) == 'Scheduled event did not commit a transition':
                    print(rows(root, 'SELECT STATUS,STARTS,LAST_EXECUTED FROM information_schema.EVENTS'))
                    print(rows(root, "SELECT SubjectKey,TechnicalAccount,OccurredAt FROM AuditEvent "
                                     "WHERE EventType='DelinquencyChanged' AND OccurredAt>=UTC_DATE()"))
                    print('\n'.join((directory / 'server.log').read_text().splitlines()[-14:]))
                raise


if __name__ == '__main__':
    main()
