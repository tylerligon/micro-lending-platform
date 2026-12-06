"""Concurrent, session-authenticated local administration application.
Run python3 app/admin_console.py after the isolated build; see docs/Entitlements.md.
"""
from contextlib import closing
from datetime import date, datetime
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
import html
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time
from urllib.parse import urlsplit, parse_qs
from xml.etree import ElementTree as ET
from delegated_identity import DelegatedIdentity, configured_key, service_connection
from page_cursor import utc
from security import Sessions, hash_password, verify_password
from telemetry import Telemetry


DASHBOARD_FINANCIAL_PAGES = {
    '/dashboard/loans': ('loans', 'ActivationRevision', 'LoansActivated'),
    '/dashboard/funded-principal': ('funded-principal', 'ActivationRevision', 'LoansActivated'),
    '/dashboard/repayments': ('repayments', 'RepaymentRevision', 'RepaymentCount'),
}
BORROWER_REQUEST = re.compile(r'/borrower/requests/([0-9]{1,20})/(edit|submit)')
BORROWER_PATHS = {'/borrower/workspace', '/borrower/profile', '/borrower/requests'}
NOTES_PAGE = '/admin/oversight-notes'
NOTES_READ = '/admin/oversight-notes/list'
NOTES_APPEND = '/notes'
DELINQUENCY_PAGE = '/admin/delinquency'
DELINQUENCY_ACCESS = '/admin/delinquency/access'
DELINQUENCY_ACTION = re.compile(r'/admin/loans/([0-9]{1,20})/evaluate')
AUDIT_PAGE = '/audit-trail'
AUDIT_SEARCH = '/audit-trail/search'
AUDIT_ATTEMPT = '/audit-trail/attempt'
BORROWER_LOAN_LIST = '/borrower/loans'
BORROWER_LOAN_DETAIL = re.compile(r'/borrower/loans/([0-9]{1,20})')
MARKETPLACE_PATHS = {'/fundable-requests', '/lender/contributions'}
REVIEW_QUEUE_PATH = '/admin/review/queue'
REVIEW_DETAIL = re.compile(r'/admin/review/requests/([0-9]{1,20})')
CREDIT_PATH = re.compile(r'/requests/([0-9]{1,20})/(review|contributions|cancel)')
DASHBOARD_POST_PATHS = {'/dashboard/summary', '/dashboard/requests', *DASHBOARD_FINANCIAL_PAGES}


def literal(value):
    if value is None: return 'NULL'
    if type(value) in (int, bool): return str(int(value))
    return "CONVERT(X'" + str(value).encode().hex() + "' USING utf8mb4)"


TRANSACTION_ATTEMPTS = 3


class ActionError(Exception):
    def __init__(self, code, status=403, number=1644, uncertain=False, details=None):
        self.code, self.status, self.number, self.uncertain = code, status, number, uncertain
        self.details = details or {}
        self.retryable = False
        super().__init__(code)

    def audit_reason(self):
        # The public error taxonomy is wider than AuditEvent's reason constraint.
        return {
            'AUDIT_WINDOW_INVALID': 'INVALID_INPUT',
            'AUDIT_UNAVAILABLE': 'DB_ERROR',
            'CREDIT_INELIGIBLE': 'AFFORDABILITY_FAIL',
            'INVALID_FIELD': 'INVALID_INPUT',
            'LOAN_ALREADY_SETTLED': 'INVALID_STATE',
            'LOAN_UNAVAILABLE': 'UNKNOWN_TARGET',
            'MARKETPLACE_UNAVAILABLE': 'DB_ERROR',
            'NOTE_CORRECTION_INVALID': 'INVALID_INPUT',
            'OPERATION_REFERENCE_CONFLICT': 'OPERATION_CONFLICT',
            'PAYMENT_EXCEEDS_BALANCE': 'OVERPAYMENT',
            'PROFILE_ENVELOPE_INVALID': 'CIPHER_INVALID',
            'PROFILE_REQUIRED': 'INVALID_STATE',
            'REFRESH_REQUIRED': 'STALE_VERSION',
        }.get(self.code, self.code)

    def caller_outcome(self):
        if self.status >= 500:
            if self.retryable:
                return 'retryable', 'retry_once'
            return 'critical', 'stop_and_contact_support'
        return {
            401: ('authentication', 'sign_in'),
            403: ('forbidden', 'check_access'),
            404: ('not_found', 'check_target'),
            409: ('conflict', 'refresh_and_review'),
            429: ('rate_limited', 'wait_and_try_again'),
        }.get(self.status, ('validation', 'correct_input'))


def classify(number, message):
    if number == 1213: return ActionError('DB_DEADLOCK', 503, number)
    if number == 1205: return ActionError('DB_LOCK_TIMEOUT', 503, number)
    if number in (2002,2003,2006,2013): return ActionError('DB_ERROR',503,number,number in (2006,2013))
    if re.search(r'audit.*(?:failure|unavailable)', message, re.IGNORECASE):
        return ActionError('INTEGRITY_FAILURE', 503, number)
    if number == 1644 and 'Dashboard refresh required' in message: return ActionError('REFRESH_REQUIRED',409)
    if number == 1644 and 'Operation reference conflict' in message:
        return ActionError('OPERATION_REFERENCE_CONFLICT',409,number)
    if number == 1644 and 'Payment exceeds outstanding principal' in message:
        return ActionError('PAYMENT_EXCEEDS_BALANCE',400,number)
    if number == 1644 and 'Invalid window or outside temporal coverage' in message:
        return ActionError('AUDIT_WINDOW_INVALID',400,number)
    if number == 1644 and 'Temporal read permission denied' in message:
        return ActionError('ROLE_REQUIRED',403,number)
    if number == 1644 and 'Temporal coverage unavailable' in message:
        return ActionError('AUDIT_UNAVAILABLE',503,number)
    if number == 1644 and 'Oversight target unavailable' in message:
        return ActionError('UNKNOWN_TARGET',404,number)
    if number == 1644 and 'Correction must reference an earlier note' in message:
        return ActionError('NOTE_CORRECTION_INVALID',400,number)
    if number == 1644 and 'Loan already settled' in message:
        return ActionError('LOAN_ALREADY_SETTLED',409,number)
    if number == 1644 and any(detail in message for detail in (
        'Incomplete operation receipt', 'Repayment reconciliation failed', 'Insufficient schedule',
        'Delinquency observation integrity failure'
    )):
        return ActionError('INTEGRITY_FAILURE',503,number)
    if number == 1644:
        for prefix, field in (('Review reason', 'reason'), ('Cancellation reason', 'reason'),
                              ('Note', 'noteText'), ('Contribution', 'amount')):
            if prefix + ' fails current form definition' in message:
                return ActionError('INVALID_FIELD', 422, number, details={'field': field})
        credit_errors = {
            'Request is unavailable': ('UNKNOWN_TARGET', 404),
            'Workflow transition unavailable': ('INVALID_STATE', 409),
            'Borrower profile is required': ('PROFILE_REQUIRED', 409),
            'Installment option unavailable': ('INVALID_FIELD', 422),
            'Passing assessment required': ('INVALID_STATE', 409),
            'Funding deadline reached': ('DEADLINE_REACHED', 409),
            'Funding capacity exceeded': ('CAPACITY_EXCEEDED', 409),
            'Borrower account is not active': ('ACCOUNT_RESTRICTED', 409),
            'Self funding is forbidden': ('SELF_FUNDING', 403),
            'Credit workflow integrity failure': ('INTEGRITY_FAILURE', 503),
            'Open funding has no final approval': ('INTEGRITY_FAILURE', 503),
        }
        for detail, (code, status) in credit_errors.items():
            if detail in message:
                return ActionError(code, status, number)
    if number == 1644 and 'version' in message: return ActionError('STALE_VERSION',409,number)
    if number == 1644 and 'Loan unavailable' in message: return ActionError('LOAN_UNAVAILABLE',404,number)
    if number == 1644 and ('Owner' in message or 'Owned' in message): return ActionError('OWNER_REQUIRED',403,number)
    if number == 1644 and 'Participation' in message: return ActionError('PARTICIPATION_REQUIRED',403,number)
    if number == 1644 and 'Permission' in message: return ActionError('ROLE_REQUIRED',403,number)
    if number == 1644 and 'Delegation denied' in message: return ActionError('DELEGATION_DENIED',403,number)
    return ActionError('INVALID_INPUT' if number == 1644 else 'DB_ERROR',400 if number == 1644 else 503,number)


class Database:
    slots = threading.BoundedSemaphore(4)

    def __init__(self, actor=None, context=None, telemetry=None, parent_span=None):
        self.actor, self.context, self.telemetry = actor, context or secrets.token_hex(16), telemetry
        self.trace_id, self.parent_span = self.context, parent_span
        self.attempts = 1
        self.name = os.environ.get('ENTITLEMENTS_DATABASE','micro_lending_midterm_demo')
        if not re.fullmatch('[A-Za-z0-9_]+',self.name): raise ValueError('Invalid database')

    def query(self, sql, *, result_sets=False):
        operation = re.search(r'CALL (sp_[a-z_]+)', sql)
        return self._measure(operation[1] if operation else 'SELECT',
                             lambda: self._query_cli(sql, result_sets))

    def _measure(self, operation, execute):
        start, started_at = time.monotonic(), time.time()
        acquire_span, database_span = secrets.token_hex(8), secrets.token_hex(8)
        acquired = self.slots.acquire(timeout=3)
        waited = time.monotonic()-start
        if self.telemetry:
            self.telemetry.observe('db_acquire_duration_seconds',waited)
            self.telemetry.log('span',self.context,trace_id=self.trace_id,span_id=acquire_span,
                               parent_span_id=self.parent_span,name='db.acquire_slot',component='application',
                               start_time=started_at,end_time=time.time(),duration_ms=round(waited*1000,2),
                               outcome='success' if acquired else 'error')
        if not acquired:
            if self.telemetry: self.telemetry.count('db_acquire_timeouts_total')
            raise ActionError('DB_ERROR',503)
        if self.telemetry:
            self.telemetry.gauge('db_connection_slots_in_use',delta=1)
            self.telemetry.count('db_operations_total')
        execution_start, execution_at, outcome = time.monotonic(),time.time(),'error'
        try:
            result = execute()
            outcome = 'success'
            return result
        finally:
            elapsed=time.monotonic()-execution_start
            self.slots.release()
            if self.telemetry:
                self.telemetry.gauge('db_connection_slots_in_use',delta=-1)
                self.telemetry.observe('db_client_duration_seconds',elapsed)
                if outcome=='error': self.telemetry.count('db_errors_total')
                self.telemetry.log('span',self.context,trace_id=self.trace_id,span_id=database_span,
                                   parent_span_id=self.parent_span,name='mysql.client_round_trip',component='mysql',operation=operation,
                                   start_time=execution_at,end_time=time.time(),duration_ms=round(elapsed*1000,2),outcome=outcome)
                if elapsed >= .5: self.telemetry.count('slow_database_calls')

    def _query_cli(self, sql, result_sets):
        # CLI round-trip includes connection establishment and SQL execution.
        command = [os.environ.get('MYSQL_BIN','/usr/local/mysql/bin/mysql'),
                   '--login-path='+os.environ.get('MYSQL_LOGIN_PATH','cs437'),
                   '--connect-timeout=3','--xml',self.name]
        socket = os.environ.get('MYSQL_UNIX_SOCKET')
        if socket:
            command[2:2] = ['--protocol=SOCKET', '--socket=' + socket]
        mysql_user = os.environ.get('LENDING_MYSQL_USER')
        if mysql_user:
            command[2:2] = ['--user=' + mysql_user]
        # Each CLI call uses a fresh connection. No identity can survive into another request.
        prepared = (
            f"SET @ml_context=UNHEX('{self.context}'), @ml_signed_in_user={literal(self.actor)}; "
            "SET SESSION innodb_lock_wait_timeout=3; " + sql
        )
        try:
            result = subprocess.run(command,input=prepared,text=True,capture_output=True,timeout=10)
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise ActionError('CONNECTION_LOST',503,2013,True) from exc
        if result.returncode:
            match = re.search(r'ERROR (\d+)',result.stderr)
            raise classify(int(match.group(1)) if match else 2003,result.stderr)
        if not result.stdout.strip():
            return []
        xml = re.sub(r'<\?xml[^>]*\?>','',result.stdout)
        try:
            root = ET.fromstring('<results>'+xml+'</results>')
        except ET.ParseError:
            raise ActionError('DB_ERROR', 503, uncertain=True) from None
        def read_rows(element):
            return [{f.attrib['name']:f.text for f in row} for row in element.findall('.//row')]

        rows = [read_rows(group) for group in root.findall('resultset')] if result_sets else read_rows(root)
        return rows

    def delegated(self, operation, *arguments, service='', result_sets=False):
        import pymysql
        from pymysql.cursors import DictCursor

        def execute():
            try:
                key = configured_key(service)
                with closing(service_connection(service, database=self.name)) as connection:
                    with connection.cursor(DictCursor) as cursor:
                        cursor.execute('SET SESSION innodb_lock_wait_timeout=3')
                        DelegatedIdentity(connection, key, self.actor, self.context).execute(
                            cursor, operation, *arguments)
                        groups = []
                        while True:
                            if cursor.description:
                                groups.append([{name: value.decode('utf-8') if isinstance(value, bytes)
                                                else str(value) if value is not None else None
                                                for name, value in row.items()} for row in cursor.fetchall()])
                            if not cursor.nextset():
                                break
                        return groups if result_sets else next(iter(groups), [])
            except pymysql.MySQLError as error:
                raise classify(*error.args[:2]) from None

        event = 'permission_matrix' if operation == 'permission_matrix' else 'sp_' + operation
        return self._measure(event, execute)

    def matrix(self):
        return self.delegated('permission_matrix')

    def workflow(self):
        return self.delegated('workflow_policy')

    def action(self, route, data):
        name, keys = {'/role':('configure_role',['code','category','description','active','version']),
                      '/permission':('configure_permission',['role','permission','scope','version']),
                      '/membership':('set_role',['user','role','grant']),
                      '/workflow':('set_request_transition',['action','state','enabled','version'])}[route]
        if not isinstance(data, dict) or data.keys() != set(keys):
            raise ValueError('Unexpected or missing configuration field')
        values = [data[k] for k in keys]
        for key,value in zip(keys,values):
            if key in ('version','user') and value is not None and type(value) is not int: raise ValueError('Integer required')
            if key in ('active','grant','enabled') and type(value) is not bool: raise ValueError('Boolean required')
            if isinstance(value,str) and len(value)>255: raise ValueError('Value too long')
        return self.transaction(route, lambda: self.delegated(name, *values))

    def transaction(self, route, execute):
        while True:
            try:
                return execute()
            except ActionError as error:
                if error.uncertain or error.number not in (1213, 1205):
                    raise
                if self.attempts == TRANSACTION_ATTEMPTS:
                    error.retryable = True
                    raise
                # Keep evidence for each attempt before changing its context.
                try:
                    self.failure(route, error)
                except ActionError:
                    raise ActionError('INTEGRITY_FAILURE', 503) from None
                previous = self.context
                self.context = secrets.token_hex(16)
                self.attempts += 1
                if self.telemetry:
                    self.telemetry.count('transaction_retries')
                    self.telemetry.log('retry', self.trace_id, attempt=self.attempts,
                                       reason=error.code, failed_attempt_context_id=previous,
                                       attempt_context_id=self.context)
                time.sleep(0.02 * (self.attempts - 1))

    def failure(self, action, error):
        # Verification failures are recorded by the database without a person.
        if error.code == 'DELEGATION_DENIED':
            return
        if self.actor is not None:
            self.delegated('record_failure', action, error.audit_reason(), error.status >= 500)
        else:
            arguments = ','.join(map(literal, (action, error.audit_reason(), error.status >= 500)))
            self.query(f"CALL sp_anonymous_failure({arguments},UNHEX('{self.context}'));")


class ConcurrentServer(HTTPServer):
    """Bound both running request handlers and queued requests; no thread-per-client growth."""
    def __init__(self, address, handler):
        super().__init__(address,handler)
        self.executor, self.capacity = ThreadPoolExecutor(max_workers=8), threading.BoundedSemaphore(16)

    def process_request(self, request, address):
        if not self.capacity.acquire(blocking=False):
            request.sendall(b'HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n')
            if hasattr(self,'telemetry'): self.telemetry.count('request_capacity_denials')
            self.shutdown_request(request)
            return
        self.executor.submit(self.run_request,request,address)

    def run_request(self, request, address):
        try:
            request.settimeout(10)
            self.finish_request(request,address)
        except Exception:
            pass  # Individual handler termination never logs request bodies/headers.
        finally:
            self.shutdown_request(request)
            self.capacity.release()

    def server_close(self):
        super().server_close()
        if hasattr(self,'stop_monitor'): self.stop_monitor.set()
        self.executor.shutdown(wait=True)


def make_server(port=8765, telemetry=None, sessions=None, *, dashboard_url=None, extract_snapshot=None, credit_handler=None,
                borrower_handler=None, review_reader=None, marketplace_reader=None, loan_reader=None, audit_reader=None,
                delinquency=False, oversight=False, report_reader=None, lending_forms=False):
    telemetry = telemetry or Telemetry(os.environ.get('ENTITLEMENTS_LOG_DIR','/tmp/micro-lending-telemetry'))
    sessions = sessions or Sessions()
    telemetry.gauge('db_connection_slots_capacity',4)
    telemetry.gauge('http_worker_capacity',8)
    telemetry.gauge('db_connection_slots_in_use',0)
    telemetry.gauge('http_requests_in_progress',0)
    login_lock, login_attempts = threading.Lock(), {}
    # Used for equal-cost unknown-login verification. Never an account credential.
    from audit_trail import make_history_reader
    history_reader = make_history_reader() if audit_reader else None
    dummy_hash = hash_password(secrets.token_urlsafe(24))
    secure = os.environ.get('ENTITLEMENTS_SECURE_COOKIE') == '1'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass

        def reply(self,status,value,kind='application/json',cookie=None):
            raw = (value if isinstance(value,str) else json.dumps(value)).encode()
            self.send_response(status)
            self.send_header('Content-Type',kind)
            self.send_header('Content-Length',str(len(raw)))
            self.send_header('X-Correlation-ID', self.db.trace_id)
            self.send_header('X-Attempt-Count', str(self.db.attempts))
            if status < 400 and not hasattr(self, 'response_outcome'):
                self.response_outcome, self.caller_action = 'success', 'none'
            if hasattr(self, 'response_outcome'):
                self.send_header('X-Outcome', self.response_outcome)
                self.send_header('X-Caller-Action', self.caller_action)
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('X-Frame-Options','DENY')
            if cookie: self.send_header('Set-Cookie',cookie)
            try:
                self.end_headers()
                self.wfile.write(raw)
            except (ConnectionError, TimeoutError):
                # The client may have gone away after the action committed.
                telemetry.log('response_delivery', self.db.trace_id, outcome='failed', status=status)

        def body(self, limit=8192):
            size = int(self.headers.get('Content-Length','0'))
            if not 0<size<=limit: raise ValueError('Invalid size')
            data = json.loads(self.rfile.read(size))
            if not isinstance(data,dict): raise ValueError('Object required')
            return data

        def session(self, allow_restricted=False):
            cookie = SimpleCookie()
            try: cookie.load(self.headers.get('Cookie',''))
            except Exception: raise ActionError('NOT_AUTHENTICATED',401)
            token = cookie['session'].value if 'session' in cookie else ''
            row = sessions.get(token)
            if not row: raise ActionError('NOT_AUTHENTICATED',401)
            self.db.actor = row['user']
            current = self.db.query('CALL sp_session_user('+literal(row['user'])+');')
            status = current[0]['AccountStatus'] if current else None
            if status not in ('Active', 'Restricted'):
                sessions.revoke(token)
                raise ActionError('ACCOUNT_INACTIVE',403)
            if status == 'Restricted' and not allow_restricted:
                raise ActionError('ROLE_REQUIRED',403)
            return token,row

        def login(self):
            # Cross-origin login CSRF is blocked; unauthenticated callers have no token yet.
            origin = self.headers.get('Origin')
            if origin and origin != os.environ.get('ENTITLEMENTS_PUBLIC_ORIGIN','http://'+self.headers.get('Host','')):
                raise ActionError('INVALID_INPUT',403)
            now, address = time.monotonic(),self.client_address[0]
            with login_lock:
                if address not in login_attempts and len(login_attempts)>=1024: raise ActionError('NOT_AUTHENTICATED',429)
                attempts = login_attempts.setdefault(address,deque(maxlen=10))
                while attempts and now-attempts[0]>=60: attempts.popleft()
                if len(attempts)>=10: raise ActionError('NOT_AUTHENTICATED',429)
                attempts.append(now)
            data = self.body()
            login,password = data.get('login'),data.get('password')
            if not isinstance(login,str) or not isinstance(password,str) or len(login)>80 or len(password)>256:
                raise ActionError('NOT_AUTHENTICATED',401)
            rows = self.db.query('CALL sp_auth_lookup('+literal(login)+');')
            valid = verify_password(password,rows[0]['PasswordHash'] if rows else dummy_hash)
            if not rows or not valid or rows[0]['AccountStatus'] not in ('Active', 'Restricted'):
                raise ActionError('NOT_AUTHENTICATED',401)
            user = int(rows[0]['UserID'])
            # Rotate any previous session in this browser after successful authentication.
            old = SimpleCookie(); old.load(self.headers.get('Cookie',''))
            if 'session' in old: sessions.revoke(old['session'].value)
            token,csrf = sessions.create(user)
            self.db.actor = user
            self.reply(200,{'csrf':csrf,'user_id':user},cookie='session='+token+'; HttpOnly; SameSite=Strict; Path=/'+('; Secure' if secure else ''))

        def dashboard(self, token, session):
            data = self.body()
            if urlsplit(self.target).query:
                raise ValueError('Unexpected query parameters')
            if self.path == '/dashboard/summary':
                if set(data) != {'day'} or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', data['day']):
                    raise ValueError('UTC calendar day required')
                day = date.fromisoformat(data['day'])
                if day.year < 1000 or day == date.max:
                    raise ValueError('Unsupported day')
                totals, detail = self.db.query(
                    f'CALL sp_dashboard_summary({literal(self.db.actor)},{literal(day)});')
                detail.update(RequestsSubmitted=totals['RequestsSubmitted'], LoansActivated=totals['LoansActivated'])
                context = {'id': secrets.token_urlsafe(24), 'day': totals['DayUTC'],
                           'cutoff': totals['CutoffUTC'], 'detail': detail}
                sessions.set_dashboard(token, context)
                self.reply(200, {'metrics': totals, 'context': context['id']})
                return

            if set(data) != {'context', 'day', 'offset', 'size'}:
                raise ValueError('Unsupported dashboard page parameters')
            offset, size = data['offset'], data['size']
            if type(offset) is not int or not 0 <= offset <= 2**63-1 or type(size) is not int or not 1 <= size <= 20:
                raise ValueError('Invalid page bounds')
            context = session.get('dashboard')
            if not context or data['context'] != context['id'] or data['day'] != context['day']:
                raise ActionError('REFRESH_REQUIRED', 409)
            detail = context['detail']
            metric = DASHBOARD_FINANCIAL_PAGES.get(self.path)
            procedure = 'sp_dashboard_requests'
            revision, count = 'Revision', 'RequestsSubmitted'
            if metric:
                name, revision, count = metric
                procedure = 'sp_dashboard_financial_page'
            args = [self.db.actor, context['day'], context['cutoff'], int(detail[revision]), offset, size]
            if metric:
                args.append(name)
            rows = self.db.query(f"CALL {procedure}({','.join(map(literal, args))});")
            end = offset + len(rows)
            total_rows = int(detail[count])
            result = {'rows': rows, 'offset': offset, 'next_offset': end if end < total_rows else None}
            if metric:
                result['total_rows'] = detail[count]
            self.reply(200, result)

        def form_fields(self, form):
            from lending_forms import current_fields
            return current_fields(self.db, form)

        def append_note(self):
            from oversight_notes import append

            origin = self.headers.get('Origin')
            if origin and origin != os.environ.get('ENTITLEMENTS_PUBLIC_ORIGIN', 'http://' + self.headers.get('Host', '')):
                raise ActionError('INVALID_INPUT', 403)
            self.reply(201, append(self.db, self.body(limit=50000),
                                   self.form_fields if lending_forms else None))

        def evaluate_delinquency(self, raw_id):
            loan_id = int(raw_id)
            origin = self.headers.get('Origin')
            if origin and origin != os.environ.get('ENTITLEMENTS_PUBLIC_ORIGIN', 'http://' + self.headers.get('Host', '')):
                raise ActionError('INVALID_INPUT', 403)
            if not 0 < loan_id < 2**64 or self.body() != {}:
                raise ValueError('Expected loan ID and empty evaluation body')
            if lending_forms:
                from lending_forms import validate
                validate(self.form_fields('evaluate'), {'loan': raw_id})
            result, = self.db.delegated('evaluate_delinquency', loan_id)
            for field in ('asOf','lastEvaluatedAt'):
                result[field] = utc(datetime.fromisoformat(result[field]))
            for field in ('evaluated','conditionChanged'):
                result[field] = result[field] == '1'
            result['daysPastDue'] = int(result['daysPastDue'])
            self.reply(200, result)

        def post_repayment(self):
            origin = self.headers.get('Origin')
            if origin and origin != os.environ.get('ENTITLEMENTS_PUBLIC_ORIGIN', 'http://' + self.headers.get('Host', '')):
                raise ActionError('INVALID_INPUT', 403)
            data = self.body()
            fields = {'loan_id', 'amount', 'reference'}
            if set(data) - {'formRevision'} != fields or ('formRevision' in data and not loan_reader):
                raise ValueError('Expected loan_id, amount and reference, with optional formRevision')
            loan_id, amount, reference = (data[key] for key in ('loan_id', 'amount', 'reference'))
            if isinstance(loan_id, str) and re.fullmatch(r'[0-9]{1,20}', loan_id):
                loan_id = int(loan_id)
            if (type(loan_id) is not int or not 0 < loan_id < 2**64
                    or not isinstance(amount, str) or not isinstance(reference, str)):
                raise ValueError('Invalid repayment data')
            revision = data.get('formRevision')
            if 'formRevision' in data and (not isinstance(revision, str)
                    or not re.fullmatch(r'[0-9]{1,20}', revision) or not 0 < int(revision) < 2**64):
                raise ValueError('Invalid repayment form revision')
            def post():
                if loan_reader:
                    return self.db.delegated('post_repayment_form', loan_id, amount, reference,
                                             int(revision) if revision else None, service='REPAYMENT_')
                return self.db.delegated('post_repayment', loan_id, amount, reference, service='REPAYMENT_')
            rows = self.db.transaction('/repayments', post)
            try:
                row, = rows
                status, receipt = row['ReceiptSnapshot'].split('\n', 1)
                status, receipt = int(status), json.loads(receipt)
            except (ValueError, KeyError, TypeError, AttributeError):
                raise ActionError('DB_ERROR', 503, uncertain=True) from None
            self.reply(status, receipt)

        def post_credit(self, request_id, route):
            if not 0 < request_id < 2**64:
                raise ValueError('Invalid request ID')
            origin = self.headers.get('Origin')
            if origin and origin != os.environ.get('ENTITLEMENTS_PUBLIC_ORIGIN', 'http://' + self.headers.get('Host', '')):
                raise ActionError('INVALID_INPUT', 403)
            data = self.body()
            if route == 'cancel':
                from borrower_intake import unsigned
                if set(data) != {'reason','expectedVersion'} or not isinstance(data['reason'], str):
                    raise ValueError('Invalid cancellation input')
                version = unsigned(data['expectedVersion'])
                row, = self.db.delegated('cancel_request', request_id, version, data['reason'],
                                         service='CREDIT_')
                self.reply(200, {'requestID':row['RequestID'],'state':row['RequestState'],
                                 'rowVersion':int(row['RowVersion']),'releasedCount':int(row['ReleasedCount'])})
                return
            if route == 'review':
                version = data.get('expectedVersion')
                if isinstance(version, str) and re.fullmatch(r'[0-9]{1,20}', version):
                    version = int(version)
                if (set(data) != {'decision','reason','expectedVersion'}
                        or data['decision'] not in ('Approve','Reject')
                        or not isinstance(data['reason'], str)
                        or type(version) is not int or not 0 <= version < 2**64):
                    raise ValueError('Invalid review input')
                action = data['decision'] + 'Request'
                params = {'version': version, 'reason': data['reason']}
            else:
                reference = self.headers.get('Idempotency-Key')
                if set(data) != {'amount'} or not isinstance(data['amount'], str) or not reference:
                    raise ValueError('Invalid contribution input')
                action = 'CommitFunding'
                params = {'amount': data['amount'], 'reference': reference}
            if credit_handler is None:
                raise ActionError('CIPHER_INVALID',503)

            from credit_workflow import CreditCipherError
            from pymysql import MySQLError
            try:
                status, result = credit_handler(self.db.actor, self.db.context, action, request_id, **params)
            except CreditCipherError:
                raise ActionError('CIPHER_INVALID',503) from None
            except MySQLError as error:
                raise classify(*error.args[:2]) from None
            if status == 409:
                code = 'CREDIT_INELIGIBLE'
                if route == 'review':
                    code = 'AFFORDABILITY_FAIL' if result['noDelinquencyPass'] else 'DELINQUENCY_PRESENT'
                # The database already retained this failed evaluation. Dispatch correlates
                # it with the denial without recording a second attempt.
                raise ActionError(code,409,details=result)
            self.reply(status, result)

        def borrower(self, route, match=None):
            from borrower_intake import unsigned

            request_id = unsigned(match[1], 1) if match else None
            before, data = None, {}
            if self.command == 'GET':
                filters = parse_qs(urlsplit(self.target).query, keep_blank_values=True)
                if filters.keys() - {'before'} or ('before' in filters and len(filters['before']) != 1):
                    raise ValueError('Invalid paging filter')
                if 'before' in filters:
                    before = unsigned(filters['before'][0], 1)
            else:
                origin = self.headers.get('Origin')
                if origin and origin != os.environ.get('ENTITLEMENTS_PUBLIC_ORIGIN', 'http://' + self.headers.get('Host', '')):
                    raise ActionError('INVALID_INPUT', 403)
                data = self.body()
            status, result = borrower_handler(self.db.actor, self.db.context, self.command, route,
                                              data, request_id, before)
            if route == 'workspace' and not os.environ.get('LENDING_CREDIT_MYSQL_USER'):
                result['transitions'] = [
                    transition for transition in result['transitions']
                    if transition['ActionCode'] not in ('CancelDraft', 'CancelRequest')
                ]
            if route == 'submit' and status == 202:
                self.response_outcome, self.caller_action = 'committed_warning', 'resume_assessment'
                result = {**result, 'warning': {
                    'code': 'ASSESSMENT_PENDING', 'context_id': self.db.trace_id,
                    'category': self.response_outcome, 'caller_action': self.caller_action,
                }}
                telemetry.count('committed_warnings')
                telemetry.log('warning', self.db.trace_id, outcome='committed_warning',
                              code='ASSESSMENT_PENDING', caller_action=self.caller_action)
            self.reply(status, result)

        def handle_action(self):
            if self.path == '/lending-form.js' and self.command == 'GET':
                self.reply(200, Path(__file__).with_name('lending_form.js').read_text(encoding='utf-8'),
                           'text/javascript; charset=utf-8')
                return
            if self.path == '/healthz' and self.command == 'GET':
                self.reply(200, {'service': 'lending'})
                return
            if extract_snapshot and self.path == '/internal/v1/reporting-snapshot' and self.command == 'GET':
                status, result = extract_snapshot(self.headers.get('Authorization', ''))
                self.reply(status, result)
                return
            if self.path == '/login' and self.command=='POST': self.login(); return
            if self.path=='/' and self.command=='GET':
                page = Path(__file__).with_name('admin.html').read_text()
                if lending_forms:
                    page = page.replace('<nav>', '<body data-lending-forms><nav>', 1)
                if oversight:
                    page = page.replace('<h1>', '<nav><a href="/admin/oversight-notes">Oversight notes</a></nav><h1>', 1)
                if report_reader:
                    page = page.replace('<h1>', '<nav><a href="/operational-reports">Operational reports</a></nav><h1>', 1)
                if delinquency:
                    page = page.replace('<h1>', '<nav><a href="/admin/delinquency">Loan delinquency</a></nav><h1>', 1)
                if audit_reader:
                    page = page.replace('<h1>', '<nav><a href="/audit-trail">Audit Trail</a></nav><h1>', 1)
                if loan_reader:
                    page = page.replace('<h1>', '<nav><a href="/borrower/repayment">Borrower repayment</a></nav><h1>', 1)
                if marketplace_reader:
                    page = page.replace('<h1>', '<nav><a href="/marketplace">Lender marketplace</a></nav><h1>', 1)
                if review_reader:
                    page = page.replace('<h1>', '<nav><a href="/review-queue">Review queue</a></nav><h1>', 1)
                if borrower_handler:
                    page = page.replace('<h1>', '<nav><a href="/borrower">Borrower workspace</a></nav><h1>', 1)
                if dashboard_url is not None:
                    page = page.replace('href="/dashboard"', f'href="{html.escape(dashboard_url)}"')
                self.reply(200,page,'text/html; charset=utf-8'); return
            if self.path == '/dashboard' and self.command == 'GET':
                if dashboard_url is None:
                    self.reply(200, Path(__file__).with_name('dashboard.html').read_text(), 'text/html; charset=utf-8')
                else:
                    self.reply(404, {'error': {'code': 'NOT_FOUND'}})
                return
            if self.path == NOTES_PAGE and self.command == 'GET' and oversight:
                self.reply(200, Path(__file__).with_name('oversight_notes.html').read_text(encoding='utf-8'),
                           'text/html; charset=utf-8')
                return
            if self.path == DELINQUENCY_PAGE and self.command == 'GET' and delinquency:
                self.reply(200, Path(__file__).with_name('delinquency.html').read_text(encoding='utf-8'),
                           'text/html; charset=utf-8')
                return
            if self.path == AUDIT_PAGE and self.command == 'GET' and audit_reader:
                self.reply(200, Path(__file__).with_name('audit_trail.html').read_text(encoding='utf-8'),
                           'text/html; charset=utf-8')
                return
            if self.path == '/borrower/repayment' and self.command == 'GET' and loan_reader:
                self.reply(200, Path(__file__).with_name('borrower_repayment.html').read_text(encoding='utf-8'),
                           'text/html; charset=utf-8')
                return
            if self.path == '/marketplace' and self.command == 'GET' and marketplace_reader:
                self.reply(200, Path(__file__).with_name('marketplace.html').read_text(encoding='utf-8'),
                           'text/html; charset=utf-8')
                return
            if self.path == '/review-queue' and self.command == 'GET' and review_reader:
                self.reply(200, Path(__file__).with_name('review_queue.html').read_text(encoding='utf-8'),
                           'text/html; charset=utf-8')
                return
            report_path = None
            if report_reader and self.command == 'GET':
                from operational_reports import PAGE, WORKLIST, route
                report_path = route(self.path)
                if report_path == PAGE:
                    document = Path(__file__).with_name('operational_reports.html').read_text(encoding='utf-8')
                    self.reply(200, document, 'text/html; charset=utf-8')
                    return
            if self.path == '/borrower' and self.command == 'GET' and borrower_handler:
                self.reply(200, Path(__file__).with_name('borrower.html').read_text(encoding='utf-8'),
                           'text/html; charset=utf-8')
                return
            credit = CREDIT_PATH.fullmatch(self.path)
            borrower_request = BORROWER_REQUEST.fullmatch(self.path) if borrower_handler else None
            borrower_api = borrower_handler and (borrower_request or self.path in BORROWER_PATHS)
            loan_detail = BORROWER_LOAN_DETAIL.fullmatch(self.path)
            loan_api = loan_reader and (self.path == BORROWER_LOAN_LIST or loan_detail)
            token,row = self.session(allow_restricted=self.path in ('/session','/logout','/repayments')
                                     or bool(loan_api and self.command=='GET')
                                     or bool(report_path and report_path in (WORKLIST, '/loans/schedule', '/lender/participation', '/reports/delinquency'))
                                     or bool(credit and credit[2]=='cancel')
                                     or bool(borrower_api and self.path in ('/borrower/workspace','/borrower/profile')))
            if self.command=='GET':
                review_detail = REVIEW_DETAIL.fullmatch(self.path)
                if report_path:
                    filters = parse_qs(urlsplit(self.target).query, keep_blank_values=True,
                                       strict_parsing=True, max_num_fields=10)
                    self.reply(200, report_reader(self.db, self.path, self.headers.get_all('X-Acting-Role') or (), filters))
                elif self.path == '/lending-form' and lending_forms:
                    query = parse_qs(urlsplit(self.target).query, keep_blank_values=True)
                    if set(query) != {'form'} or len(query['form']) != 1:
                        raise ValueError('Expected a single form code')
                    form = query['form'][0]
                    if not re.fullmatch(r'[A-Za-z]{1,16}', form):
                        raise ValueError('Invalid form code')
                    self.reply(200, self.form_fields(form))
                elif self.path == NOTES_READ and oversight:
                    from oversight_notes import read
                    filters = parse_qs(urlsplit(self.target).query, keep_blank_values=True)
                    self.reply(200, read(self.db, filters))
                elif self.path == DELINQUENCY_ACCESS and delinquency:
                    self.db.query(f"START TRANSACTION; CALL sp_require_permission({literal(self.db.actor)},"
                                  "NULL,'loan.evaluate',NULL,@scope); COMMIT;")
                    self.reply(200, {'canEvaluate': True})
                elif self.path == AUDIT_ATTEMPT and audit_reader:
                    from audit_trail import read_attempt
                    filters = parse_qs(urlsplit(self.target).query, keep_blank_values=True,
                                       strict_parsing=True, max_num_fields=1)
                    self.reply(200, read_attempt(self.db, filters, telemetry))
                elif self.path == '/history' and history_reader:
                    filters = parse_qs(urlsplit(self.target).query, keep_blank_values=True,
                                       strict_parsing=True, max_num_fields=7)
                    self.reply(200, history_reader(self.db, filters))
                elif self.path == AUDIT_SEARCH and audit_reader:
                    filters = parse_qs(urlsplit(self.target).query, keep_blank_values=True)
                    self.reply(200, audit_reader(self.db, filters))
                elif loan_api:
                    filters = parse_qs(urlsplit(self.target).query, keep_blank_values=True)
                    self.reply(200, loan_reader(self.db, int(loan_detail[1]) if loan_detail else None, filters))
                elif marketplace_reader and self.path in MARKETPLACE_PATHS:
                    filters = parse_qs(urlsplit(self.target).query, keep_blank_values=True)
                    self.reply(200, marketplace_reader(self.db.actor, self.path == '/lender/contributions', filters))
                elif review_reader and self.path == '/admin/review/cancellation':
                    from borrower_intake import unsigned
                    query = parse_qs(urlsplit(self.target).query, keep_blank_values=True,
                                     strict_parsing=True, max_num_fields=1)
                    if query.keys() - {'requestID'}:
                        raise ValueError('Expected an optional request ID')
                    raw, = query.get('requestID', [None])
                    request_id = unsigned(raw, 1) if raw is not None else None
                    results, *fields = self.db.delegated('cancel_request_detail', request_id,
                                                        service='CREDIT_', result_sets=True)
                    if not results:
                        raise ActionError('UNKNOWN_TARGET', 404)
                    result, = results
                    if request_id is None:
                        self.reply(200, {'canLookup':result['CanLookup'] == '1'})
                    else:
                        from lending_forms import form_fields
                        deadline = result['FundingDeadlineAt']
                        self.reply(200, {**result, 'CanCancel':result['CanCancel'] == '1',
                                         'PendingCount':int(result['PendingCount']),
                                         'fields':form_fields(fields[0], [])['cancel'],
                                         'FundingDeadlineAt':utc(datetime.fromisoformat(deadline)) if deadline else None})
                elif review_reader and (self.path == REVIEW_QUEUE_PATH or review_detail):
                    filters = parse_qs(urlsplit(self.target).query, keep_blank_values=True)
                    request_id = int(review_detail[1]) if review_detail else None
                    self.reply(200, review_reader(self.db.actor, request_id, filters))
                elif borrower_api and self.path == '/borrower/workspace':
                    self.borrower('workspace')
                elif self.path=='/session': self.reply(200,{'csrf':row['csrf'],'user_id':row['user']})
                elif self.path=='/matrix': self.reply(200,self.db.matrix())
                elif self.path=='/role-assets':
                    filters = parse_qs(urlsplit(self.target).query, keep_blank_values=True)
                    role, = filters.get('role', [None])
                    if filters.keys() - {'role'} or (role is not None and
                            not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,15}', role)):
                        raise ValueError('Invalid role filter')
                    self.reply(200, self.db.delegated('role_assets', role))
                elif self.path=='/workflow': self.reply(200,self.db.workflow())
                elif self.path in ('/monitoring','/metrics','/trace'):
                    self.db.matrix() # Requires live permission.manage, not merely a session.
                    if self.path=='/metrics':
                        self.reply(200,telemetry.prometheus(),'text/plain; version=0.0.4; charset=utf-8')
                    elif self.path=='/trace':
                        context=parse_qs(urlsplit(self.target).query).get('context',[''])[0]
                        if not re.fullmatch('[0-9a-f]{32}',context): raise ActionError('INVALID_INPUT',400)
                        self.reply(200,telemetry.trace(context))
                    else:
                        snapshot=telemetry.snapshot()
                        with sessions.lock: snapshot['active_sessions']=sum(1 for s in sessions.rows.values() if sessions.clock()-s['seen']<sessions.idle and sessions.clock()-s['created']<sessions.absolute)
                        self.reply(200,snapshot)
                else: raise ActionError('INVALID_INPUT',404)
                return
            import hmac
            if not hmac.compare_digest(self.headers.get('X-CSRF-Token',''),row['csrf']):
                raise ActionError('INVALID_INPUT',403)
            if borrower_request:
                self.borrower(borrower_request[2], borrower_request)
                return
            if borrower_api and self.path in ('/borrower/profile', '/borrower/requests'):
                self.borrower('profile' if self.path.endswith('/profile') else 'create')
                return
            if self.path in DASHBOARD_POST_PATHS:
                self.dashboard(token, row)
                return
            if self.path=='/logout':
                sessions.revoke(token)
                self.reply(200,{},cookie='session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'); return
            credit = CREDIT_PATH.fullmatch(self.path)
            if credit:
                self.post_credit(int(credit[1]), credit[2])
                return
            if self.path == NOTES_APPEND and oversight:
                self.append_note()
                return
            evaluation = DELINQUENCY_ACTION.fullmatch(self.path) if delinquency else None
            if evaluation:
                self.evaluate_delinquency(evaluation[1])
                return
            if self.path == '/repayments':
                self.post_repayment()
                return
            if self.path not in ('/role','/permission','/membership','/workflow'): raise ActionError('INVALID_INPUT',404)
            data = self.body()
            if lending_forms and self.path != '/workflow':
                from lending_forms import validate
                form = {key: ('' if value is None else str(value) if type(value) is int else value)
                        for key, value in data.items()}
                validate(self.form_fields(self.path[1:]), form)
            result = self.db.action(self.path, data)
            if self.path in ('/role', '/permission'):
                # These procedures always insert an audit event before commit.
                telemetry.audit_recovered(self.db.trace_id)
            self.reply(200, result)

        def dispatch(self):
            start,started_at,context = time.monotonic(),time.time(),secrets.token_hex(16)
            self.target=self.path
            self.path=urlsplit(self.path).path
            span=secrets.token_hex(8)
            self.db = Database(context=context,telemetry=telemetry,parent_span=span)
            telemetry.gauge('http_requests_in_progress',delta=1)
            telemetry.count('http_requests_total')
            operation = self.path if self.path in DASHBOARD_POST_PATHS or self.path in ('/','/dashboard','/login','/logout','/session','/matrix','/role-assets','/monitoring','/metrics','/trace','/role','/permission','/membership','/workflow','/repayments','/healthz','/internal/v1/reporting-snapshot') else '/unknown'
            credit = CREDIT_PATH.fullmatch(self.path)
            if credit:
                operation = '/requests/' + credit[2]
            if oversight and self.path in (NOTES_PAGE, NOTES_READ, NOTES_APPEND):
                operation = self.path
            if delinquency and self.path in (DELINQUENCY_PAGE,DELINQUENCY_ACCESS):
                operation = self.path
            elif delinquency and DELINQUENCY_ACTION.fullmatch(self.path):
                operation = '/admin/loans/evaluate'
            if audit_reader and self.path in (AUDIT_PAGE, AUDIT_SEARCH, AUDIT_ATTEMPT, '/history'):
                operation = self.path
            if loan_reader and self.path in ('/borrower/repayment', BORROWER_LOAN_LIST):
                operation = self.path
            elif loan_reader and BORROWER_LOAN_DETAIL.fullmatch(self.path):
                operation = BORROWER_LOAN_LIST
            if marketplace_reader and (self.path == '/marketplace' or self.path in MARKETPLACE_PATHS):
                operation = self.path
            if report_reader and self.command == 'GET':
                from operational_reports import route
                operation = route(self.path) or operation
            if review_reader and self.path in ('/review-queue', REVIEW_QUEUE_PATH, '/admin/review/cancellation'):
                operation = self.path
            elif review_reader and REVIEW_DETAIL.fullmatch(self.path):
                operation = '/admin/review/requests'
            borrower_request = BORROWER_REQUEST.fullmatch(self.path)
            if borrower_handler and (self.path in BORROWER_PATHS or self.path == '/borrower'):
                operation = self.path
            if borrower_handler and borrower_request:
                operation = '/borrower/requests/' + borrower_request[2]
            try:
                self.handle_action()
                telemetry.count('requests_success')
                outcome = getattr(self, 'response_outcome', 'success')
            except Exception as exc:
                error = exc if isinstance(exc, ActionError) else (
                    ActionError('INVALID_INPUT', 400) if isinstance(exc, (ValueError, KeyError, TypeError))
                    else ActionError('DB_ERROR', 503, uncertain=self.command == 'POST'))
                outcome = error.code
                telemetry.count('database_failures' if error.status >= 500 else 'denials')
                try:
                    self.db.failure(operation, error)
                    telemetry.audit_recovered(context)
                except Exception:
                    error.retryable = False
                    telemetry.audit_unavailable(context)
                    telemetry.fallback({
                        'time': time.time(), 'context_id': context, 'attempt_context_id': self.db.context,
                        'action': operation, 'actor_id': self.db.actor, 'reason': error.code,
                        'outcome': 'Failed' if error.status >= 500 else 'Denied',
                    })
                self.response_outcome, self.caller_action = error.caller_outcome()
                self.reply(error.status, {**error.details, 'error': {
                    'code': error.code, 'context_id': context, 'attempt_context_id': self.db.context,
                    'attempts': self.db.attempts, 'retryable': error.retryable,
                    'outcome_uncertain': error.uncertain, 'category': self.response_outcome,
                    'caller_action': self.caller_action,
                }})
            finally:
                elapsed=time.monotonic()-start
                telemetry.gauge('http_requests_in_progress',delta=-1)
                telemetry.observe('http_request_duration_seconds',elapsed)
                telemetry.log('request',context,span_id=span,parent_span_id=None,name=operation,action=operation,component='application',
                              start_time=started_at,end_time=time.time(),outcome=locals().get('outcome','interrupted'),
                              category=getattr(self, 'response_outcome', None),
                              caller_action=getattr(self, 'caller_action', None),
                              attempt_context_id=self.db.context, attempts=self.db.attempts, duration_ms=round(elapsed*1000,2))

        do_GET = dispatch
        do_POST = dispatch

    server = ConcurrentServer(('127.0.0.1',port),Handler)
    server.telemetry,server.sessions = telemetry,sessions
    server.stop_monitor=threading.Event()
    def monitor():
        while not server.stop_monitor.wait(1):
            with telemetry.lock: telemetry.evaluate()
    threading.Thread(target=monitor,daemon=True).start()
    return server


if __name__=='__main__':
    server = make_server()
    try: server.serve_forever()
    finally: server.server_close()
