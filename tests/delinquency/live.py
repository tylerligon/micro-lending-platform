"""Verify scheduled, Administrator and repayment observations on disposable MySQL."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/services'))
from live import ODS, api, connect, denied, install, login, process, rows, server, service_ports
from security import hash_password


def install_clock(root):
    # Use a DB-owned test time so the signed runtime can still discard SET timestamp.
    rows(root, 'CREATE TABLE TestClock (CurrentAt DATETIME(6) NOT NULL) ENGINE=InnoDB')
    rows(root, 'INSERT INTO TestClock VALUES (fn_temporal_utc())')
    rows(root, 'DROP FUNCTION fn_temporal_utc')
    rows(root, """CREATE FUNCTION fn_temporal_utc() RETURNS DATETIME(6)
        NOT DETERMINISTIC READS SQL DATA SQL SECURITY DEFINER RETURN (SELECT CurrentAt FROM TestClock)""")
    # Repayment samples SYSDATE directly. Route that sample through the same
    # clock in this fixture so a payment can be posted on the simulated day.
    definition = rows(root, 'SHOW CREATE PROCEDURE sp_post_repayment')[0][2]
    assert 'SYSDATE(6)' in definition
    rows(root, 'DROP PROCEDURE sp_post_repayment')
    rows(root, definition.replace('SYSDATE(6)', 'fn_temporal_utc()'))


def clock(root, value):
    timestamp = datetime.fromisoformat(value).replace(tzinfo=None)
    rows(root, 'UPDATE TestClock SET CurrentAt=%s', (timestamp,))


def fixture(root, year):
    hashed = hash_password('Fictional test password')
    for user_id, name, role in ((70,'delinquency-owner','Borrower'), (74,'delinquency-admin','Administrator')):
        rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
              VALUES (%s,%s,%s,%s,X'01',%s)""", (user_id,name,name,name,hashed))
        rows(root, 'INSERT INTO UserRole(UserID,RoleCode) VALUES (%s,%s)', (user_id,role))
    for loan in (701,702):
        request = loan + 100
        rows(root, """INSERT INTO LoanRequest (RequestID,BorrowerID,Purpose,Principal,InstallmentCount,
             PolicyCode,RequestState) VALUES (%s,70,'Fictional overdue schedule',600,3,'D1','Funded')""", (request,))
        rows(root, """INSERT INTO Loan (LoanID,RequestID,ActivatedAt,LastEvaluatedAt)
             VALUES (%s,%s,%s,%s)""", (loan, request, f'{year-1}-12-15', f'{year}-01-14'))
        for installment in (1,2,3):
            rows(root, 'INSERT INTO Installment VALUES (%s,%s,%s,200)',
                 (loan, installment, f'{year}-{installment:02}-15'))


def verify_grants(sock):
    with closing(connect(sock,'delinquency_worker',ODS)) as worker:
        denied(worker,'SELECT * FROM Loan')
        for statement in ('CALL sp_evaluate_delinquency(701)', 'CALL sp_post_repayment(70,NULL,701,1,\'denied\')'):
            try:
                rows(worker, statement)
            except pymysql.MySQLError as error:
                assert error.args[0] == 1370
            else:
                raise AssertionError(statement)
    with closing(connect(sock,'console_operator',ODS)) as runtime:
        denied(runtime,"UPDATE Loan SET ObservedCondition='Current' WHERE LoanID=701")
        for statement in ('CALL sp_due_delinquency_loans(0)', 'CALL sp_run_due_delinquency(701)',
                          'CALL sp_observe_delinquency(701,TRUE)'):
            try:
                rows(runtime, statement)
            except pymysql.MySQLError as error:
                assert error.args[0] == 1370
            else:
                raise AssertionError(statement)


def exercise(directory, sock, root, year):
    port, *_ = service_ports()
    common = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock))
    lending_env = dict(common, MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
                       MYSQL_LOGIN_PATH='cs437-isolated-no-login-path', ENTITLEMENTS_LOG_DIR=str(directory/'telemetry'))
    worker_env = dict(common, LENDING_DELINQUENCY_MYSQL_USER='delinquency_worker')
    worker = [sys.executable, '-u', str(ROOT/'app/delinquency_worker.py')]

    def once():
        result = subprocess.run([*worker,'--once'],check=True,env=worker_env,text=True,capture_output=True,timeout=30)
        return result.stderr

    def observation(loan, condition, date):
        assert rows(root,'SELECT ObservedCondition,DATE(LastEvaluatedAt) FROM Loan WHERE LoanID=%s',(loan,))[0] == (
            condition,datetime.fromisoformat(date).date())

    def events(loan):
        return rows(root, """SELECT a.InitiatingUserID,a.TechnicalAccount,c.OldValue,c.NewValue,a.ContextID
             FROM AuditEvent a JOIN AuditChange c USING(AuditEventID) WHERE a.SubjectKey=%s
             AND a.SubjectType='Loan' AND a.EventType='DelinquencyChanged' AND c.FieldName='ObservedCondition'
             ORDER BY a.AuditEventID""", (str(loan),))

    def wait_for(predicate):
        deadline = time.monotonic() + 14
        while not predicate():
            if time.monotonic() >= deadline:
                raise AssertionError('Scheduled check did not reach the expected state')
            time.sleep(.1)

    schedule = rows(root,'SELECT * FROM Installment WHERE LoanID IN (701,702) ORDER BY LoanID,InstallmentNumber')
    with process(directory,'lending',port,'app/lending_service.py',lending_env):
        clock(root,f'{year}-01-15T12:00:00Z')
        once()
        observation(701,'Current', f'{year}-01-15')
        assert not events(701)
        assert 'Scanned 0' in once()

        admin = login(port,'delinquency-admin')
        due_today = api(port,'/admin/loans/701/evaluate','POST',{},admin)
        assert (due_today['condition'],due_today['overduePrincipal'],due_today['daysPastDue']) == ('Current','0.00',0)
        clock(root,f'{year}-01-16T00:00:00Z')
        rows(root, """CREATE TRIGGER test_abort_delinquency BEFORE INSERT ON AuditChange FOR EACH ROW
             BEGIN IF NEW.FieldName='ObservedCondition' AND EXISTS (SELECT 1 FROM AuditEvent
                  WHERE AuditEventID=NEW.AuditEventID AND SubjectType='Loan' AND SubjectKey='701'
                    AND EventType='DelinquencyChanged') THEN
                    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Injected observation audit failure';
                  END IF; END""")
        before_history = rows(root,'SELECT COUNT(*) FROM LoanHistory WHERE LoanID=701')
        with (directory/'worker.log').open('w+') as log:
            runner = subprocess.Popen([*worker,'--poll-seconds','1'],env=worker_env,stdout=log,stderr=log)
            try:
                wait_for(lambda: bool(events(702)) and rows(root, """SELECT COUNT(*) FROM AuditEvent
                     WHERE Outcome='Failed' AND SubjectKey='EvaluateDelinquency/701'""")[0][0] > 0)
                observation(701,'Current', f'{year}-01-15')
                assert not events(701)
                assert rows(root,'SELECT COUNT(*) FROM LoanHistory WHERE LoanID=701') == before_history
                rows(root,'DROP TRIGGER test_abort_delinquency')
                wait_for(lambda: bool(events(701)))
            finally:
                runner.terminate()
                runner.wait(timeout=15)

        observation(701,'Delinquent', f'{year}-01-16')
        assert len(events(701)) == len(events(702)) == 1
        worker_event = events(701)[0]
        assert worker_event[:4] == (None,'delinquency_worker@localhost','Current','Delinquent')
        assert rows(root, """SELECT VerifiedUserID,TechnicalAccount FROM LoanHistory
              WHERE LoanID=701 AND CorrelationID=%s""", (worker_event[4],)) == ((None,'delinquency_worker@localhost'),)
        jan16 = api(port,'/admin/loans/701/evaluate','POST',{},admin)
        assert (jan16['condition'],jan16['overduePrincipal'],jan16['daysPastDue']) == ('Delinquent','200.00',1)
        assert not jan16['conditionChanged']

        rows(root,"UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=70")
        borrower = login(port,'delinquency-owner')
        partial = api(port,'/repayments','POST',{'loan_id':'701','amount':'250','reference':'delinquency-cure'},
                      borrower,status=201)
        assert partial['outstandingAfter'] == '350.00'
        observation(701,'Current',f'{year}-01-16')
        observation(702,'Delinquent',f'{year}-01-16')
        assert rows(root,'SELECT AccountStatus FROM `User` WHERE UserID=70') == (('Restricted',),)
        assert events(701)[1][:4] == (70,'repay_gateway@localhost','Delinquent','Current')

        clock(root,f'{year}-02-16T00:00:00Z')
        subprocess.run(['node',str(ROOT/'tests/delinquency/browser.cjs'),str(port),str(year)],
                       input='Fictional test password\n',text=True,check=True,timeout=90,cwd=ROOT)
        first = events(701)
        assert len(first) == 3
        assert first[-1][:4] == (74,'console_operator@localhost','Current','Delinquent')
        assert rows(root, """SELECT VerifiedUserID,TechnicalAccount FROM LoanHistory
              WHERE LoanID=701 AND CorrelationID=%s""", (first[-1][4],)) == ((74,'console_operator@localhost'),)
        clock(root,f'{year}-02-16T00:00:02Z')
        repeated = api(port,'/admin/loans/701/evaluate','POST',{},admin)
        assert repeated['lastEvaluatedAt'].startswith(f'{year}-02-16T00:00:02')
        assert not repeated['conditionChanged'] and events(701) == first
        once()
        assert events(701) == first

        api(port,'/repayments','POST',{'loan_id':'701','amount':'350','reference':'delinquency-settle'},
            borrower,status=201)
        clock(root,f'{year}-02-17T00:00:00Z')
        with subprocess.Popen([*worker,'--once'],env=worker_env,text=True,stderr=subprocess.PIPE) as other_worker:
            once()
            _, output = other_worker.communicate(timeout=30)
            assert other_worker.returncode == 0, output
        assert rows(root, """SELECT COUNT(*) FROM LoanHistory WHERE LoanID=702
            AND DATE(LastEvaluatedAt)=%s""", (f'{year}-02-17',)) == ((1,),)
        settled = api(port,'/admin/loans/701/evaluate','POST',{},admin)
        assert settled['loanState'] == 'Repaid' and settled['condition'] == 'Current' and not settled['evaluated']
        assert settled['lastEvaluatedAt'].startswith(f'{year}-02-16')
        assert events(701) == first
        assert rows(root,'SELECT * FROM Installment WHERE LoanID IN (701,702) ORDER BY LoanID,InstallmentNumber') == schedule
        matrix = api(port,'/matrix',headers=admin)
        administrator = next(row for row in matrix if row['RoleCode'] == 'Administrator')
        api(port,'/permission','POST',{'role':'Administrator','permission':'loan.evaluate',
            'scope':None,'version':int(administrator['RowVersion'])},admin)
        api(port,'/admin/loans/701/evaluate','POST',{},admin,status=403)


def main():
    # Keep all test timestamps after the server's initial temporal coverage time.
    year = datetime.now(timezone.utc).year + 1
    with tempfile.TemporaryDirectory(prefix='delinquency-',dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock,mysql), closing(connect(sock)) as root:
            install(directory,mysql,root)
            install_clock(root)
            rows(root,"CREATE USER 'delinquency_worker'@'localhost'")
            grants = directory/'worker-grants.sql'
            grants.write_text((ROOT/'database/delinquency_worker_grants.sql').read_text().replace(
                'micro_lending_midterm_demo',ODS))
            mysql(grants,ODS)
            fixture(root,year)
            verify_grants(sock)
            exercise(directory,sock,root,year)
    print('PASS UTC due dates, scheduler rollback and catch-up, administrator check, and repayment integration')


if __name__ == '__main__':
    main()
