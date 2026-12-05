"""Verify RQ-06/RQ-07 with the console, an EXECUTE-only gateway, and private MySQL."""

from datetime import date, datetime
import os
from decimal import Decimal
from http.cookiejar import CookieJar
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

import pymysql

from live_quarterly import ODS, ROOT, connect, rows, server

sys.path[:0] = [str(ROOT / name) for name in ('app', 'tests/integration', 'tests/lending')]
from assessment_adjacent import console, grant, install, login_paths
from fixtures import seed_pending, seed_users
from lending import FrozenMoney, Lending, dispatch_lending
from operational_reports import MONTHLY, PAGE, QUEUE
from security import hash_password


class Client:
    def __init__(self, url, user=None, password=None):
        self.url = url
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        if user:
            self.call('/login', payload={'login': f'lending{user}', 'password': password})

    def call(self, path, role=None, *, expected=200, payload=None, **filters):
        headers = {'X-Acting-Role': role} if role else {}
        if payload is not None:
            headers['Content-Type'] = 'application/json'
        query = '?' + urlencode(filters) if filters else ''
        raw = json.dumps(payload).encode() if payload is not None else None
        request = Request(self.url + path + query, headers=headers, data=raw)
        try:
            response = self.opener.open(request, timeout=20)
        except HTTPError as error:
            response = error
        with response:
            text = response.read().decode()
            assert response.status == expected, (path, role, response.status, text)
            return json.loads(text) if response.headers.get_content_type() == 'application/json' else text


def sql_denied(conn, query, code):
    try:
        rows(conn, query)
    except pymysql.MySQLError as error:
        assert error.args[0] == code, error
    else:
        raise AssertionError(f'Unexpected success for {query}')


def prepare_queue(root, service):
    for request in range(611, 617):
        seed_pending(root, service.money, request, 7, income='1234.56', external='12.34',
                     state='Submitted' if request == 616 else 'PendingReview')
    for request in (612, 613, 614, 615):
        dispatch_lending(service, 'POST', f'/requests/{request}/review', 5, 'Administrator',
                         {'expectedVersion': '2', 'decision': 'Reject' if request == 614 else 'Approve',
                          'reason': 'AC-22 decision'}, {})
    dispatch_lending(service, 'POST', '/requests/613/contributions', 3, 'Lender',
                     {'amount': '100.00'}, {'Idempotency-Key': 'queue-pledged'})
    rows(root, "UPDATE LoanRequest SET FundingDeadlineAt=UTC_TIMESTAMP(6)-INTERVAL 1 SECOND WHERE RequestID=615")
    rows(root, """INSERT INTO OversightNote (RequestID,AdministratorID,CreatedAt,NoteText)
                  VALUES (611,5,UTC_TIMESTAMP(6)-INTERVAL 1 MICROSECOND,'Private earlier note'),
                         (611,5,UTC_TIMESTAMP(6),'Private latest note')""")
    assert rows(root, """SELECT RequestID,RequestState,
                         (SELECT COUNT(*) FROM FundingCommitment c WHERE c.RequestID=q.RequestID
                          AND c.CommitmentState='Pending')
                         FROM LoanRequest q WHERE RequestID BETWEEN 611 AND 616 ORDER BY RequestID""") == (
        (611, 'PendingReview', 0), (612, 'OpenFunding', 0), (613, 'OpenFunding', 1),
        (614, 'Rejected', 0), (615, 'OpenFunding', 0), (616, 'Submitted', 0),
    )


def check_monthly(root, admin, auditor):
    filters = {'monthFrom': '2025-01', 'monthTo': '2025-04'}
    expected = [(2, 1, '250.00', '125.00', '250.00'), (1, 1, '150.00', '150.00', '400.00'),
                (1, 1, '200.00', '200.00', '600.00'), (0, 0, '0.00', None, '600.00')]
    for role, client in [('Administrator', admin), ('Auditor', auditor)]:
        page = client.call(MONTHLY, role, **filters, limit=2)
        first = page['items']
        assert page['nextCursor'] and page['asOf'].endswith('Z')
        assert page['totals'] == {'TotalRows': 4, 'TotalRepaymentCount': 4, 'GrandTotalPrincipal': '600.00'}
        tail = client.call(MONTHLY, role, **filters, limit=2, cursor=page['nextCursor'])
        assert tail['nextCursor'] is None and tail['totals'] == page['totals']
        items = first + tail['items']
        assert [r['MonthUTC'] for r in items] == [f'2025-0{i}-01' for i in range(1, 5)]
        keys = ('RepaymentCount', 'DistinctLoans', 'TotalPrincipal', 'AverageRepayment', 'RunningPrincipal')
        assert [tuple(r[key] for key in keys) for r in items] == expected, items
        client.call(MONTHLY, role, monthFrom='2025-02', monthTo='2025-04', cursor=page['nextCursor'], expected=422)
    assert rows(root, """SELECT COUNT(DISTINCT r.OperationID), COUNT(*), SUM(a.AllocatedPrincipal)
                         FROM Repayment r JOIN RepaymentAllocation a USING (LoanID,RepaymentNumber)
                         WHERE r.PostedAt>='2025-01-01' AND r.PostedAt<'2025-05-01'""") == ((4, 8, Decimal('600.00')),)
    assert admin.call(MONTHLY, 'Administrator', monthFrom='2025-06', monthTo='2025-06')['totals']['GrandTotalPrincipal'] == '0.00'
    print('PASS RQ-06 January–April: 4 repayments, 8 allocations, monthly 250/150/200/0, running 250/400/600/600, grand total 600')


def check_queue(root, admin, auditor):
    submission, entered = rows(root, """SELECT SubmittedAt, CompletedAt FROM LoanRequest
                       JOIN RequestEvaluation USING(RequestID) WHERE RequestID=611 AND EvaluationKind='Submission'""")[0]
    approved, = rows(root, "SELECT DecidedAt FROM RequestEvaluation WHERE RequestID=612 AND Decision='Approve'")[0]
    latest, = rows(root, "SELECT CreatedAt FROM OversightNote WHERE RequestID=611 AND NoteText='Private latest note'")[0]
    for role, client in [('Administrator', admin), ('Auditor', auditor)]:
        result = client.call(QUEUE, role, limit=1)
        (pending,) = result['items']
        assert result['totals'] == {'TotalRows': 2} and result['nextCursor'] is not None
        last = client.call(QUEUE, role, limit=1, cursor=result['nextCursor'])
        (opened,) = last['items']
        assert last['nextCursor'] is None and last['totals'] == result['totals']
        assert [pending['RequestID'], opened['RequestID']] == ['611', '612'], (pending, opened)
        assert set(pending) == {'RequestID', 'BorrowerID', 'Category', 'Principal', 'SubmittedAt', 'ApprovedAt',
                                'FundingDeadlineAt', 'AssessmentOutcome', 'StateEnteredAt', 'ElapsedSeconds', 'LatestNoteAt'}
        assert (pending['BorrowerID'], pending['Category'], pending['Principal'], pending['AssessmentOutcome']) == (
            '7', 'PendingReview', '600.00', 'Pass')
        assert (pending['ApprovedAt'], pending['FundingDeadlineAt'], pending['LatestNoteAt']) == (
            None, None, latest.isoformat(timespec='microseconds') + 'Z')
        assert datetime.fromisoformat(pending['SubmittedAt']).replace(tzinfo=None) == submission
        assert datetime.fromisoformat(pending['StateEnteredAt']).replace(tzinfo=None) == entered
        assert datetime.fromisoformat(opened['StateEnteredAt']).replace(tzinfo=None) == approved
        assert opened['Category'] == 'OpenFunding' and opened['ApprovedAt'] == opened['StateEnteredAt']
        assert opened['FundingDeadlineAt'] > last['asOf'] and opened['LatestNoteAt'] is None
        assert pending['ElapsedSeconds'] >= 0 and opened['ElapsedSeconds'] >= 0
    day = submission.date().isoformat()
    assert [r['RequestID'] for r in admin.call(
        QUEUE, 'Administrator', category='PendingReview', submittedFrom=day, submittedTo=day)['items']] == ['611']
    assert admin.call(QUEUE, 'Administrator', submittedTo=submission.isoformat() + 'Z')['items'] == []
    assert admin.call(QUEUE, 'Administrator', submittedTo=date(2025, 1, 1).isoformat())['totals'] == {'TotalRows': 0}
    grant_result = admin.call(QUEUE + '/611', 'Administrator')['data']
    assert grant_result['SubmittedIncome'] == '1234.56' and grant_result['SubmittedObligations'] == '12.34'
    assert grant_result['NoDelinquencyPass'] == grant_result['AffordabilityPass'] == 1
    for request in ('613', '614', '615', '616', '9999'):
        admin.call(f'{QUEUE}/{request}', 'Administrator', expected=404)
    print('PASS RQ-07 exact request IDs 611 (PendingReview) and 612 (unpledged OpenFunding), state times, filters, notes and private detail')


def check_denials(root, admin, auditor, borrower, lender, anonymous):
    filters = {'monthFrom': '2025-01', 'monthTo': '2025-04'}
    for path, parameters in ((MONTHLY, filters), (QUEUE, {}), (QUEUE + '/611', {})):
        anonymous.call(path, 'Administrator', expected=401, **parameters)
        lender.call(path, 'Lender', expected=403, **parameters)
        lender.call(path, 'Administrator', expected=403, **parameters)
        borrower.call(path, 'Borrower', expected=403, **parameters)
        admin.call(path, expected=403, **parameters)
    auditor.call(QUEUE + '/611', 'Auditor', expected=403)
    auditor.call(QUEUE + '/611', 'Administrator', expected=403)
    admin.call(QUEUE, 'Administrator', actorID='6', expected=422)
    admin.call(QUEUE + '?category=PendingReview&category=OpenFunding', 'Administrator', expected=422)
    admin.call(MONTHLY, 'Administrator', **filters, asOf='2025-02-01', expected=422)
    version, = rows(root, "SELECT RowVersion FROM `Role` WHERE RoleCode='Auditor'")[0]
    rows(root, "CALL sp_configure_permission(5,'Auditor','reports.review_queue.read',NULL,%s)", (version,))
    auditor.call(QUEUE, 'Auditor', expected=403)
    auditor.call(MONTHLY, 'Auditor', **filters)
    print('PASS report denials: unauthenticated, Borrower, Lender, role impersonation, Auditor drill-down, and live permission removal')


def main():
    with tempfile.TemporaryDirectory(prefix='opsreports-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock, script), connect(sock) as root:
            install(directory, script)
            feature = 'database/02_programmability/037_operational_reports.sql'
            if feature not in (ROOT / 'database/manifest.txt').read_text().splitlines():
                script(ROOT / feature, ODS)
            root.select_db(ODS)
            for account in ('console_operator', 'lending_gateway', 'lending_expirer'):
                rows(root, f"CREATE USER '{account}'@'localhost'")
            grant(directory, script, ODS, 'entitlements_console_grants.sql', 'micro_lending_midterm_demo')
            grant(directory, script, ODS, 'lending_grants.sql')
            grant(directory, script, ODS, 'operational_report_grants.sql')
            seed_users(root)
            password = secrets.token_urlsafe(18)
            rows(root, 'UPDATE `User` SET PasswordHash=%s', (hash_password(password),))
            script(Path(__file__).with_name('operational_seed.sql'), ODS)
            key = secrets.token_bytes(32)
            prepare_queue(root, Lending(lambda: connect(sock, 'lending_gateway', ODS), FrozenMoney('reports', key)))
            config = directory / 'lending.cnf'
            config.write_text(f'[client]\nuser=lending_gateway\nsocket={sock}\ndatabase={ODS}\n')
            config.chmod(0o600)
            env = {**login_paths(directory, sock, {'console': 'console_operator'}),
                   'MYSQL_LOGIN_PATH': 'console', 'ENTITLEMENTS_DATABASE': ODS, 'MYSQL_UNIX_SOCKET': str(sock),
                   'LENDING_MYSQL_CNF': str(config), 'LENDING_KEY_ID': 'reports', 'LENDING_KEY_HEX': key.hex()}
            with console(directory, env) as url:
                anonymous = Client(url)
                assert 'Operational reports' in anonymous.call(PAGE)
                admin, auditor, borrower, lender = (Client(url, user, password) for user in (5, 6, 7, 3))
                check_monthly(root, admin, auditor)
                check_queue(root, admin, auditor)
                if os.environ.get('OPERATIONAL_REPORTS_BROWSER') == '1':
                    subprocess.run([os.environ.get('NODE_BIN', 'node'),
                                    str(Path(__file__).with_name('operational_browser.cjs')), url],
                                   input=json.dumps({'password': password}), text=True, timeout=60, check=True)
                check_denials(root, admin, auditor, borrower, lender, anonymous)
            with connect(sock, 'lending_gateway', ODS) as gateway, connect(sock, 'console_operator', ODS) as console_db:
                rows(gateway, "SET time_zone='+00:00'")
                for name in ('Repayment', 'LoanRequest', 'RequestEvaluation', 'OversightNote', 'v_operational_review_queue'):
                    sql_denied(gateway, 'SELECT * FROM ' + name, 1142)
                sql_denied(gateway, "CALL sp_rq06_monthly(3,'Administrator','2025-01-01','2025-04-01',NULL,5)", 1644)
                sql_denied(gateway, "CALL sp_rq07_review_inputs(6,'Auditor',611)", 1644)
                sql_denied(console_db, "CALL sp_rq06_monthly(5,'Administrator','2025-01-01','2025-04-01',NULL,5)", 1370)
            print('PASS direct SQL grants: gateway cannot read base tables or report view, console cannot execute report routines')


if __name__ == '__main__':
    main()
