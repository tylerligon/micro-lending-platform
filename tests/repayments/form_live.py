"""Exercise the integrated borrower form on a disposable MySQL server."""
from contextlib import closing, ExitStack
from decimal import Decimal
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import secrets
import selectors
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPCookieProcessor, Request

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'app'), str(ROOT / 'tests/entitlements'), str(ROOT / 'tests/reporting')]
from admin_console import make_server
from dashboard_checks import mysql_wrapper
from live_quarterly import connect, rows, server
from security import hash_password
from telemetry import Telemetry

DB = 'micro_lending_dev'
CONSOLE = 'console_operator'
SIGNER = 'borrower_form_delegate'
OPERATOR = 'repayment_form_admin'
LIST = '/api/v1/me/repayment-loans'
FORM = '/api/v1/loans/4101/repayment-form'
POST = '/api/v1/loans/4101/repayments'
FRAGMENT = 'database/02_programmability/036_repayment_form.sql'
DELEGATION = 'database/02_programmability/060_delegated_identity.sql'


class Client:
    def __init__(self, url):
        self.url = url
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        self.csrf = ''

    def request(self, path, status, data=None, *, reference=None, code=None, headers=None):
        request_headers = {'X-CSRF-Token': self.csrf}
        if data is not None:
            request_headers['Content-Type'] = 'application/json'
        if reference is not None:
            request_headers['Idempotency-Key'] = reference
        request_headers.update(headers or {})
        req = Request(self.url + path, None if data is None else json.dumps(data).encode(), request_headers)
        try:
            response = self.opener.open(req, timeout=22)
        except HTTPError as error:
            response = error
        with response:
            raw = response.read()
        assert response.status == status, (path, response.status, raw)
        if code:
            assert json.loads(raw)['error']['code'] == code, raw
        return raw

    def login(self, login, password):
        self.csrf = json.loads(self.request('/login', 200, {'login': login, 'password': password}))['csrf']


def expect_sql_denial(conn, statement, args, number):
    try:
        rows(conn, statement, args)
    except pymysql.MySQLError as exc:
        assert exc.args[0] == number, exc.args
    else:
        raise AssertionError('Expected SQL denial')


def install(root, script, sock, password):
    manifest = [line for line in (ROOT / 'database/manifest.txt').read_text().splitlines()
                if line and not line.startswith('#')]
    for path in manifest:
        if path == 'database/05_validation/010_object_validation.sql':
            continue  # The integration-owned census has its own clean build check.
        script(ROOT / path, None if path == 'database/00_create_database.sql' else DB)
    for path in [FRAGMENT, DELEGATION]:
        if path not in manifest:
            script(ROOT / path, DB)
    root.select_db(DB)
    script(ROOT / 'tests/repayments/seed.sql', DB)
    hashed = hash_password(password)
    rows(root, 'UPDATE `User` SET PasswordHash=%s WHERE UserID IN (71,72)', (hashed,))
    rows(root, 'INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash) '
               "VALUES (73,'formatadmin','Format Administrator','formatadmin',X'03',%s)", (hashed,))
    rows(root, "INSERT INTO UserRole (UserID,RoleCode) VALUES (73,'Administrator')")
    database_password, key = secrets.token_urlsafe(24), secrets.token_bytes(32)
    for user in [CONSOLE, OPERATOR]:
        rows(root, f"CREATE USER '{user}'@'localhost'")
    rows(root, f"CREATE USER '{SIGNER}'@'localhost' IDENTIFIED BY %s", (database_password,))
    rows(root, 'INSERT INTO DelegationSigner (TechnicalAccount,SigningKey) VALUES (%s,%s)',
         (f'{SIGNER}@localhost', key))
    grants = {
        CONSOLE: ['sp_auth_lookup', 'sp_session_user', 'sp_failure_exists', 'sp_record_failure'],
        SIGNER: ['sp_delegation_begin', 'sp_delegation_end', 'sp_delegated_post_repayment'],
    }
    for user, procedures in grants.items():
        for procedure in procedures:
            rows(root, f"GRANT EXECUTE ON PROCEDURE {DB}.{procedure} TO '{user}'@'localhost'")
    script(ROOT / 'database/repayment_form_grants.sql', DB)
    return {
        'MYSQL_UNIX_SOCKET': str(sock), 'ENTITLEMENTS_DATABASE': DB,
        'DELEGATION_DB_USER': SIGNER, 'DELEGATION_DB_PASSWORD': database_password,
        'DELEGATION_KEY_HEX': key.hex(),
    }


def payment_state(root):
    return (
        rows(root, 'SELECT LoanID,LoanState FROM Loan ORDER BY 1'),
        rows(root, 'SELECT LoanID,RepaymentNumber,Amount FROM Repayment ORDER BY 1,2'),
        rows(root, 'SELECT LoanID,RepaymentNumber,InstallmentNumber,AllocatedPrincipal '
                   'FROM RepaymentAllocation ORDER BY 1,2,3'),
        rows(root, 'SELECT OperationID,ReceiptSnapshot FROM OperationReceipt ORDER BY 1'),
        rows(root, "SELECT EventType,OperationID FROM AuditEvent WHERE Outcome='Success' ORDER BY AuditEventID"),
    )


def initial_http(root, url, password):
    guest, owner, other, admin = [Client(url) for _ in range(4)]
    guest.request(LIST, 401, code='NOT_AUTHENTICATED')
    guest.request(POST, 401, {'amount': '1.00'}, reference='guest', code='NOT_AUTHENTICATED')
    owner.login('fiction71', password)
    other.login('fiction72', password)
    admin.login('formatadmin', password)
    before = payment_state(root)
    owner_list = json.loads(owner.request(LIST, 200))
    assert owner_list['accountID'] == '71'
    assert [loan['loanID'] for loan in owner_list['loans']] == ['4101', '4102', '4104']
    assert [loan['loanID'] for loan in json.loads(other.request(LIST, 200))['loans']] == ['4103']
    admin.request(LIST, 403, code='ROLE_REQUIRED')
    other.request(FORM, 403, code='OWNER_REQUIRED')
    other.request(POST, 403, {'amount': '10.00'}, reference='other', code='OWNER_REQUIRED')
    owner.request(POST.replace('4101', '9999'), 403, {'amount': '10.00'}, reference='missing',
                  code='OWNER_REQUIRED')
    owner.request(POST, 400, {'amount': '10.00', 'actor': '72', 'role': 'Administrator'},
                  reference='impersonate', code='INVALID_INPUT')
    owner.request(POST, 403, {'amount': '10.00'}, reference='csrf', code='INVALID_INPUT',
                  headers={'X-CSRF-Token': ''})
    owner.request(POST, 403, {'amount': '10.00'}, reference='origin', code='INVALID_INPUT',
                  headers={'Origin': 'https://invalid.example'})
    owner.request(POST, 400, {'amount': '1.001'}, reference='fraction', code='INVALID_INPUT')
    owner.request(POST, 422, {'amount': '601.00'}, reference='overpayment', code='OVERPAYMENT')
    assert payment_state(root) == before
    form = json.loads(owner.request(FORM, 200))
    assert form['formRevision'] == '1' and form['outstandingPrincipal'] == '600.00'
    partial = owner.request(POST, 201, {'amount': '250', 'formRevision': '1'}, reference='original')
    receipt = json.loads(partial)
    assert receipt['outstandingAfter'] == '350.00' and receipt['loanState'] == 'Active'
    assert receipt['allocations'] == [{'installmentNumber': 1, 'amount': '200.00'},
                                      {'installmentNumber': 2, 'amount': '50.00'}]
    assert ('RepaymentPosted', 71, 'Borrower', f'{SIGNER}@localhost') in rows(
        root, 'SELECT EventType,ActorUserID,ActingRoleCode,TechnicalAccount FROM AuditEvent')
    print('PASS HTTP authentication, owner isolation, CSRF, Origin, exact cents and $250 delegated repayment')
    return owner, partial


def run_browser(root, operator, url, password, owner, partial):
    with subprocess.Popen(['node', str(ROOT / 'tests/repayments/form_browser.cjs'), url, password],
                          text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as browser:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(browser.stdout, selectors.EVENT_READ)
                assert selector.select(timeout=35), 'Chromium did not reach metadata checkpoint'
            assert browser.stdout.readline().strip() == 'READY_FOR_METADATA', browser.stdout.read()
            version_change = 'CALL sp_set_repayment_amount_format(%s,NULL,%s,%s)'
            expect_sql_denial(operator, version_change, (71, 2, 1), 1644)
            rows(operator, version_change, (73, 2, 1))
            expect_sql_denial(operator, version_change, (73, 0, 1), 1644)
            assert rows(root, "SELECT Revision,MinFractionDigits,ConfiguredBy,ActingRoleCode,TechnicalAccount "
                              "FROM LendingFormField WHERE FormCode='PostRepayment' ORDER BY 1") == (
                (1, 0, None, None, 'root@localhost'), (2, 2, 73, 'Administrator', f'{OPERATOR}@localhost'))
            assert rows(root, "SELECT COUNT(DISTINCT ContextID), COUNT(ConfiguredAt) FROM LendingFormField") == ((2, 2),)
            assert json.loads(owner.request(FORM, 200))['formRevision'] == '2'
            before = payment_state(root)
            owner.request(POST, 400, {'amount': '350'}, reference='fresh-bad', code='INVALID_INPUT')
            owner.request(POST, 409, {'amount': '350.00', 'formRevision': '1'}, reference='stale-good',
                          code='STALE_VERSION')
            assert owner.request(POST, 201, {'amount': '250', 'formRevision': '1'},
                                 reference='original') == partial
            owner.request(POST, 409, {'amount': '251', 'formRevision': '1'}, reference='original',
                          code='OPERATION_CONFLICT')
            assert payment_state(root) == before
            print('PASS audited metadata 1→2, current validation, stale rejection and byte-identical old-format replay')
            browser.stdin.write('updated\n')
            browser.stdin.flush()
            output, _ = browser.communicate(timeout=55)
            print(output, end='')
            assert browser.returncode == 0, output
        finally:
            if browser.poll() is None:
                browser.kill()
                browser.wait(timeout=5)


def finish(root, owner, partial):
    assert rows(root, 'SELECT LoanID,RepaymentNumber,Amount FROM Repayment ORDER BY 1,2') == (
        (4101, 1, Decimal('250.00')), (4101, 2, Decimal('350.00')))
    assert rows(root, 'SELECT LoanID,LoanState FROM Loan ORDER BY 1') == (
        (4101, 'Repaid'), (4102, 'Active'), (4103, 'Active'), (4104, 'Active'))
    assert rows(root, "SELECT EventType,COUNT(*) FROM AuditEvent WHERE Outcome='Success' "
                      "AND EventType IN ('RepaymentPosted','LoanCompleted') GROUP BY 1 ORDER BY 1") == (
        ('LoanCompleted', 1), ('RepaymentPosted', 2))
    observed = rows(root, "SELECT ReasonCode,COUNT(*) FROM AuditEvent WHERE Outcome='Denied' "
                          "AND ReasonCode IN ('OWNER_REQUIRED','STALE_VERSION') GROUP BY 1 ORDER BY 1")
    assert observed == (('OWNER_REQUIRED', 3), ('STALE_VERSION', 2)), observed
    assert rows(root, 'SELECT VerifiedUserID,TechnicalAccount FROM RepaymentHistory ORDER BY 1,2') == (
        (71, f'{SIGNER}@localhost'), (71, f'{SIGNER}@localhost'))
    before = payment_state(root)
    assert owner.request(POST, 201, {'amount': '250', 'formRevision': '1'}, reference='original') == partial
    owner.request(POST, 409, {'amount': '1.00'}, reference='new-after-settled', code='INVALID_STATE')
    rows(root, "DELETE FROM RolePermission WHERE RoleCode='Borrower' AND PermissionCode='repayment.post'")
    owner.request(POST, 403, {'amount': '250', 'formRevision': '1'}, reference='original', code='ROLE_REQUIRED')
    assert payment_state(root) == before
    print('PASS terminal replay, revoked posting permission, two financial effects and one completion with verified human audit')


def restricted_owner(root, url, password):
    rows(root, "INSERT INTO RolePermission (RoleCode,PermissionCode,ScopeCode) "
               "VALUES ('Borrower','repayment.post','OWN')")
    rows(root, "UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=72")
    client = Client(url)
    client.login('fiction72', password)
    loans = json.loads(client.request(LIST, 200))['loans']
    assert [loan['loanID'] for loan in loans] == ['4103']
    client.request(POST, 403, {'amount': '1.00'}, reference='restricted-other', code='OWNER_REQUIRED')
    receipt = json.loads(client.request(POST.replace('4101', '4103'), 201,
                                        {'amount': '1.00'}, reference='restricted-owned'))
    assert receipt['amount'] == '1.00' and receipt['outstandingAfter'] == '599.00'
    print('PASS Restricted borrower signed in, saw only owned loans and posted an owned repayment')


def main():
    temp_dir = '/private/tmp' if sys.platform == 'darwin' else None
    with tempfile.TemporaryDirectory(prefix='repay-form-', dir=temp_dir) as temporary:
        path = Path(temporary)
        with server(path) as (sock, sql), closing(connect(sock)) as root, ExitStack() as resources:
            password = secrets.token_urlsafe(24)
            environment = install(root, sql, sock, password)
            console = resources.enter_context(closing(connect(sock, CONSOLE, DB)))
            operator = resources.enter_context(closing(connect(sock, OPERATOR, DB)))
            expect_sql_denial(console, 'SELECT * FROM LendingFormField', (), 1142)
            expect_sql_denial(console, 'CALL sp_set_repayment_amount_format(73,NULL,2,1)', (), 1370)
            expect_sql_denial(console, "CALL sp_post_repayment(71,'Borrower',4101,'1.00','raw-call')", (), 1370)
            expect_sql_denial(operator, 'UPDATE LendingFormField SET MinFractionDigits=2', (), 1142)
            mysql = os.environ['MYSQL_CLIENT_BIN']
            wrapper = mysql_wrapper(path / 'mysql-console', [
                mysql, '--no-defaults', '--protocol=SOCKET',
                f'--socket={sock}', f'--user={CONSOLE}',
            ])
            resources.enter_context(patch.dict(os.environ, environment | {'MYSQL_BIN': str(wrapper), 'MYSQL_TEST_LOGIN_FILE': str(path / 'login.cnf')}))
            http = make_server(0, telemetry=Telemetry(path / 'telemetry'))
            resources.callback(http.server_close)
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            resources.callback(http.shutdown)
            url = f'http://127.0.0.1:{http.server_port}'
            print('MySQL', rows(root, 'SELECT VERSION()')[0][0], 'on a disposable socket-only instance')
            owner, partial = initial_http(root, url, password)
            run_browser(root, operator, url, password, owner, partial)
            finish(root, owner, partial)
            restricted_owner(root, url, password)


if __name__ == '__main__':
    main()
