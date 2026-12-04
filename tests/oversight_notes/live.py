"""Verify append-only oversight through the browser, Lending and disposable MySQL."""
from contextlib import closing
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/services'))
from live import ODS, api, connect, denied, install, login, process, rows, server, service_ports
from security import hash_password

PASSWORD = 'Fictional test password'
NOTE_LIST = '/admin/oversight-notes/list'


def seed_admin(root):
    rows(root, """INSERT INTO `User`
         (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
         VALUES (74,'notes-admin','Notes Administrator','notes-admin',X'01',%s)""",
         (hash_password(PASSWORD),))
    rows(root, "INSERT INTO UserRole(UserID,RoleCode) VALUES (74,'Administrator')")
    rows(root, 'UPDATE `User` SET PasswordHash=%s WHERE UserID=301', (hash_password(PASSWORD),))


def financial_rows(root):
    orders = {'LoanRequest':'RequestID','Loan':'LoanID','Installment':'LoanID,InstallmentNumber',
              'Repayment':'LoanID,RepaymentNumber','RepaymentAllocation':'LoanID,RepaymentNumber,InstallmentNumber',
              'FundingCommitment':'CommitmentID','RequestEvaluation':'EvaluationID'}
    return {table:rows(root,f'SELECT * FROM {table} ORDER BY {keys}') for table,keys in orders.items()}


def verify_storage(sock, root):
    loan_notes = rows(root, """SELECT NoteID,CorrectsNoteID FROM OversightNote
                              WHERE LoanID=401 ORDER BY NoteID""")
    original, correction = (note for note,_ in loan_notes)
    assert loan_notes == ((original,None),(correction,original))
    assert rows(root, """SELECT COUNT(*) FROM OversightNote
                        WHERE RequestID=201 AND LoanID IS NULL""") == ((22,),)
    assert rows(root, """SELECT COUNT(*) FROM OversightNote n JOIN AuditEvent a
         ON a.SubjectType='OversightNote' AND a.SubjectKey=CAST(n.NoteID AS CHAR)
         WHERE a.EventType='NoteAppended' AND a.Outcome='Success' AND a.ActorUserID=n.AdministratorID
           AND n.AdministratorID=74 AND a.ActingRoleCode='Administrator' AND a.OccurredAt=n.CreatedAt
           AND a.TechnicalAccount='console_operator@localhost'""") == ((24,),)
    assert rows(root, """SELECT c.FieldName,c.NewValue FROM AuditChange c JOIN AuditEvent a USING(AuditEventID)
         WHERE a.EventType='NoteAppended' AND a.SubjectKey=%s ORDER BY c.FieldName""",
         (str(correction),)) == (('CorrectsNoteID',str(original)),('LoanID','401'))
    assert rows(root, """SELECT DISTINCT FieldName FROM AuditChange JOIN AuditEvent USING(AuditEventID)
         WHERE EventType='NoteAppended' ORDER BY FieldName""") == (('CorrectsNoteID',),('LoanID',),('RequestID',))
    with closing(connect(sock,'console_operator',ODS)) as runtime:
        denied(runtime,'SELECT NoteText FROM OversightNote')
        denied(runtime,"INSERT INTO OversightNote (RequestID,AdministratorID,NoteText) VALUES (201,74,'direct')")
        denied(runtime,f"UPDATE OversightNote SET NoteText='direct' WHERE NoteID={correction}")
        denied(runtime,f'DELETE FROM OversightNote WHERE NoteID={correction}')
    for statement in (f"UPDATE OversightNote SET NoteText='rewrite' WHERE NoteID={correction}",
                      f'DELETE FROM OversightNote WHERE NoteID={correction}'):
        try:
            rows(root, statement)
        except pymysql.MySQLError as error:
            assert error.args == (1644,'Oversight notes are append-only')
        else:
            raise AssertionError(statement)


def verify_audit_rollback(port, root, admin):
    rows(root, """CREATE TRIGGER test_abort_note_audit BEFORE INSERT ON AuditChange FOR EACH ROW
         BEGIN IF EXISTS (SELECT 1 FROM AuditEvent WHERE AuditEventID=NEW.AuditEventID AND EventType='NoteAppended')
         THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Injected oversight audit failure'; END IF; END""")
    response = api(port,'/notes','POST',{'requestID':'201','noteText':'Uncommitted note'},admin,status=503)
    rows(root,'DROP TRIGGER test_abort_note_audit')
    error = response['error']
    assert error['code'] == 'INTEGRITY_FAILURE' and not error['outcome_uncertain']
    assert rows(root,'SELECT COUNT(*) FROM OversightNote') == ((24,),)
    assert rows(root,"SELECT COUNT(*) FROM AuditEvent WHERE EventType='NoteAppended'") == ((24,),)
    assert rows(root, """SELECT Outcome,ReasonCode,ActorUserID,SubjectKey FROM AuditEvent
         WHERE ContextID=UNHEX(%s)""", (error['context_id'],)) == (
             ('Failed','INTEGRITY_FAILURE',74,'AppendNote/Request/201'),)


def exercise(directory, sock, root):
    port, *_ = service_ports()
    env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
               MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
               MYSQL_LOGIN_PATH='cs437-isolated-no-login-path', ENTITLEMENTS_LOG_DIR=str(directory/'telemetry'))
    before = financial_rows(root)
    with process(directory,'lending',port,'app/lending_service.py',env):
        subprocess.run(['node',str(ROOT/'tests/oversight_notes/browser.cjs'),str(port)],
                       input=PASSWORD+'\n',text=True,check=True,timeout=90,cwd=ROOT)
        verify_storage(sock,root)
        admin = login(port,'notes-admin')
        verify_audit_rollback(port,root,admin)
        # Free text contains an XML-invalid code point and still round-trips via the JSON API.
        text = 'Fictional control character: \x01'
        api(port,'/notes','POST',{'requestID':201,'noteText':text},admin,status=201)
        assert api(port,NOTE_LIST+'?requestID=201',headers=admin)['items'][0]['noteText'] == text
        lender = login(port,'lender1')
        api(port,NOTE_LIST+'?loanID=401',headers=lender,status=403)
        api(port,'/notes','POST',{'loanID':401,'noteText':'Denied lender note'},lender,status=403)

        administrator = next(row for row in api(port,'/matrix',headers=admin) if row['RoleCode']=='Administrator')
        api(port,'/permission','POST',{'role':'Administrator','permission':'note.append',
              'scope':None,'version':int(administrator['RowVersion'])},admin)
        assert not api(port,NOTE_LIST+'?loanID=401',headers=admin)['canAppend']
        api(port,'/notes','POST',{'loanID':401,'noteText':'Denied after revocation'},admin,status=403)
    assert financial_rows(root) == before
    assert rows(root,'SELECT COUNT(*) FROM OversightNote') == ((25,),)
    assert all('Fictional control character' not in path.read_text() for path in directory.rglob('*.log'))


def main():
    with tempfile.TemporaryDirectory(prefix='oversight-notes-',dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock,mysql), closing(connect(sock)) as root:
            install(directory,mysql,root)
            seed_admin(root)
            exercise(directory,sock,root)
    print('PASS append-only oversight notes, audit atomicity, target isolation, and browser role scopes')


if __name__ == '__main__':
    main()
