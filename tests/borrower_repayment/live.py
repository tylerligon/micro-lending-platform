"""Exercise a browser repayment through Lending, Dashboard, and Reporting."""
import base64
from contextlib import ExitStack, closing
from datetime import datetime, timezone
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
from delegated_identity import DelegatedIdentity


def verify_repayment(root, loan_id):
    loan, = rows(root, 'SELECT LoanState, CompletedAt FROM Loan WHERE LoanID=%s', (loan_id,))
    assert loan[0] == 'Repaid' and loan[1]
    assert rows(root, """SELECT Amount FROM Repayment WHERE LoanID=%s ORDER BY RepaymentNumber""", (loan_id,)) == (
        (Decimal('250.00'),),(Decimal('150.00'),),(Decimal('200.00'),))
    assert rows(root, """SELECT RepaymentNumber,InstallmentNumber,AllocatedPrincipal
         FROM RepaymentAllocation WHERE LoanID=%s ORDER BY RepaymentNumber,InstallmentNumber""", (loan_id,)) == (
        (1,1,Decimal('200')), (1,2,Decimal('50')), (2,2,Decimal('150')), (3,3,Decimal('200')))
    assert rows(root, """SELECT ActorUserID,TechnicalAccount FROM AuditEvent WHERE EventType='RepaymentPosted'
         AND SubjectKey IN (CONCAT(%s,'/1'),CONCAT(%s,'/2'),CONCAT(%s,'/3'))""", (loan_id,)*3) == (
        (70,'repay_gateway@localhost'),)*3
    assert rows(root, """SELECT InitiatingUserID,OccurredAt FROM AuditEvent
         WHERE EventType='LoanCompleted' AND SubjectKey=%s""", (str(loan_id),)) == ((70,loan[1]),)
    assert rows(root, """SELECT VerifiedUserID,TechnicalAccount FROM RepaymentHistory
         WHERE LoanID=%s AND RepaymentNumber=1""", (loan_id,)) == ((70,'repay_gateway@localhost'),)


def browser_flow(directory, root, sock, lending, dashboard, reporting, auth):
    command = ['node', str(ROOT / 'tests/borrower_repayment/browser.cjs'), str(lending), str(dashboard)]
    with subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as browser:
        def send(text):
            browser.stdin.write(text + '\n')
            browser.stdin.flush()

        def phase(name):
            line = browser.stdout.readline().strip()
            assert line.startswith(name + ' '), (name,line)
            return line.split()[1]

        def publish():
            api(reporting, '/v1/loads', 'POST', headers=auth)
            return api(reporting, '/v1/quarters', headers=auth)['quarters']

        def cents(report):
            return sum(int(row['repaid_principal_cents']) for row in report)

        try:
            send('Fictional test password')
            loan_id = int(phase('activated'))
            before = publish()
            rows(root, "UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=70")
            send('repay')
            assert int(phase('partial')) == loan_id
            assert rows(root, """SELECT COUNT(*),SUM(Amount) FROM Repayment WHERE LoanID=%s""", (loan_id,)) == (
                (1,Decimal('250.00')),)
            partial = publish()
            assert cents(partial)-cents(before) == 25000
            assert publish() == partial
            with closing(connect(sock,'repayment_form_admin',ODS)) as maintenance:
                denied(maintenance, 'SELECT * FROM LendingFormField')
                key = bytes.fromhex(json.loads((directory / 'delegation-env.json').read_text())['LENDING_FORM_DELEGATION_KEY_HEX'])
                with maintenance.cursor() as cursor:
                    identity = DelegatedIdentity(maintenance, key, 74, secrets.token_hex(16))
                    identity.execute(cursor, 'set_repayment_amount_format', 'Administrator', 2, 1)
                    while cursor.nextset():
                        pass
            assert rows(root, "SELECT Revision,MinFractionDigits,ConfiguredBy,ActingRoleCode,TechnicalAccount "
                              "FROM LendingFormField ORDER BY Revision")[-1] == (
                2,2,74,'Administrator','repayment_form_admin@localhost')
            send('settle')
            assert int(phase('settled')) == loan_id
            verify_repayment(root, loan_id)
            settled = publish()
            assert cents(settled)-cents(before) == 60000
            assert publish() == settled
            print(f'PASS loan {loan_id}: signed owner 70, three payments and one completion; '
                  'Auditor matched first $250 in history and dashboard; monthly and quarterly '
                  'deltas +60000 cents, publication replay unchanged', flush=True)
            browser.stdin.close()
            assert browser.wait(timeout=35) == 0
        finally:
            if browser.poll() is None:
                browser.stdin.close()
                browser.kill()
                browser.wait(timeout=10)


def verify_history_and_permissions(lending, root):
    # Use the separate seeded loan after the browser-to-reporting reconciliation.
    borrower = login(lending, 'borrower')
    for index in range(10):
        api(lending, '/repayments', 'POST',
            {'loan_id':'401','amount':'0.01','reference':f'history-page-{index}'}, borrower, status=201)
    first = api(lending, '/borrower/loans/401', headers=borrower)
    assert [int(row['RepaymentNumber']) for row in first['repayments']] == list(range(11,1,-1))
    second = api(lending, '/borrower/loans/401?beforePayment=' + first['nextBeforePayment'], headers=borrower)
    assert [row['RepaymentNumber'] for row in second['repayments']] == ['1']
    assert second['nextBeforePayment'] is None
    assert api(lending, '/borrower/loans?actor=70', headers=borrower, status=400)['error']['code'] == 'INVALID_INPUT'
    rows(root, "DELETE FROM RolePermission WHERE RoleCode='Borrower' AND PermissionCode='repayment.post'")
    assert api(lending, '/borrower/loans/401', headers=borrower)['payment'] is None
    assert api(lending, '/repayments', 'POST',
               {'loan_id':'401','amount':'0.01','reference':'history-page-9'}, borrower, status=403)
    rows(root, "DELETE FROM RolePermission WHERE RoleCode='Borrower' AND PermissionCode='loan.read'")
    api(lending, '/borrower/loans/401', headers=borrower, status=403)


def exercise(directory, sock, root):
    hashed = hash_password('Fictional test password')
    for user_id, login, role in ((70,'repay-owner','Borrower'),(71,'repay-other','Borrower'),(74,'repay-admin','Administrator')):
        rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
             VALUES (%s,%s,%s,%s,X'01',%s)""", (user_id,login,login,login,hashed))
        rows(root, 'INSERT INTO UserRole(UserID,RoleCode) VALUES (%s,%s)', (user_id,role))
    rows(root, 'UPDATE `User` SET PasswordHash=%s WHERE UserID=301', (hashed,))
    ring = directory / 'keys.json'
    ring.write_text(json.dumps({'current':'test','keys':{'test':base64.b64encode(secrets.token_bytes(32)).decode()}}))
    ring.chmod(0o600)
    lending,dashboard,reporting = service_ports()
    common = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock))
    extract_token, run_token = secrets.token_urlsafe(32),secrets.token_urlsafe(32)
    origin = f'http://127.0.0.1:{lending}'
    now = datetime.now(timezone.utc)
    quarter = f'{now.year}-Q{(now.month-1)//3+1}'
    lending_env = dict(common, MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
                       MYSQL_LOGIN_PATH='cs437-isolated-no-login-path', ENTITLEMENTS_LOG_DIR=str(directory/'telemetry'),
                       ODS_USER='quarterly_extract', ODS_PASSWORD='', REPORTING_EXTRACT_TOKEN=extract_token,
                       LENDING_INTAKE_KEYRING=str(ring), LENDING_INTAKE_MYSQL_USER='borrower_gateway',
                       LENDING_ASSESSMENT_MYSQL_USER='assessment_worker',
                       LENDING_CREDIT_KEYRING=str(ring), LENDING_CREDIT_MYSQL_USER='credit_gateway')
    report_env = dict(common, ODS_USER='unused_no_ods_login', REPORT_USER='quarterly_publish', REPORT_PASSWORD='',
                      BI_USER='quarterly_auditor', BI_PASSWORD='', REPORTING_EXTRACT_TOKEN=extract_token,
                      REPORTING_RUN_TOKEN=run_token)
    with ExitStack() as services:
        services.enter_context(process(directory,'lending',lending,'app/lending_service.py',lending_env,
                                       '--dashboard-url',f'http://127.0.0.1:{dashboard}/dashboard'))
        services.enter_context(process(directory,'dashboard',dashboard,'app/dashboard_service.py',{},
                                       '--lending-url',origin))
        services.enter_context(process(directory,'reporting',reporting,'reporting/service.py',report_env,
                                       '--lending-url',origin,'--warehouse',str(directory/'warehouse.duckdb'),
                                       '--quarters',*sorted({'2026-Q2',quarter})))
        browser_flow(directory,root,sock,lending,dashboard,reporting,{'Authorization':f'Bearer {run_token}'})
        verify_history_and_permissions(lending, root)


def main():
    with tempfile.TemporaryDirectory(prefix='repay-browser-',dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock,mysql), closing(connect(sock)) as root:
            install(directory,mysql,root)
            for account in ('borrower_gateway','assessment_worker','credit_gateway','repayment_form_admin'):
                rows(root, f"CREATE USER '{account}'@'localhost'")
            for filename in ('borrower_intake_grants.sql','credit_workflow_grants.sql','review_queue_grants.sql',
                             'lender_marketplace_grants.sql','repayment_form_grants.sql'):
                grants = directory/filename
                grants.write_text((ROOT/'database'/filename).read_text().replace('micro_lending_midterm_demo',ODS)
                                  .replace("'console_operator'","'credit_gateway'"))
                mysql(grants,ODS)
            with closing(connect(sock,'console_operator',ODS)) as gateway:
                denied(gateway,'SELECT * FROM Repayment')
                denied(gateway,'SELECT * FROM RepaymentAllocation')
                denied(gateway,'SELECT * FROM LendingFormField')
                assert all('sp_set_repayment_amount_format' not in grant for grant, in rows(gateway, 'SHOW GRANTS'))
            exercise(directory,sock,root)
    print('PASS browser funding-to-repayment, allocated receipts, safe replay, audited format revision, dashboard, and monthly and quarterly reporting')


if __name__ == '__main__':
    main()
