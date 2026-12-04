"""Run the lender marketplace in Chrome with disposable Lending and MySQL."""
import base64
from contextlib import closing
from decimal import Decimal
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/services'))
from live import ODS, api, connect, denied, install, login, process, rows, server, service_ports
from security import hash_password


def verify_eligibility(port, root, sock):
    borrower = login(port, 'market-other')
    admin = login(port, 'market-admin')
    lender = login(port, 'lender1')

    def listed(filters=''):
        return {row['RequestID'] for row in api(port, '/fundable-requests' + filters, headers=lender)['items']}

    def draft(principal):
        return api(port, '/borrower/requests', 'POST',
                   {'purpose':'Eligibility fixture','principal':principal,'installmentCount':'3'}, borrower, status=201)

    def submit(request, expected=200):
        return api(port, f"/borrower/requests/{request['RequestID']}/submit", 'POST',
                   {'expectedVersion':request['RowVersion']}, borrower, status=expected)

    def approve(request):
        api(port, f"/requests/{request['RequestID']}/review", 'POST',
            {'decision':'Approve','reason':'Eligibility fixture','expectedVersion':request['RowVersion']}, admin)
        return request['RequestID']

    api(port, '/borrower/profile', 'POST',
        {'monthlyIncome':'350.00','externalObligations':'0.00','expectedVersion':None}, borrower)
    target = approve(submit(draft('600')))
    assert listed('?minPrincipal=600') == {target}
    assert rows(root, "SELECT COUNT(*) FROM RequestEvaluation WHERE RequestID=%s AND EvaluationKind='Funding'",
                (target,)) == ((0,),)

    competing = draft('600')
    rows(root, f"""CREATE TRIGGER test_hold_assessment BEFORE UPDATE ON RequestEvaluation FOR EACH ROW
        BEGIN IF NEW.RequestID={int(competing['RequestID'])} AND NEW.CompletedAt IS NOT NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Test pause'; END IF; END""")
    held = submit(competing, expected=202)
    rows(root, 'DROP TRIGGER test_hold_assessment')
    assert held['RequestState'] == 'Submitted'
    assert listed('?minPrincipal=600') == set()
    api(port, f"/requests/{held['RequestID']}/cancel", 'POST',
        {'reason':'Remove competing fixture','expectedVersion':int(held['RowVersion'])}, borrower)
    assert listed('?minPrincipal=600') == {target}

    ((as_of,),) = rows(root, 'SELECT UTC_TIMESTAMP(6)')
    with closing(connect(sock, 'credit_gateway', ODS)) as reader, reader.cursor() as cursor:
        cursor.execute('SET @ml_signed_in_user=301')
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')

        def candidate_ids():
            cursor.execute('CALL sp_marketplace_candidates(%s,600,NULL,NULL,NULL,NULL)', (as_of,))
            cursor.nextset()
            identifiers = {row[0] for row in cursor.fetchall()}
            while cursor.nextset():
                pass
            return identifiers

        assert candidate_ids() == {target}
        rows(root, 'SET SESSION innodb_lock_wait_timeout=2')
        rows(root, "UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=72")
        assert candidate_ids() == {target}
    assert listed('?minPrincipal=600') == set()
    rows(root, "UPDATE `User` SET AccountStatus='Active' WHERE UserID=72")
    api(port, '/workflow', 'POST', {'action':'CommitFunding','state':'OpenFunding','enabled':False,'version':0}, admin)
    assert listed() == set()
    api(port, '/workflow', 'POST', {'action':'CommitFunding','state':'OpenFunding','enabled':True,'version':1}, admin)
    assert listed('?minPrincipal=600') == {target}

    overdue_request = approve(submit(draft('100')))
    rows(root, "UPDATE LoanRequest SET RequestState='Funded' WHERE RequestID=%s", (overdue_request,))
    rows(root, "INSERT INTO Loan (RequestID,ActivatedAt,LastEvaluatedAt) VALUES (%s,'2020-01-01','2020-01-01')",
         (overdue_request,))
    ((loan,),) = rows(root, 'SELECT LoanID FROM Loan WHERE RequestID=%s', (overdue_request,))
    rows(root, "INSERT INTO Installment VALUES (%s,1,'2020-02-01',33.33),(%s,2,'2020-03-01',33.33),"
               "(%s,3,'2020-04-01',33.34)", (loan,)*3)
    assert rows(root, 'SELECT ObservedCondition FROM Loan WHERE LoanID=%s', (loan,)) == (('Current',),)
    assert listed('?minPrincipal=600') == set()
    rows(root, "UPDATE LoanRequest SET FundingDeadlineAt=UTC_TIMESTAMP(6) WHERE RequestID=%s", (target,))
    expired = api(port, f'/requests/{target}/contributions', 'POST', {'amount':'1.00'},
                  dict(lender, **{'Idempotency-Key':'expired-test'}), status=409)
    assert expired['error']['code'] == 'DEADLINE_REACHED'
    # Check the listing deadline independently on an otherwise eligible request.
    ((expired_request,),) = rows(root, "SELECT MIN(RequestID) FROM LoanRequest WHERE BorrowerID=70 AND RequestState='OpenFunding'")
    assert str(expired_request) in listed('?installmentCount=6')
    rows(root, 'UPDATE LoanRequest SET FundingDeadlineAt=UTC_TIMESTAMP(6) WHERE RequestID=%s', (expired_request,))
    assert str(expired_request) not in listed('?installmentCount=6')


def exercise(directory, sock, root):
    password = 'Fictional test password'
    hashed = hash_password(password)
    for user_id, login, roles in (
        (70, 'market-borrower', ('Borrower','Lender')), (72, 'market-other', ('Borrower',)),
        (74, 'market-admin', ('Administrator',)),
    ):
        rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
            VALUES (%s,%s,%s,%s,X'01',%s)""", (user_id, login, login, f'fictional-{user_id}', hashed))
        for role in roles:
            rows(root, 'INSERT INTO UserRole(UserID,RoleCode) VALUES (%s,%s)', (user_id, role))
    rows(root, 'UPDATE `User` SET PasswordHash=%s WHERE UserID IN (301,302)', (hashed,))
    ring = directory / 'keys.json'
    ring.write_text(json.dumps({'current':'test','keys':{'test':base64.b64encode(secrets.token_bytes(32)).decode()}}))
    ring.chmod(0o600)
    port, *_ = service_ports()
    env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
               MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
               MYSQL_LOGIN_PATH='cs437-isolated-no-login-path', LENDING_INTAKE_KEYRING=str(ring),
               LENDING_INTAKE_MYSQL_USER='borrower_gateway', LENDING_ASSESSMENT_MYSQL_USER='assessment_worker',
               LENDING_CREDIT_KEYRING=str(ring), LENDING_CREDIT_MYSQL_USER='credit_gateway',
               ENTITLEMENTS_LOG_DIR=str(directory / 'telemetry'))
    command = ['node', str(ROOT / 'tests/marketplace/browser.cjs'), str(port)]
    with process(directory, 'lending', port, 'app/lending_service.py', env):
        result = subprocess.run(command, cwd=ROOT, env=env, input=password + '\n', text=True,
                                stdout=subprocess.PIPE, check=True, timeout=180)
        verify_eligibility(port, root, sock)
    return json.loads(result.stdout)


def verify(root, result):
    request, loan = result['id'], result['loan']
    assert rows(root, """SELECT r.RequestState,l.LoanID FROM LoanRequest r JOIN Loan l USING(RequestID)
                         WHERE RequestID=%s""", (request,)) == (('Funded',int(loan)),)
    assert rows(root, """SELECT o.CallerUserID,f.Amount,f.CommitmentState
                        FROM FundingCommitment f JOIN OperationReceipt o USING(OperationID)
                        WHERE f.RequestID=%s ORDER BY f.CommitmentID""", (request,)) == (
        (301,Decimal('350.00'),'Applied'), (301,Decimal('100.00'),'Applied'), (302,Decimal('150.00'),'Applied'))
    assert rows(root, """SELECT ScheduledPrincipal FROM Installment WHERE LoanID=%s
                        ORDER BY InstallmentNumber""", (loan,)) == ((Decimal('200.00'),),) * 3
    assert rows(root, """SELECT ActorUserID,TechnicalAccount FROM AuditEvent e
                         JOIN FundingCommitment f USING(OperationID)
                         WHERE f.RequestID=%s AND e.EventType='CommitmentAccepted'
                         ORDER BY f.CommitmentID""", (request,)) == ((301,'credit_gateway@localhost'),
                                        (301,'credit_gateway@localhost'),(302,'credit_gateway@localhost'))
    assert rows(root, """SELECT InitiatingUserID,TechnicalAccount FROM AuditEvent
                         WHERE SubjectType='Loan' AND SubjectKey=%s AND EventType='LoanActivated'""",
                         (loan,)) == ((302,'credit_gateway@localhost'),)


def main():
    with tempfile.TemporaryDirectory(prefix='marketplace-browser-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock, mysql), closing(connect(sock)) as root:
            install(directory, mysql, root)
            for account in ('borrower_gateway', 'assessment_worker', 'credit_gateway'):
                rows(root, f"CREATE USER '{account}'@'localhost'")
            for filename in ('borrower_intake_grants.sql', 'credit_workflow_grants.sql',
                             'review_queue_grants.sql', 'lender_marketplace_grants.sql'):
                grants = directory / filename
                grants.write_text((ROOT / 'database' / filename).read_text()
                                  .replace('micro_lending_midterm_demo', ODS)
                                  .replace("'console_operator'", "'credit_gateway'"))
                mysql(grants, ODS)
            rows(root, f"GRANT EXECUTE ON PROCEDURE {ODS}.sp_cancel_request TO 'console_operator'@'localhost'")
            with closing(connect(sock, 'credit_gateway', ODS)) as gateway:
                denied(gateway, 'SELECT SubmittedIncomeCipher FROM LoanRequest')
                denied(gateway, 'SELECT CallerUserID FROM OperationReceipt')
            verify(root, exercise(directory, sock, root))
    print('PASS marketplace filters, eligibility workflow, bounded paging, safe retry, scoped history and browser activation')


if __name__ == '__main__':
    main()
