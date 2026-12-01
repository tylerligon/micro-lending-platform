"""Dashboard HTTP and optional real Chromium checks on the normal disposable build."""
import json
import os
import runpy
import secrets
import select
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from contextlib import ExitStack
from http.cookiejar import CookieJar
from pathlib import Path
from unittest.mock import patch

from admin_console import literal, make_server
from security import hash_password
from telemetry import Telemetry


def mysql_wrapper(path, command):
    # The disposable root/runtime connection options replace the developer login path.
    path.write_text('#!' + sys.executable + '\nimport os, sys\ncmd = ' + repr(command) +
                    "\nos.execv(cmd[0], cmd + [a for a in sys.argv[1:] if not a.startswith('--login-path=')])\n")
    path.chmod(0o700)
    return path


class Client:
    def __init__(self, url):
        self.url = url
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.csrf = ''

    def post(self, path, body, status=200, code=None):
        request = urllib.request.Request(self.url + path, data=json.dumps(body).encode(),
            headers={'Content-Type': 'application/json', 'X-CSRF-Token': self.csrf})
        try:
            response = self.opener.open(request, timeout=15)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            data = json.load(response)
        assert response.status == status, (path, response.status, data.get('error', {}).get('code'))
        if code:
            assert set(data) == {'error'} and data['error']['code'] == code, path
        return data

    def summary(self, day):
        return self.post('/dashboard/summary', {'day': day})

    def page(self, summary, offset=0, size=20, **overrides):
        body = dict(context=summary['context'], day=summary['metrics']['DayUTC'], offset=offset, size=size)
        return self.post('/dashboard/requests', body, **overrides)


class DashboardChecks:
    day = '2026-09-12'
    many = '2026-09-09'

    def __init__(self, directory, sql, db, runtime):
        self.directory, self.db, self.runtime = directory, db, runtime
        self.sql = lambda statement: sql(statement, db)
        self.password = secrets.token_urlsafe(24)
        self.resources = ExitStack()
        self.browser = None

    def __enter__(self):
        wrapper = mysql_wrapper(self.directory/'dashboard-mysql',
                                self.runtime + ['--init-command=SET timestamp=1789214400'])
        self.resources.enter_context(patch.dict(os.environ, {'MYSQL_BIN': str(wrapper), 'ENTITLEMENTS_DATABASE': self.db}))
        server = make_server(0, telemetry=Telemetry(self.directory/'dashboard-telemetry'))
        self.resources.callback(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.resources.callback(server.shutdown)
        self.url = 'http://127.0.0.1:' + str(server.server_port)
        return self

    def __exit__(self, *args):
        self.resources.close()

    def prepare(self):
        for stmt, error in [
            ("CALL sp_daily_ods_metrics(5,'2026-09-12',UTC_TIMESTAMP(6));", 1370),
            ("CALL sp_daily_ods_snapshot(5,'2026-09-12',UTC_TIMESTAMP(6),@r);", 1370),
            ("CALL sp_require_dashboard_scope(5);", 1370),
            ("SELECT RequestID FROM LoanRequest;", 1142),
            ("SELECT Revision FROM DashboardSubmissionDay;", 1142),
            ("CALL sp_dashboard_requests(5,'2026-09-12',UTC_TIMESTAMP(6),0,0,21);", 1644),
        ]:
            result = subprocess.run(self.runtime + [self.db], input=stmt, capture_output=True, text=True)
            assert result.returncode and not result.stdout and f'ERROR {error}' in result.stderr, result.stderr
        print('PASS runtime private routines, source/revision table denials and SQL page cap', flush=True)
        # Reverse insertion order, 25 equal timestamps across the page boundary.
        values = [f"({i},1,'Page fixture',120,3,'D1','Submitted','{self.many}','{self.many} 08:00:00')"
                  for i in range(225,200,-1)]
        self.sql('INSERT INTO LoanRequest (RequestID,BorrowerID,Purpose,Principal,InstallmentCount,PolicyCode,'
                 'RequestState,CreatedAt,SubmittedAt) VALUES ' + ','.join(values))
        with patch.dict(os.environ, {'MYSQL_BIN': str(self.directory/'setup-mysql')}), \
                patch('getpass.getpass', return_value=self.password):
            for user, role in [(5, 'Administrator'), (6, 'Auditor')]:
                with patch.object(sys, 'argv', ['provision_admin.py', str(user), '--role', role]):
                    runpy.run_path(str(Path(__file__).parents[2]/'app/provision_admin.py'), run_name='__main__')
        self.sql("UPDATE `User` SET PasswordHash=" + literal(hash_password(self.password)) + ' WHERE UserID=1')
        anon = Client(self.url)
        anon.post('/dashboard/summary', {'day': self.day}, 401, 'NOT_AUTHENTICATED')
        users = []
        for login in ('admin','auditor','borrower1'):
            client = Client(self.url)
            client.csrf = client.post('/login', dict(login=login,password=self.password))['csrf']
            users.append(client)
        self.admin, self.auditor, borrower = users
        borrower.post('/dashboard/summary', {'day': self.day}, 403, 'ROLE_REQUIRED')
        self.admin.post('/dashboard/summary', {'day': self.day, 'actor': 6}, 400, 'INVALID_INPUT')
        for client in (self.admin, self.auditor):
            empty = client.summary('2026-09-10')
            self.totals(empty, ('0','0','0.00','0.00'))
            assert client.page(empty)['rows'] == []
        self.full = self.auditor.summary(self.many)
        self.totals(self.full, ('25','0','0.00','0.00'))
        page1 = self.auditor.page(self.full)
        page2 = self.auditor.page(self.full, 20)
        assert page1['next_offset'] == 20 and page2['next_offset'] is None
        assert self.ids(page1) == list(range(201,221)) and self.ids(page2) == list(range(221,226))
        print('PASS HTTP tied requests: page one IDs 201–220 (20); page two IDs 221–225 (5)', flush=True)
        body = dict(context=self.full['context'], day=self.many, offset=0, size=20)
        for invalid in [dict(size=21),dict(offset=-1),dict(filter='BorrowerID'),dict(operator='lt'),
                        dict(sort='Principal'),dict(actor=5)]:
            self.auditor.post('/dashboard/requests', body | invalid, 400, 'INVALID_INPUT')
        for mismatch in [dict(day=self.day),dict(context='unknown')]:
            self.auditor.post('/dashboard/requests', body | mismatch, 409, 'REFRESH_REQUIRED')
        self.admin.post('/dashboard/requests', body, 409, 'REFRESH_REQUIRED')
        self.auditor.page(self.full)
        self.sql("CALL sp_configure_permission(5,'Auditor','request.read',NULL,4);")
        self.auditor.page(self.full, 20, status=403, code='ROLE_REQUIRED')
        self.sql("CALL sp_configure_permission(5,'Auditor','request.read','ALL',5);")
        assert self.ids(self.auditor.page(self.full, 20)) == list(range(221,226))
        # Normal submission changes SubmittedAt on an existing Draft. The
        # revision and record must become visible together, including rollback.
        draft_day = '2026-09-08'
        empty = self.admin.summary(draft_day)
        self.sql("INSERT INTO LoanRequest (RequestID,BorrowerID,Purpose,Principal,InstallmentCount,CreatedAt) "
                 "VALUES (230,1,'Draft for revision check',120,3,'2026-09-07')")
        submit = ("UPDATE LoanRequest SET RequestState='Submitted',PolicyCode='D1',"
                  "SubmittedAt='2026-09-08 08:00:00' WHERE RequestID=230")
        self.sql('START TRANSACTION; ' + submit + '; ROLLBACK;')
        assert self.ids(self.admin.page(empty)) == []
        self.sql(submit)
        self.admin.page(empty, status=409, code='REFRESH_REQUIRED')
        assert self.ids(self.admin.page(self.admin.summary(draft_day))) == [230]
        print('PASS HTTP query/context/actor denials; Auditor page 2 denied after revocation; exact IDs after restoration', flush=True)

    @staticmethod
    def ids(page):
        assert all(set(row) == {'RequestID','SubmittedAt'} for row in page['rows'])
        return [int(row['RequestID']) for row in page['rows']]

    @staticmethod
    def totals(summary, expected):
        m = summary['metrics']
        assert m['CutoffUTC'] == '2026-09-12 12:00:00.000000', m
        assert tuple(m[k] for k in ('RequestsSubmitted','LoansActivated','FundedPrincipal','RepaymentsPosted')) == expected, m

    def before_commit(self):
        for client in (self.auditor, self.admin):
            self.three = client.summary(self.day)
            self.totals(self.three, ('3','2','1200.02','420.03'))
            assert self.ids(client.page(self.three)) == [103,104,109]
        if os.environ.get('DASHBOARD_BROWSER') == '1':
            self.browser = subprocess.Popen(['node', str(Path(__file__).with_name('dashboard_browser.cjs')), self.url],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            self.resources.callback(self.stop_browser)
            self.browser.stdin.write(self.password+'\n')
            self.browser.stdin.flush()
            assert select.select([self.browser.stdout], [], [], 45)[0], 'Browser did not reach the commit barrier'
            assert self.browser.stdout.readline().strip() == 'ready', 'Browser did not display the original three'

    def stop_browser(self):
        if self.browser.poll() is None:
            self.browser.kill()
            self.browser.communicate()

    def after_commit(self):
        self.admin.page(self.three, status=409, code='REFRESH_REQUIRED')
        fresh = self.admin.summary(self.day)
        self.totals(fresh, ('4','2','1200.02','420.03'))
        assert self.ids(self.admin.page(fresh)) == [103,104,111,109]
        print('PASS HTTP fixed-noon late commit: 3 to 409 to 4; new keys 103,104,111,109', flush=True)
        if self.browser:
            out, _ = self.browser.communicate('committed\n', timeout=60)
            assert self.browser.returncode == 0, 'Browser assertions failed'
            print(out.strip(), flush=True)
