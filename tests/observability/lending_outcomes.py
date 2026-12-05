"""Verify caller outcomes on authenticated Lending HTTP with disposable MySQL."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/services'))
from live import ODS, api, connect, install, login, process, rows, server, service_ports
from security import hash_password

PRIVATE = 'private-fixture-value'
AUDIT_ALERT = 'audit_database_unavailable'


def send(port, path, auth, data, status):
    with closing(HTTPConnection('127.0.0.1', port, timeout=25)) as connection:
        connection.request('POST', path, json.dumps(data), {**auth, 'Content-Type': 'application/json'})
        response = connection.getresponse()
        result = json.loads(response.read())
        assert response.status == status, (path, response.status, result)
        context = response.getheader('X-Correlation-ID')
        assert re.fullmatch('[a-f0-9]{32}', context), (context, result)
        return context, result, dict(response.getheaders())


def rejected(response, code, category, action, attempts=1):
    context, result, headers = response
    error = result['error']
    assert (error['code'], error['context_id'], error['category'], error['caller_action']) == (
        code, context, category, action), error
    assert headers['X-Outcome'] == category and headers['X-Caller-Action'] == action
    assert error['attempts'] == int(headers['X-Attempt-Count']) == attempts
    assert error['retryable'] == (category == 'retryable')
    assert error['outcome_uncertain'] is False
    return error['attempt_context_id']


def events(logdir, filename):
    path = logdir / filename
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def wait_for(check):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.03)
    raise AssertionError('Expected evidence was not written')


def audit(root, context):
    return rows(root, """SELECT EventType,Outcome,ReasonCode,ActorUserID FROM AuditEvent
                        WHERE ContextID=UNHEX(%s) ORDER BY AuditEventID""", (context,))


def payment_counts(root):
    return tuple(rows(root, f'SELECT COUNT(*) FROM {table}')[0][0] for table in (
        'OperationReceipt', 'Repayment', 'RepaymentAllocation', 'RepaymentHistory',
        'RepaymentAllocationHistory', 'LoanHistory', 'AuditChange', 'QuarterlyChange'))


def configure_fixtures(directory, mysql, root):
    install(directory, mysql, root)
    for account in ('borrower_gateway', 'assessment_worker'):
        rows(root, f"CREATE USER '{account}'@'localhost'")
    grants = directory / 'intake-grants.sql'
    grants.write_text((ROOT / 'database/borrower_intake_grants.sql').read_text().replace(
        'micro_lending_midterm_demo', ODS))
    mysql(grants, ODS)
    keyring = directory / 'keys.json'
    keyring.write_text(json.dumps({'current': 'fixture', 'keys': {
        'fixture': base64.b64encode(secrets.token_bytes(32)).decode(),
    }}))
    keyring.chmod(0o600)
    password = hash_password('Fictional test password')
    for user_id, role in ((70, 'Borrower'), (71, 'Administrator')):
        name = 'outcomes-' + role.lower()
        rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
                     VALUES (%s,%s,%s,%s,X'01',%s)""", (user_id, name, name, name, password))
        rows(root, 'INSERT INTO UserRole(UserID,RoleCode) VALUES (%s,%s)', (user_id, role))
    return keyring


def warning_case(root, port):
    auth = login(port, 'outcomes-borrower')
    api(port, '/borrower/profile', 'POST', {'monthlyIncome': '200.00', 'externalObligations': '0.00',
                                          'expectedVersion': None}, auth)
    draft = api(port, '/borrower/requests', 'POST',
                {'purpose': PRIVATE, 'principal': '600', 'installmentCount': '3'}, auth, status=201)
    request_id = int(draft['RequestID'])
    rows(root, f"""CREATE TRIGGER test_abort_assessment BEFORE UPDATE ON RequestEvaluation FOR EACH ROW
                   BEGIN IF NEW.RequestID={request_id} AND NEW.CompletedAt IS NOT NULL THEN
                     SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='{PRIVATE}'; END IF; END""")
    route = f'/borrower/requests/{request_id}/submit'
    context, result, headers = send(port, route, auth, {'expectedVersion': draft['RowVersion']}, 202)
    assert headers['X-Outcome'] == 'committed_warning'
    assert headers['X-Caller-Action'] == 'resume_assessment'
    assert result['warning'] == {'code': 'ASSESSMENT_PENDING', 'category': 'committed_warning',
                                 'context_id': context, 'caller_action': 'resume_assessment'}
    assert audit(root, context) == (('RequestSubmitted', 'Success', None, 70),)
    assert rows(root, """SELECT q.RequestState, e.CompletedAt FROM LoanRequest q
                        JOIN RequestEvaluation e USING(RequestID) WHERE q.RequestID=%s""",
                (request_id,)) == (('Submitted', None),)
    rows(root, 'DROP TRIGGER test_abort_assessment')
    completed = api(port, route, 'POST', {'expectedVersion': result['RowVersion']}, auth)
    assert completed['CompletedAt'] and completed['RequestState'] == 'PendingReview'
    assert audit(root, context) == (('RequestSubmitted', 'Success', None, 70),
                                    ('AssessmentCompleted', 'Success', None, None))
    print(f'PASS committed 202 warning and resumed assessment under submission {context}', flush=True)
    return context, auth


def repayment_cases(root, sock, port, logdir, borrower, outsider):
    def pay(reference, amount='1.00', target=401):
        return {'loan_id': target, 'amount': amount, 'reference': reference}

    validation = rejected(send(port, '/borrower/requests', outsider, {
        'purpose': '', 'principal': '600', 'installmentCount': '3',
    }, 422), 'INVALID_FIELD', 'validation', 'correct_input')
    forbidden = rejected(send(port, '/role', outsider, {
        'code': 'MethodCheck', 'category': 'Borrower', 'description': PRIVATE, 'active': True, 'version': None,
    }, 403), 'ROLE_REQUIRED', 'forbidden', 'check_access')
    for target, private_reason in ((401, 'OWNER_REQUIRED'), (9999, 'UNKNOWN_TARGET')):
        hidden = rejected(send(port, '/repayments', outsider, pay(PRIVATE, target=target), 404),
                          'LOAN_UNAVAILABLE', 'not_found', 'check_target')
        assert audit(root, hidden) == (('AttemptRejected', 'Denied', private_reason, 70),)
    assert audit(root, validation) == (('AttemptRejected', 'Denied', 'INVALID_INPUT', 70),)
    assert audit(root, forbidden) == (('AttemptRejected', 'Denied', 'ROLE_REQUIRED', 70),)
    before = payment_counts(root)
    with closing(connect(sock, db=ODS)) as lock, ThreadPoolExecutor(1) as worker:
        rows(lock, 'START TRANSACTION')
        rows(lock, "SELECT RoleCode FROM `Role` WHERE RoleCode='Administrator' FOR UPDATE")
        pending = worker.submit(send, port, '/repayments', borrower, pay(PRIVATE), 201)
        try:
            retry = wait_for(lambda: next((event for event in events(logdir, 'operations.jsonl')
                                           if event['kind'] == 'retry'), None))
        finally:
            lock.rollback()
        context, receipt, headers = pending.result()
    assert payment_counts(root)[:5] == tuple(n + 1 for n in before[:5])
    assert retry['trace_id'] == context and retry['attempt'] == int(headers['X-Attempt-Count']) == 2
    success = retry['attempt_context_id']
    assert audit(root, retry['failed_attempt_context_id']) == (
        ('TransactionFailed', 'Failed', 'DB_LOCK_TIMEOUT', 1),)
    assert [event[0] for event in audit(root, success)].count('RepaymentPosted') == 1
    assert api(port, '/repayments', 'POST', pay(PRIVATE), borrower, status=201) == receipt
    assert payment_counts(root)[:5] == tuple(n + 1 for n in before[:5])
    conflict = rejected(send(port, '/repayments', borrower, pay(PRIVATE, '2.00'), 409),
                        'OPERATION_REFERENCE_CONFLICT', 'conflict', 'refresh_and_review')
    assert audit(root, conflict) == (('AttemptRejected', 'Denied', 'OPERATION_CONFLICT', 1),)
    before = payment_counts(root)
    with closing(connect(sock, db=ODS)) as lock:
        rows(lock, 'START TRANSACTION')
        rows(lock, "SELECT RoleCode FROM `Role` WHERE RoleCode='Administrator' FOR UPDATE")
        exhausted = send(port, '/repayments', borrower, pay('exhausted'), 503)
        lock.rollback()
    final_attempt = rejected(exhausted, 'DB_LOCK_TIMEOUT', 'retryable', 'retry_once', attempts=3)
    attempt_rows = [event for event in events(logdir, 'operations.jsonl')
                    if event['kind'] == 'retry' and event['trace_id'] == exhausted[0]]
    assert [event['attempt'] for event in attempt_rows] == [2, 3]
    for attempt in [event['failed_attempt_context_id'] for event in attempt_rows] + [final_attempt]:
        assert audit(root, attempt) == (('TransactionFailed', 'Failed', 'DB_LOCK_TIMEOUT', 1),)
    assert payment_counts(root) == before
    print(f'PASS stable 422/403/404/409, masked scope, successful retry {context} and three-attempt cap {exhausted[0]}',
          flush=True)
    return pay, before, forbidden


def exercise(directory, sock, root, keyring):
    port, *_ = service_ports()
    logdir = directory / 'telemetry'
    env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
               MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], MYSQL_LOGIN_PATH='cs437-isolated-no-login-path',
               LENDING_MYSQL_USER='console_operator', LENDING_INTAKE_KEYRING=str(keyring),
               LENDING_INTAKE_MYSQL_USER='borrower_gateway', LENDING_ASSESSMENT_MYSQL_USER='assessment_worker',
               ENTITLEMENTS_LOG_DIR=str(logdir))
    with process(directory, 'lending', port, 'app/lending_service.py', env):
        borrower = login(port, 'borrower')
        admin = login(port, 'outcomes-administrator')
        warning, outsider = warning_case(root, port)
        pay, before, forbidden = repayment_cases(root, sock, port, logdir, borrower, outsider)
        loan_before = rows(root, 'SELECT * FROM Loan WHERE LoanID=401')
        rows(root, f"""CREATE TRIGGER test_rollback AFTER INSERT ON RepaymentAllocation FOR EACH ROW
                      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='audit failure {PRIVATE}'""")
        rolled_back = rejected(send(port, '/repayments', borrower, pay('rolled-back'), 503),
                               'INTEGRITY_FAILURE', 'critical', 'stop_and_contact_support')
        assert payment_counts(root) == before
        assert rows(root, 'SELECT * FROM Loan WHERE LoanID=401') == loan_before
        assert audit(root, rolled_back) == (('TransactionFailed', 'Failed', 'INTEGRITY_FAILURE', 1),)
        rows(root, 'DROP TRIGGER test_rollback')
        rows(root, f"""CREATE TRIGGER test_audit_outage BEFORE INSERT ON AuditEvent FOR EACH ROW
                       SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='{PRIVATE}'""")
        outage = rejected(send(port, '/repayments', borrower, pay('outage'), 503),
                          'INTEGRITY_FAILURE', 'critical', 'stop_and_contact_support')
        assert payment_counts(root) == before and audit(root, outage) == ()
        firing = next(event for event in events(logdir, 'alerts.jsonl') if event['alert'] == AUDIT_ALERT)
        assert (firing['state'], firing['context_id']) == ('firing', outage)
        fallback = events(logdir, 'audit-fallback.jsonl')[-1]
        assert isinstance(fallback.pop('time'), (int, float))
        assert fallback == {
            'context_id': outage, 'attempt_context_id': outage, 'action': '/repayments',
            'actor_id': 1, 'outcome': 'Failed', 'reason': 'INTEGRITY_FAILURE',
        }
        credentials = {value for auth in (borrower, admin, outsider) for value in auth.values()}
        credentials.update(auth['Cookie'].split('=', 1)[1] for auth in (borrower, admin, outsider))
        print(f'PASS post-write rollback with durable failure {rolled_back} and audit outage {outage}', flush=True)

    # Restart the actual HTTP service while the audit path is still broken.
    with process(directory, 'lending', port, 'app/lending_service.py', env):
        admin = login(port, 'outcomes-administrator')
        assert audit(root, rolled_back) == (('TransactionFailed', 'Failed', 'INTEGRITY_FAILURE', 1),)
        assert audit(root, forbidden) == (('AttemptRejected', 'Denied', 'ROLE_REQUIRED', 70),)
        def lookup(context, auth, status=200):
            return api(port, '/audit-trail/attempt?context=' + context, headers=auth, status=status)

        failure, = lookup(rolled_back, admin)['items']
        assert failure['Outcome'] == 'Failed' and failure['ReasonCode'] == 'INTEGRITY_FAILURE'
        assert failure['ActorUserID'] == '1' and failure['ActionTarget'] == 'PostRepayment/401'
        assert failure['ContextID'] == rolled_back and failure['TechnicalAccount'] == 'repay_gateway@localhost'
        assert failure['EvidenceSource'] == 'MySQL' and failure['OccurredAt'].endswith('Z')
        hidden, = lookup(forbidden, admin)['items']
        assert hidden['Outcome'] == 'Denied' and hidden['ActorUserID'] == '70' and hidden['ActingRoleCode'] is None
        for evidence in (failure, hidden):
            assert set(evidence) == {'OccurredAt','Outcome','ReasonCode','ActorUserID','ActingRoleCode',
                                     'ActionTarget','ServiceActor','TechnicalAccount','ContextID','EvidenceSource'}
        assert lookup(warning, admin)['items'] == []
        local, = lookup(outage, admin)['items']
        assert (local['ContextID'], local['EvidenceSource'], local['ActorUserID'], local['TechnicalAccount']) == (
            outage, 'Lending fallback', 1, None)
        assert local['ActionTarget'] == '/repayments' and local['Outcome'] == 'Failed'
        assert audit(root, outage) == () and payment_counts(root) == before
        assert rows(root, 'SELECT * FROM Loan WHERE LoanID=401') == loan_before
        borrower = login(port, 'borrower')
        api(port, '/repayments', 'POST', pay(PRIVATE), borrower, status=201)
        assert payment_counts(root) == before
        assert AUDIT_ALERT in api(port, '/monitoring', headers=admin)['active_alerts']
        assert any(event['context_id'] == outage for event in events(logdir, 'audit-fallback.jsonl'))
        rows(root, 'DROP TRIGGER test_audit_outage')
        recovered, _, _ = send(port, '/role', admin, {
            'code': 'RecoveryCheck', 'category': 'Borrower', 'description': PRIVATE,
            'active': True, 'version': None,
        }, 200)
        assert audit(root, recovered) == (('RoleConfigured', 'Success', None, 71),)
        assert AUDIT_ALERT not in api(port, '/monitoring', headers=admin)['active_alerts']
        resolved = [event for event in events(logdir, 'alerts.jsonl') if event['alert'] == AUDIT_ALERT][-1]
        assert (resolved['state'], resolved['context_id'], resolved['recovery_context_id']) == (
            'resolved', outage, recovered)
        assert lookup(rolled_back, {}, 401)['error']['code'] == 'NOT_AUTHENTICATED'
        assert lookup(rolled_back, login(port, 'borrower'), 403)['error']['code'] == 'ROLE_REQUIRED'
        auditor = login(port, 'auditor')
        assert lookup(rolled_back, auditor) == lookup(rolled_back, admin)
        assert lookup(outage, auditor)['items'] == [local]
        def audit_assets(role):
            return {(entry['PermissionCode'],entry['ScopeCode']) for entry in
                    api(port, '/role-assets?role='+role, headers=admin) if entry['Asset']=='AuditEvent'}

        assert audit_assets('Borrower') == set()
        assert audit_assets('Auditor') == {('request.read','ALL'),('loan.read','ALL')}
        version = rows(root, "SELECT RowVersion FROM `Role` WHERE RoleCode='Auditor'")[0][0]
        api(port, '/permission', 'POST', {'role':'Auditor','permission':'loan.read','scope':None,
                                          'version':version}, admin)
        assert audit_assets('Auditor') == set()
        assert lookup(outage, auditor, 403)['error']['code'] == 'ROLE_REQUIRED'
        assert lookup(rolled_back, auditor, 403)['error']['code'] == 'ROLE_REQUIRED'
        print('PASS protected MySQL and fallback attempt lookup after restart, source attribution, denial and revocation')
        trace = api(port, '/trace?context=' + outage, headers=admin)
        assert any(event['kind'] == 'request' and event['category'] == 'critical' for event in trace)
        assert any(event['kind'] == 'audit_recovered' and event['recovery_context_id'] == recovered for event in trace)
        trace = api(port, '/trace?context=' + warning, headers=admin)
        assert any(event['kind'] == 'warning' and event['code'] == 'ASSESSMENT_PENDING' for event in trace)
        api(port, '/repayments', 'POST', pay('outage'), borrower, status=201)
        assert payment_counts(root)[:5] == tuple(n + 1 for n in before[:5])
        assert stat.S_IMODE(logdir.stat().st_mode) == 0o700
        for path in logdir.glob('*.jsonl'):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            evidence = path.read_text()
            for sensitive in credentials | {PRIVATE, 'Fictional test password', 'SELECT ', 'MESSAGE_TEXT'}:
                assert sensitive not in evidence, (path.name, 'sensitive value logged')
        print(f'PASS restart, protected evidence, and same-outage resolution {outage} by {recovered}', flush=True)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='lending-outcomes-', dir='/tmp') as tmp:
        directory = Path(tmp)
        with server(directory) as (sock, mysql), closing(connect(sock)) as root:
            keyring = configure_fixtures(directory, mysql, root)
            exercise(directory, sock, root, keyring)
