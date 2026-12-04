"""Run borrower intake in real Chrome against disposable MySQL and Lending."""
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
sys.path.insert(0, str(ROOT / 'app'))
from financial_envelopes import snapshot_decryptor
from security import hash_password


def exercise(directory, sock, root, password):
    port, *_ = service_ports()
    command = ['node', str(ROOT / 'tests/borrower/browser.cjs'), str(port)]
    env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
               MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
               MYSQL_LOGIN_PATH='cs437-isolated-no-login-path',
               LENDING_INTAKE_KEYRING=str(directory / 'keys.json'),
               LENDING_INTAKE_MYSQL_USER='borrower_gateway',
               LENDING_ASSESSMENT_MYSQL_USER='assessment_worker',
               ENTITLEMENTS_LOG_DIR=str(directory / 'telemetry'))
    with process(directory, 'lending', port, 'app/lending_service.py', env):
        admin = login(port, 'intake-admin')

        def set_submit(enabled, version):
            api(port, '/workflow', 'POST', {'action':'SubmitRequest', 'state':'Draft',
                                           'enabled':enabled, 'version':version}, admin)
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, cwd=ROOT, env=env) as browser:
            def send(value):
                browser.stdin.write(value + '\n')
                browser.stdin.flush()

            def phase(name):
                line = browser.stdout.readline().strip()
                assert line.startswith(name + ' '), (name, line)
                return line.split()[1]

            try:
                send(password)
                passed_id = phase('passed')
                rows(root, "UPDATE BorrowerFormField SET MaxLength=12 WHERE FormCode='draft' AND FieldCode='purpose'")
                rows(root, "UPDATE IndicatorValue SET IsActive=0 WHERE IndicatorCode='D1Installments' AND ValueCode='6'")
                with closing(connect(sock, 'borrower_gateway', ODS)) as gateway:
                    rows(gateway, 'SET @ml_signed_in_user=71')
                    try:
                        rows(gateway, "CALL sp_create_loan_request(71,'Direct term','600',6)")
                    except pymysql.MySQLError as error:
                        assert error.args == (1644, 'Installment option unavailable')
                    else:
                        raise AssertionError('SQL accepted a retired term')
                send('metadata-updated')
                retry_id = phase('draft')
                set_submit(False, 0)
                send('disabled')
                phase('stale')
                set_submit(True, 1)
                rows(root, f"""CREATE TRIGGER test_abort_assessment BEFORE UPDATE ON RequestEvaluation
                     FOR EACH ROW BEGIN IF NEW.RequestID={int(retry_id)} AND NEW.CompletedAt IS NOT NULL THEN
                     SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Temporary test failure'; END IF; END""")
                send('enabled')
                phase('pending')
                assert rows(root, """SELECT q.RequestState,e.Result,e.CompletedAt FROM LoanRequest q
                    JOIN RequestEvaluation e USING(RequestID) WHERE q.RequestID=%s""", (retry_id,)) == (
                        ('Submitted', None, None),)
                rows(root, 'DROP TRIGGER test_abort_assessment')
                send('cleared')
                fail_id = phase('rejected')
                phase('done')
                browser.stdin.close()
                assert browser.wait(timeout=30) == 0
                return passed_id, retry_id, fail_id
            finally:
                if browser.poll() is None:
                    browser.stdin.close()
                    browser.kill()
                    browser.wait(timeout=10)


def verify(root, key, ids):
    decrypt = snapshot_decryptor({'test': key})
    for actor, request, income, result in zip((70,71,72), ids, ('200.00','200.00','199.99'), ('Pass','Pass','Fail')):
        data = rows(root, """SELECT q.SubmittedIncomeCipher, LOWER(HEX(e.ContextID)), e.EvaluationID, e.Result
             FROM LoanRequest q JOIN RequestEvaluation e USING(RequestID) WHERE q.RequestID=%s""", (request,))
        assert len(data) == 1 and data[0][3] == result
        cipher, context, evaluation, _ = data[0]
        assert decrypt(cipher, request_id=request, context_hex=context, field='SubmittedIncomeCipher') == income
        assert rows(root, """SELECT ActorUserID,TechnicalAccount,OccurredAt IS NOT NULL
             FROM AuditEvent WHERE EventType='RequestSubmitted' AND SubjectKey=%s""",
                     (request,)) == ((actor, 'borrower_gateway@localhost', 1),)
        assert rows(root, """SELECT VerifiedUserID,TechnicalAccount FROM LoanRequestHistory
             WHERE RequestID=%s AND RequestState='Submitted'""",
                     (request,)) == ((actor, 'borrower_gateway@localhost'),)
        assert rows(root, """SELECT ActorUserID,TechnicalAccount FROM AuditEvent
            WHERE EventType='AssessmentCompleted' AND SubjectType='RequestEvaluation' AND SubjectKey=%s""",
                    (str(evaluation),)) == ((None, 'assessment_worker@localhost'),)
    assert rows(root, """SELECT COUNT(*) FROM AuditEvent WHERE SubjectKey=%s AND Outcome='Failed'
        AND EventType='TransactionFailed'""", (f'AssessRequest/{ids[1]}',))[0][0] >= 1


def main():
    with tempfile.TemporaryDirectory(prefix='borrower-browser-', dir='/tmp') as tmp:
        directory = Path(tmp)
        with server(directory) as (sock, mysql), closing(connect(sock)) as root:
            install(directory, mysql, root)
            for account in ('borrower_gateway', 'assessment_worker'):
                rows(root, f"CREATE USER '{account}'@'localhost'")
            grants = directory / 'intake-grants.sql'
            grants.write_text((ROOT / 'database/borrower_intake_grants.sql').read_text().replace(
                'micro_lending_midterm_demo', ODS))
            mysql(grants, ODS)
            with closing(connect(sock, 'borrower_gateway', ODS)) as gateway:
                denied(gateway, 'SELECT MonthlyIncomeCipher FROM BorrowerProfile')
                denied(gateway, 'UPDATE BorrowerFormField SET IsRequired=0')
            password = secrets.token_urlsafe(24)
            hashed = hash_password(password)
            for user_id, login in ((70, 'intake-owner'), (71, 'intake-retry'),
                                   (72, 'intake-fail'), (73, 'intake-other')):
                rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
                     VALUES (%s,%s,%s,%s,X'01',%s)""", (user_id, login, login, login, hashed))
                rows(root, "INSERT INTO UserRole(UserID,RoleCode) VALUES (%s,'Borrower')", (user_id,))
            rows(root, "INSERT INTO BorrowerProfile (UserID,MonthlyIncomeCipher,ExternalObligationsCipher) VALUES (73,X'01',X'01')")
            for index in range(21):
                rows(root, "CALL sp_create_loan_request(73,%s,'600',3)", (f'Paging draft {index}',))
            rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
                 VALUES (74,'intake-admin','Intake Admin','intake-admin',X'01',%s)""",
                 (hash_password('Fictional test password'),))
            rows(root, "INSERT INTO UserRole(UserID,RoleCode) VALUES (74,'Administrator')")
            key = secrets.token_bytes(32)
            ring = directory / 'keys.json'
            ring.write_text(json.dumps({'current':'test','keys':{'test':base64.b64encode(key).decode()}}))
            ring.chmod(0o600)
            verify(root, key, exercise(directory, sock, root, password))
    print('PASS browser intake, live metadata and permissions, authenticated snapshot, and assessment recovery')


if __name__ == '__main__':
    main()
