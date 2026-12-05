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
from delegated_identity import DelegatedIdentity
from financial_envelopes import snapshot_decryptor
from security import hash_password


def rejected(conn, expected, sql, args=()):
    try:
        rows(conn, sql, args)
    except pymysql.MySQLError as error:
        assert (error.args[0], error.args[1].casefold()) == (expected[0], expected[1].casefold()), error.args
    else:
        raise AssertionError(f'SQL accepted a denied action: {sql}')


def request_evidence(root, request):
    return (
        rows(root, 'SELECT * FROM LoanRequest WHERE RequestID=%s', (request,)),
        rows(root, 'SELECT * FROM RequestEvaluation WHERE RequestID=%s', (request,)),
        rows(root, """SELECT AuditEventID FROM AuditEvent WHERE SubjectType='LoanRequest'
            AND SubjectKey=%s AND Outcome='Success' ORDER BY AuditEventID""", (str(request),)),
    )


def publish_preset(root):
    assert not rows(root, """SELECT ValueCode FROM IndicatorValue
        WHERE IndicatorCode='RequestPurposePreset' AND ValueCode='EquipmentRepair'""")
    assert rows(root, 'SELECT CURRENT_USER()') == (('root@localhost',),)
    rows(root, """INSERT INTO IndicatorValue (IndicatorCode, ValueCode, Label, DisplayOrder)
        VALUES ('RequestPurposePreset', 'EquipmentRepair', 'Equipment repair', 20)""")
    assert rows(root, """SELECT ValueCode,Label,DisplayOrder FROM IndicatorValue
        WHERE IndicatorCode='RequestPurposePreset' ORDER BY DisplayOrder,ValueCode""") == (
            ('HomeRepairs','Home repairs',10), ('EquipmentRepair','Equipment repair',20),
            ('CourseMaterials','Course materials',30))
    print('PASS root@localhost published EquipmentRepair / Equipment repair / 20 with one INSERT')


def check_preset_write(directory, sock, root, request):
    assert rows(root, 'SELECT Purpose,InstallmentCount,RequestState,RowVersion FROM LoanRequest WHERE RequestID=%s',
                (request,)) == (('Course materials', 6, 'Draft', 1),)
    assert rows(root, """SELECT c.OldValue,c.NewValue FROM AuditEvent e JOIN AuditChange c USING(AuditEventID)
        WHERE e.SubjectType='LoanRequest' AND e.SubjectKey=%s AND e.Outcome='Success'
          AND e.ActorUserID=70 AND e.TechnicalAccount='borrower_gateway@localhost'
          AND c.FieldName='Purpose' ORDER BY e.AuditEventID""", (str(request),)) == (
            (None,'Equipment repair'), ('Equipment repair','Course materials'))
    rejected(root, (3819, "Check constraint 'IndicatorValue_chk_1' is violated."),
             "INSERT INTO IndicatorValue VALUES ('D1Installments','4','Four installments',25,1)")
    before = request_evidence(root, request)
    for state in ('EquipmentRepair', 'draft'):
        rejected(root, (3819, "Check constraint 'LoanRequest_chk_4' is violated."),
                 'UPDATE LoanRequest SET RequestState=%s WHERE RequestID=%s', (state, request))
    request_count = rows(root, 'SELECT COUNT(*) FROM LoanRequest')
    key = bytes.fromhex(json.loads((directory / 'delegation-env.json').read_text())['LENDING_INTAKE_DELEGATION_KEY_HEX'])
    with closing(connect(sock, 'borrower_gateway', ODS)) as gateway, gateway.cursor() as cursor:
        def deny_preset(actor, operation, expected, *arguments):
            identity = DelegatedIdentity(gateway, key, actor, secrets.token_hex(16))
            try:
                identity.execute(cursor, operation, *arguments)
            except pymysql.MySQLError as error:
                assert error.args == (1644, expected), error.args
            else:
                raise AssertionError(expected)

        for code in ('equipmentrepair', 'Unregistered'):
            deny_preset(70, 'save_draft_with_purpose_preset', 'Purpose preset unavailable or changed',
                        None, None, code, 'Equipment repair', '600', 6)
        deny_preset(70, 'save_draft_with_purpose_preset', 'Purpose preset unavailable or changed',
                    None, None, 'EquipmentRepair', 'Altered label', '600', 6)
        deny_preset(70, 'save_draft_with_purpose_preset', 'Installment count must be 3 or 6',
                    None, None, 'EquipmentRepair', 'Equipment repair', '600', 4)
        deny_preset(71, 'update_loan_request', 'Permission denied', request, 1,
                    'Cross-owner edit', '600', 6)
        denied(gateway, """INSERT INTO IndicatorValue (IndicatorCode, ValueCode, Label, DisplayOrder)
            VALUES ('RequestPurposePreset','Blocked','Blocked',90)""")
    assert rows(root, 'SELECT COUNT(*) FROM LoanRequest') == request_count
    assert request_evidence(root, request) == before
    print(f'PASS draft {request}: preset create/edit persisted; SQL rejected case, unknown code, label mismatch,'
          ' four installments, invalid request states and independent cross-owner edit')
    return before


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
                phase('presets-before')
                publish_preset(root)
                rows(root, "UPDATE BorrowerFormField SET IsRequired=1 WHERE FormCode='draft' AND FieldCode='purposePreset'")
                send('preset-published')
                preset_id = phase('preset-draft')
                rows(root, "UPDATE BorrowerFormField SET IsRequired=0 WHERE FormCode='draft' AND FieldCode='purposePreset'")
                before = check_preset_write(directory, sock, root, preset_id)
                # Remove only the label in this disposable catalogue. The retained D1 term stays valid.
                rows(root, "DELETE FROM IndicatorValue WHERE IndicatorCode='D1Installments' AND ValueCode='6'")
                send('term-unmapped')
                assert phase('report-unmapped') == preset_id
                assert request_evidence(root, preset_id) == before
                rows(root, "INSERT INTO IndicatorValue VALUES ('D1Installments','6','6 monthly installments',20,1)")
                print(f'PASS workspace report flagged retained term 6 on draft {preset_id} when its label was missing')
                send('term-restored')
                passed_id = phase('passed')
                rows(root, "UPDATE BorrowerFormField SET MaxLength=12 WHERE FormCode='draft' AND FieldCode='purpose'")
                rows(root, "UPDATE IndicatorValue SET IsActive=0 WHERE IndicatorCode='D1Installments' AND ValueCode='6'")
                with closing(pymysql.connect(unix_socket=str(sock),user='borrower_gateway',database=ODS,
                                             autocommit=True,binary_prefix=True)) as gateway, gateway.cursor() as cursor:
                    key = bytes.fromhex(json.loads((directory / 'delegation-env.json').read_text())
                                        ['LENDING_INTAKE_DELEGATION_KEY_HEX'])
                    identity = DelegatedIdentity(gateway, key, 71, secrets.token_hex(16))
                    try:
                        identity.execute(cursor, 'create_loan_request', 'Direct term', '600', 6)
                    except pymysql.MySQLError as error:
                        assert error.args == (1644, 'Installment option unavailable')
                    else:
                        raise AssertionError('SQL accepted a retired term')
                send('metadata-updated')
                retry_id = phase('draft')
                before = request_evidence(root, retry_id)
                set_submit(False, 0)
                with closing(connect(sock, 'borrower_gateway', ODS)) as gateway, gateway.cursor() as cursor:
                    identity = DelegatedIdentity(gateway, key, 71, secrets.token_hex(16))
                    try:
                        identity.execute(cursor, 'prepare_submission', retry_id, 0)
                    except pymysql.MySQLError as error:
                        assert error.args == (1644, 'Workflow transition unavailable'), error.args
                    else:
                        raise AssertionError('SQL accepted a disabled submission')
                send('disabled')
                phase('stale')
                assert request_evidence(root, retry_id) == before
                assert rows(root, """SELECT t.IsEnabled,t.RowVersion,e.ActorUserID,c.OldValue,c.NewValue
                    FROM RequestWorkflowTransition t JOIN AuditEvent e
                      ON e.SubjectKey=CONCAT(t.ActionCode,'/',t.FromState)
                    JOIN AuditChange c USING(AuditEventID)
                    WHERE t.ActionCode='SubmitRequest' AND t.FromState='Draft'
                      AND e.EventType='WorkflowConfigured' AND c.FieldName='Configuration'
                    ORDER BY e.AuditEventID DESC LIMIT 1""") == ((0, 1, 74, '1', '0'),)
                print(f'PASS disabled Submit denied by direct SQL and HTTP for draft {retry_id}; no state or success audit change')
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
                before = request_evidence(root, fail_id)
                with closing(connect(sock, 'borrower_gateway', ODS)) as gateway, gateway.cursor() as cursor:
                    identity = DelegatedIdentity(gateway, key, 72, secrets.token_hex(16))
                    try:
                        identity.execute(cursor, 'update_loan_request', fail_id, 2, 'Reopen', '600', 3)
                    except pymysql.MySQLError as error:
                        assert error.args == (1644, 'Workflow transition unavailable'), error.args
                    else:
                        raise AssertionError('SQL accepted an edit of a terminal request')
                assert request_evidence(root, fail_id) == before
                assert before[0] and rows(root, 'SELECT RequestState,PolicyCode,InstallmentCount FROM LoanRequest '
                                          'WHERE RequestID=%s', (fail_id,)) == (('Rejected', 'D1', 3),)
                rejected(root, (1644, 'Terminal request state and reason are immutable'),
                         "UPDATE LoanRequest SET RequestState='PendingReview' WHERE RequestID=%s", (fail_id,))
                assert request_evidence(root, fail_id) == before
                print(f'PASS owner and direct SQL could not reopen terminal request {fail_id}')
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


def check_account_status(root):
    rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
        VALUES (75,'status-test','Status test','status-test',X'01','fictional')""")
    rows(root, "CALL sp_set_account_status(74,75,0,'Inactive','Deactivation test')")
    events = rows(root, """SELECT AuditEventID FROM AuditEvent WHERE SubjectType='User' AND SubjectKey='75'
        AND EventType='AccountStatusChanged' AND Outcome='Success' ORDER BY AuditEventID""")
    assert len(events) == 1
    rejected(root, (1644, 'Account status transition unavailable'),
             "CALL sp_set_account_status(74,75,1,'Restricted','Illegal transition')")
    rejected(root, (1644, 'Account status transition unavailable'),
             "UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=75")
    assert rows(root, "SELECT AccountStatus,RowVersion FROM `User` WHERE UserID=75") == (('Inactive', 1),)
    assert rows(root, """SELECT AuditEventID FROM AuditEvent WHERE SubjectType='User' AND SubjectKey='75'
        AND EventType='AccountStatusChanged' AND Outcome='Success' ORDER BY AuditEventID""") == events
    rows(root, "CALL sp_set_account_status(74,75,1,'Active','Reactivation test')")
    rows(root, "CALL sp_set_account_status(74,75,2,'Restricted','Restriction after reactivation')")
    assert rows(root, "SELECT AccountStatus,RowVersion FROM `User` WHERE UserID=75") == (('Restricted', 3),)
    print('PASS Inactive -> Restricted denied through the command and direct SQL; reactivation and restriction passed')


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
            check_account_status(root)
    print('PASS browser intake, live metadata and permissions, authenticated snapshot, and assessment recovery')


if __name__ == '__main__':
    main()
