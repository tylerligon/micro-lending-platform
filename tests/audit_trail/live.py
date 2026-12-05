"""Query attributable temporal changes in Chrome against disposable MySQL and Lending."""
import base64
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/services'))
from live import ODS, api, connect, denied, install, login, process, rows, server, service_ports
from security import hash_password


def fixtures(port, root):
    borrower = login(port, 'audit-owner')
    admin = login(port, 'audit-admin')
    lender = login(port, 'lender1')
    api(port, '/borrower/profile', 'POST',
        {'monthlyIncome':'1500.00','externalObligations':'0.00','expectedVersion':None}, borrower)

    def draft(title):
        return api(port, '/borrower/requests', 'POST',
                   {'purpose':title,'principal':'600','installmentCount':'3'}, borrower, status=201)

    def submit(row):
        return api(port, f"/borrower/requests/{row['RequestID']}/submit", 'POST',
                   {'expectedVersion':row['RowVersion']}, borrower)

    def review(row, decision, reason):
        return api(port, f"/requests/{row['RequestID']}/review", 'POST',
                   {'decision':decision,'reason':reason,'expectedVersion':row['RowVersion']}, admin)

    target = draft('Original equipment purpose')
    request_id = target['RequestID']
    edited = api(port, f'/borrower/requests/{request_id}/edit', 'POST',
                 {'expectedVersion':'0','purpose':'<b>Fictional repairs</b>','principal':'600','installmentCount':'3'}, borrower)
    stale = api(port,f'/borrower/requests/{request_id}/edit','POST',
                {'expectedVersion':'0','purpose':'Stale edit','principal':'600','installmentCount':'3'},
                borrower,status=409)
    review(submit(edited), 'Approve', 'Eligible for audit test.')
    funded = api(port, f'/requests/{request_id}/contributions', 'POST',
                 {'amount':'600'}, dict(lender, **{'Idempotency-Key':'audit-funding'}), status=201)
    loan = funded['loanID']
    api(port, '/repayments', 'POST', {'loan_id':loan,'amount':'250','reference':'audit-repayment'}, borrower, status=201)
    rejected = submit(draft('Fictional manual review'))
    reason = 'Fictional internal review explanation.'
    review(rejected, 'Reject', reason)
    rejected_id = rejected['RequestID']
    # A privileged fictional test correction isolates a value-to-NULL transition.
    fix = draft('Fixture for nullable attribute\x01\ufffe')
    rows(root, "UPDATE LoanRequest SET TerminalReason='Fictional marker' WHERE RequestID=%s", (fix['RequestID'],))
    rows(root, 'UPDATE LoanRequest SET TerminalReason=NULL WHERE RequestID=%s', (fix['RequestID'],))

    def instant(query, args):
        ((value,),) = rows(root, query, args)
        return value.isoformat(timespec='microseconds') + 'Z'

    edit_at = instant('SELECT ValidFrom FROM LoanRequestHistory WHERE RequestID=%s AND RowVersion=1', (request_id,))
    rejected_at = instant("SELECT ValidFrom FROM LoanRequestHistory WHERE RequestID=%s AND RequestState='Rejected'",
                          (rejected_id,))
    assert rows(root, """SELECT CorrelationID FROM RepaymentHistory WHERE LoanID=%s AND RepaymentNumber=1""",
                (loan,))[0][0] == rows(root, """SELECT ContextID FROM AuditEvent
                 WHERE EventType='RepaymentPosted' AND SubjectKey=%s""", (loan + '/1',))[0][0]
    allocation_at = instant("""SELECT ValidFrom FROM RepaymentAllocationHistory
        WHERE LoanID=%s AND RepaymentNumber=1 AND InstallmentNumber=2""", (loan,))
    denied_payment = api(port, '/repayments', 'POST', {'loan_id': loan, 'amount':'9999.00',
                         'reference':'private-rejected-reference'}, borrower, status=400)
    rows(root, "INSERT INTO IndicatorValue VALUES ('AuditEventType','Manual-review','Manual review opened',280,1)")
    rows(root, "INSERT INTO IndicatorValue VALUES ('AuditOutcome','Needs-review','Pending review',50,1)")
    rows(root, """INSERT INTO AuditEvent
        (EventType,Outcome,ActorUserID,TechnicalAccount,SubjectType,SubjectKey,ContextID,ReasonCode)
        VALUES ('Manual-review','Needs-review',70,USER(),'Attempt',%s,UUID_TO_BIN(UUID()),'INVALID_INPUT')""",
         ('EditDraft/' + request_id,))
    outcome_id = str(rows(root, 'SELECT LAST_INSERT_ID()')[0][0])
    rows(root, """UPDATE IndicatorValue SET Label='Needs manual review'
        WHERE IndicatorCode='AuditOutcome' AND ValueCode='Needs-review'""")
    # Force a real page boundary using append-only notes on this financing cycle.
    for index in range(21):
        api(port, '/notes', 'POST', {'loanID':loan,'noteText':f'History page check {index}'},admin,status=201)
    return {'outcomeId':outcome_id, 'staleId':stale['error']['attempt_context_id'],'attemptId': denied_payment['error']['attempt_context_id'], 'requestId':request_id,'loanId':loan,'editAt':edit_at,'allocationAt':allocation_at,
            'rejectedId':rejected_id,'rejectedAt':rejected_at,'reason':reason,'nullableId':fix['RequestID']}


def exercise(directory, sock, root):
    password = 'Fictional test password'
    hashed = hash_password(password)
    for user_id, name, role in ((70,'audit-owner','Borrower'),(74,'audit-admin','Administrator')):
        rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
              VALUES (%s,%s,%s,%s,X'01',%s)""", (user_id,name,name,name,hashed))
        rows(root, 'INSERT INTO UserRole(UserID,RoleCode) VALUES (%s,%s)', (user_id,role))
    rows(root, 'UPDATE `User` SET PasswordHash=%s WHERE UserID=301', (hashed,))
    ring = directory / 'keys.json'
    ring.write_text(json.dumps({'current':'test','keys':{'test':base64.b64encode(secrets.token_bytes(32)).decode()}}))
    ring.chmod(0o600)
    port, *_ = service_ports()
    env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
               MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
               MYSQL_LOGIN_PATH='cs437-isolated-no-login-path', ENTITLEMENTS_LOG_DIR=str(directory/'telemetry'),
               LENDING_INTAKE_KEYRING=str(ring), LENDING_INTAKE_MYSQL_USER='borrower_gateway',
               LENDING_ASSESSMENT_MYSQL_USER='assessment_worker', LENDING_CREDIT_KEYRING=str(ring),
               LENDING_CREDIT_MYSQL_USER='credit_gateway')
    with process(directory, 'lending', port, 'app/lending_service.py', env):
        sample = {**fixtures(port,root),'password':password}
        subprocess.run(['node',str(ROOT / 'tests/audit_trail/browser.cjs'),str(port)], cwd=ROOT,
                       input=json.dumps(sample) + '\n',text=True,check=True,timeout=160)
    assert rows(root, """SELECT COUNT(*) FROM AuditEvent
        WHERE ActorUserID=5 AND Outcome='Denied' AND SubjectKey='/audit-trail/search'""")[0][0] >= 1


def main():
    with tempfile.TemporaryDirectory(prefix='audit-trail-browser-',dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock,mysql), closing(connect(sock)) as root:
            install(directory,mysql,root)
            for account in ('borrower_gateway','assessment_worker','credit_gateway'):
                rows(root, f"CREATE USER '{account}'@'localhost'")
            for filename in ('borrower_intake_grants.sql','credit_workflow_grants.sql'):
                grants = directory / filename
                grants.write_text((ROOT/'database'/filename).read_text().replace('micro_lending_midterm_demo',ODS)
                                  .replace("'console_operator'","'credit_gateway'"))
                mysql(grants,ODS)
            with closing(connect(sock,'console_operator',ODS)) as gateway:
                denied(gateway,'SELECT * FROM LoanRequestHistory')
                denied(gateway,'SELECT * FROM v_temporal_fields')
                denied(gateway,'UPDATE LoanRequestHistory SET TerminalReason=NULL')
            exercise(directory,sock,root)
            rows(root, """UPDATE IndicatorValue SET IsActive=0
                WHERE IndicatorCode='AuditEventType' AND ValueCode='Manual-review'""")
            try:
                rows(root, """INSERT INTO AuditEvent
                    (EventType,Outcome,TechnicalAccount,SubjectType,SubjectKey,ContextID)
                    VALUES ('Manual-review','Success',USER(),'Attempt','test',UUID_TO_BIN(UUID()))""")
            except pymysql.MySQLError as exc:
                assert exc.args == (1644, 'AuditEventType reference option unavailable'), exc
            else:
                raise AssertionError('Retired audit event type was accepted')
            assert rows(root, "SELECT COUNT(*) FROM AuditEvent WHERE EventType='Manual-review'") == ((1,),)
    print('PASS audit event membership reads reference data and retirement preserved history')
    print('PASS RQ-08 request/loan roots, live linked denial, filters, paging, report UI and role redaction')
    print('PASS Audit Trail browser search, bounded pages, roles, temporal redaction, as-of and revocation')


if __name__ == '__main__':
    main()
