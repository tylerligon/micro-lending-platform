"""Run actual posting calls in an isolated socket-only MySQL 8 instance."""
import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pymysql

ROOT = Path(__file__).resolve().parents[2]
# Reuse the existing isolated-server bootstrap and mysql CLI fragment installer.
sys.path.insert(0, str(ROOT / 'tests/reporting'))
from live_quarterly import connect, rows, server

DB = 'micro_lending_dev'
RUNTIME = 'repayment_runtime'
CALL = 'CALL sp_post_repayment(%s,%s,%s,%s,%s)'
FRAGMENT = 'database/02_programmability/035_repayments.sql'


def scalar(conn, sql, args=()):
    return rows(conn, sql, args)[0][0]


def post(conn, amount, ref, loan=4101, actor=71, role='Borrower'):
    with conn.cursor() as cursor:
        cursor.execute(CALL, (actor, role, loan, amount, ref))
        assert [col[0] for col in cursor.description] == ['ReceiptSnapshot']
        ((receipt,),) = cursor.fetchall()
        while cursor.nextset():
            assert not cursor.fetchall()
    return receipt


def body(receipt):
    status, payload = receipt.split(b'\n', 1)
    assert status == b'201'
    result = json.loads(payload)
    assert set(result) == {'operationID','loanID','repaymentNumber','amount','allocations','outstandingAfter','loanState'}
    assert all(set(a) == {'amount','installmentNumber'} for a in result['allocations'])
    return result


def rejected(action, number, message=None):
    try:
        action()
    except pymysql.MySQLError as e:
        assert e.args[0] == number, e.args
        if message:
            assert message in e.args[1], e.args
        return e.args[1]
    raise AssertionError('Expected denial')


def state(conn):
    # Include receipt bytes, all loan fields, exact journal keys and audit payloads.
    # Denied/failed attempts are separate durable records, outside business state.
    queries = [
        'SELECT * FROM Loan ORDER BY LoanID', 'SELECT * FROM Installment ORDER BY 1,2',
        'SELECT * FROM OperationReceipt ORDER BY OperationID', 'SELECT * FROM Repayment ORDER BY 1,2',
        'SELECT * FROM RepaymentAllocation ORDER BY 1,2,3', 'SELECT * FROM QuarterlyChange ORDER BY 1',
        "SELECT * FROM AuditEvent WHERE Outcome='Success' ORDER BY 1",
        'SELECT * FROM AuditChange ORDER BY 1,2',
    ]
    return tuple(rows(conn, q) for q in queries)


def independent_balance(conn, loan):
    schedule = rows(conn, """SELECT i.InstallmentNumber, i.ScheduledPrincipal,
                             i.ScheduledPrincipal-COALESCE(SUM(a.AllocatedPrincipal),0)
                             FROM Installment i LEFT JOIN RepaymentAllocation a USING(LoanID,InstallmentNumber)
                             WHERE i.LoanID=%s GROUP BY i.InstallmentNumber,i.ScheduledPrincipal ORDER BY 1""", (loan,))
    paid = scalar(conn, 'SELECT COALESCE(SUM(Amount),0) FROM Repayment WHERE LoanID=%s', (loan,))
    principal = scalar(conn, 'SELECT Principal FROM Loan JOIN LoanRequest USING(RequestID) WHERE LoanID=%s', (loan,))
    remaining = sum(r[2] for r in schedule)
    assert sum(r[1] for r in schedule) == principal == paid + remaining
    return tuple(r[2] for r in schedule), paid, remaining


def permission_and_money(root, runtime):
    before = state(root)
    for amt in ('0', '-1', '0.001', '1e2', '1.00\n', None):
        rejected(lambda: post(runtime, amt, 'invalid'), 1644)
    for ref in (None, '', 'a'*65, 'bad.ref', 'bad:ref', 'private input\n'):
        rejected(lambda: post(runtime, '1', ref), 1644, 'reference')
    rejected(lambda: post(runtime, '600.01','large'), 1644, 'exceeds')
    wrong = rejected(lambda: post(runtime, '10','wrong',actor=72), 1644)
    missing = rejected(lambda: post(runtime, '10','missing',loan=9000,actor=72), 1644)
    assert wrong == missing == 'Loan unavailable'
    rejected(lambda: post(runtime, '10','wrong-role',role='Lender'), 1644, 'Permission denied')
    rejected(lambda: rows(runtime,"CALL sp_post_repayment(71,'Borrower',4101,'1','backdate','2000-01-01')"),1318)
    for sql in ('SELECT PrivateEmailCipher FROM `User`', 'SELECT * FROM BorrowerProfile',
                'SELECT * FROM OperationReceipt', 'SELECT * FROM AuditEvent',
                'UPDATE Installment SET ScheduledPrincipal=1', 'DELETE FROM RepaymentAllocation'):
        rejected(lambda: rows(runtime,sql),1142)
    rejected(lambda: rows(runtime, 'CALL sp_lock_policy()'),1370)
    # The command must leave an outer transaction available to its caller.
    root.begin()
    rows(root,"UPDATE `User` SET DisplayName='outer uncommitted' WHERE UserID=71")
    rejected(lambda: post(root,'1','nested'),1568)
    assert scalar(root,"SELECT DisplayName FROM `User` WHERE UserID=71")=='outer uncommitted'
    root.rollback()
    assert scalar(root,"SELECT DisplayName FROM `User` WHERE UserID=71")=='Fictional Owner'
    assert state(root) == before
    assert rows(root,"SELECT ReasonCode FROM AuditEvent WHERE AttemptedOperationReference='large'") == (('OVERPAYMENT',),)
    print('PASS validation, whole overpayment rejection, owner/missing privacy, selected role and execute-only grants')


def partial(root, runtime):
    # Even a runtime session changing its timezone and timestamp cannot backdate a posting.
    rows(runtime,"SET time_zone='-05:00',timestamp=946684800")
    start = scalar(root,'SELECT UTC_TIMESTAMP(6)')
    # A child trigger exercises the public correlation function independently
    # of the procedure and completion trigger. No production test hook.
    rows(root,'CREATE TABLE child_probe (OperationID BIGINT, ContextID BINARY(16))')
    rows(root,"""CREATE TRIGGER test_child AFTER INSERT ON Repayment FOR EACH ROW
                 INSERT INTO child_probe VALUES (NEW.OperationID,fn_action_context())""")
    receipt = post(runtime,'250.00','pay-1')
    assert scalar(runtime,'SELECT @ml_context') is None
    assert rows(root,"""SELECT p.ContextID=e.ContextID FROM child_probe p JOIN AuditEvent e USING(OperationID)
                        WHERE e.EventType='RepaymentPosted'""")==((1,),)
    rows(root,'DROP TRIGGER test_child')
    rows(root,'DROP TABLE child_probe')
    finish = scalar(root,'SELECT UTC_TIMESTAMP(6)')
    assert start <= scalar(root,'SELECT PostedAt FROM Repayment WHERE LoanID=4101') <= finish
    assert scalar(runtime,'SELECT @@time_zone') == '-05:00'
    rows(runtime,"SET timestamp=DEFAULT,time_zone='+00:00'")
    b = body(receipt)
    assert b['amount']=='250.00' and b['outstandingAfter']=='350.00' and b['loanState']=='Active'
    assert b['allocations']==[{'installmentNumber':1,'amount':'200.00'},{'installmentNumber':2,'amount':'50.00'}]
    assert independent_balance(root,4101) == ((0,150,200),250,350)
    assert scalar(root,"SELECT COUNT(*) FROM AuditEvent WHERE EventType='LoanCompleted'")==0
    assert scalar(root,"SELECT ObservedCondition FROM Loan WHERE LoanID=4101")=='Delinquent'
    snapshot = state(root)
    assert post(runtime,'250','pay-1')==receipt
    rejected(lambda: post(runtime,'249.99','pay-1'),1644,'conflict')
    rejected(lambda: post(runtime,'250','pay-1',loan=4102),1644,'conflict')
    rejected(lambda: post(runtime,'250','pay-1',actor=72),1644,'unavailable')
    rows(root,"UPDATE `User` SET AccountStatus='Inactive' WHERE UserID=71")
    rejected(lambda: post(runtime,'250','pay-1'),1644,'denied')
    rows(root,"UPDATE `User` SET AccountStatus='Active' WHERE UserID=71")
    rows(root,"UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=71")
    rows(root,"DELETE FROM RolePermission WHERE RoleCode='Borrower' AND PermissionCode='repayment.post'")
    rejected(lambda: post(runtime,'250','pay-1'),1644,'denied')
    rows(root,"INSERT INTO RolePermission VALUES ('Borrower','repayment.post','OWN')")
    assert post(runtime,'250','pay-1')==receipt and state(root)==snapshot
    # An accepted legacy funding operation already occupies this caller's key space.
    rows(root,"INSERT INTO OperationReceipt (CallerUserID,OperationReference,ActionCode,ReceiptSnapshot) "
              "VALUES (71,'funding-key','CommitFunding','fixture')")
    rejected(lambda: post(runtime,'1','funding-key'),1644,'conflict')
    print('PASS $250 -> $200 + $50; independent remainders 0/150/200, paid 250, outstanding 350, completions 0')
    print('PASS byte-identical retry, conflicts by amount/target/action, inactive and revoked-permission replay denied')
    return receipt


def interrupted(root, sock, runtime):
    supplied=bytes.fromhex('112233445566778899aabbccddeeff00')
    rows(runtime,'SET @ml_context=UNHEX(%s)',(supplied.hex(),))
    second=post(runtime,'150','pay-2')
    assert scalar(runtime,'SELECT @ml_context')==supplied
    assert scalar(root,"SELECT ContextID FROM AuditEvent WHERE EventType='RepaymentPosted' AND SubjectKey='4101/2'")==supplied
    assert post(runtime,'150','pay-2')==second and scalar(runtime,'SELECT @ml_context')==supplied
    rejected(lambda: post(runtime,'149.99','pay-2'),1644,'conflict')
    assert scalar(runtime,'SELECT @ml_context')==supplied
    rows(runtime,'SET @ml_context=NULL')
    print('PASS child trigger used the posting context; restored absent/supplied context on success, replay and failure')
    expected = state(root)
    # Test-only DDL on the private schema, reached after the real completion
    # trigger. Expose a named marker only if the uncommitted completion exists.
    rows(root,"""CREATE TRIGGER test_pause AFTER INSERT ON RepaymentAllocation FOR EACH ROW
                 FOLLOWS trg_allocation_after_insert BEGIN
                 IF NEW.LoanID=4101 AND EXISTS(SELECT 1 FROM Loan WHERE LoanID=4101 AND LoanState='Repaid')
                    AND EXISTS(SELECT 1 FROM AuditEvent WHERE SubjectKey='4101' AND EventType='LoanCompleted') THEN
                    DO GET_LOCK('repayment-test-arrived',0);
                    DO GET_LOCK('repayment-test-gate',20);
                 END IF; END""")
    assert scalar(root,"SELECT GET_LOCK('repayment-test-gate',0)")==1
    with closing(connect(sock,RUNTIME,DB)) as worker, ThreadPoolExecutor(1) as pool:
        conn_id=worker.thread_id()
        future=pool.submit(post,worker,'200','killed')
        wait_until(lambda: scalar(root,"SELECT IS_USED_LOCK('repayment-test-arrived')")==conn_id)
        assert state(root)==expected
        rows(root,f'KILL CONNECTION {int(conn_id)}')
        try:
            future.result(timeout=10)
        except pymysql.OperationalError as e:
            assert e.args[0] in (2006,2013),e
        else:
            raise AssertionError('Killed CALL returned success')
        wait_until(lambda: scalar(root,"SELECT IS_USED_LOCK('repayment-test-arrived')") is None)
    rows(root,"DO RELEASE_LOCK('repayment-test-gate')")
    rows(root,'DROP TRIGGER test_pause')
    with closing(connect(sock,'root',DB)) as recovered:
        assert state(recovered)==expected
    print(f'PASS KILL CONNECTION {conn_id} after uncommitted final allocation, Repaid transition and LoanCompleted; '
          'fresh connection matched all before-state rows, prior $400 retained')
    rows(root,"""CREATE TRIGGER test_fail BEFORE INSERT ON AuditEvent FOR EACH ROW BEGIN
                 IF NEW.EventType='RepaymentPosted' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Injected audit failure';
                 END IF; END""")
    rejected(lambda: post(runtime,'200','final'),1644,'Injected audit failure')
    rows(root,'DROP TRIGGER test_fail')
    assert state(root)==expected and scalar(runtime,'SELECT @ml_context') is None
    assert scalar(root,"SELECT COUNT(*) FROM AuditEvent WHERE EventType='TransactionFailed' AND AttemptedOperationReference='final'")==1
    print('PASS failed posting audit rolled back final allocation, trigger audit, loan change, receipt and journal')


def wait_until(predicate):
    deadline=time.monotonic()+10
    while not predicate():
        if time.monotonic()>=deadline:
            raise AssertionError('Timed out waiting for database synchronization')
        time.sleep(.025)


def finish(root, runtime, first):
    final=post(runtime,'200','final')
    assert body(final)['loanState']=='Repaid' and independent_balance(root,4101)==((0,0,0),600,0)
    expected=state(root)
    assert post(runtime,'200.00','final')==final and post(runtime,'250','pay-1')==first
    rejected(lambda: post(runtime,'.01','closed'),1644)
    rejected(lambda: post(runtime,'0.01','closed'),1644,'already settled')
    assert state(root)==expected
    assert rows(root,"""SELECT l.CompletedAt=r.PostedAt AND l.LastEvaluatedAt=r.PostedAt,
                 l.ObservedCondition, c.ServiceActor,c.InitiatingUserID,c.ActorUserID,c.ActingRoleCode,
                 c.ContextID=p.ContextID,c.TechnicalAccount=p.TechnicalAccount,p.ActorUserID,p.ActingRoleCode
                 FROM AuditEvent c JOIN AuditEvent p USING(OperationID) JOIN Repayment r USING(OperationID)
                 JOIN Loan l USING(LoanID) WHERE c.EventType='LoanCompleted' AND p.EventType='RepaymentPosted'""")==(
                    (1,'Current','RepaymentCompletion',71,None,None,1,1,71,'Borrower'),)
    assert rows(root,"SELECT EventType,COUNT(*) FROM AuditEvent WHERE Outcome='Success' GROUP BY EventType ORDER BY EventType")==(
        ('DelinquencyChanged',1),('LoanCompleted',1),('RepaymentPosted',3))
    assert independent_balance(root,4102)==((200,200,200),0,600)
    if scalar(root,"SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='LoanHistory'"):
        contexts=rows(root,"""SELECT CorrelationID FROM LoanHistory WHERE LoanID=4101 AND LoanState='Repaid'
                      UNION ALL SELECT CorrelationID FROM RepaymentHistory WHERE LoanID=4101 AND RepaymentNumber=3
                      UNION ALL SELECT CorrelationID FROM RepaymentAllocationHistory WHERE LoanID=4101 AND RepaymentNumber=3
                      UNION ALL SELECT ContextID FROM AuditEvent JOIN OperationReceipt USING(OperationID)
                                WHERE OperationReference='final' AND Outcome='Success'""")
        assert len(contexts)==5 and len(set(contexts))==1
        print('PASS integrated temporal capture: final loan, payment, allocation and both success events share one context')
    for sql in ("UPDATE LoanRequest SET Principal=601 WHERE RequestID=101",
                "UPDATE Loan SET ActivatedAt=UTC_TIMESTAMP() WHERE LoanID=4101",
                "UPDATE Loan SET CompletedAt=UTC_TIMESTAMP() WHERE LoanID=4101",
                "UPDATE Loan SET LoanState='Active',CompletedAt=NULL WHERE LoanID=4101",
                "UPDATE Installment SET DueDate=UTC_DATE() WHERE LoanID=4101 AND InstallmentNumber=1",
                "DELETE FROM Installment WHERE LoanID=4101", "UPDATE Repayment SET Amount=249 WHERE LoanID=4101",
                "DELETE FROM Repayment WHERE LoanID=4101", "UPDATE RepaymentAllocation SET AllocatedPrincipal=1 WHERE LoanID=4101",
                "DELETE FROM RepaymentAllocation WHERE LoanID=4101",
                "UPDATE OperationReceipt SET ReceiptSnapshot='changed' WHERE OperationReference='final'",
                "DELETE FROM OperationReceipt WHERE OperationReference='final'"):
        rejected(lambda: rows(root,sql),1644)
    rejected(lambda: rows(root,"INSERT INTO Installment VALUES(4101,4,UTC_DATE(),1)"),1644)
    assert state(root)==expected
    print('PASS restricted owner posted $150 + $200; paid 600, outstanding 0; 3 posting audits, 1 completion, '
          'correct initiator/context/time; exact replay after settlement; immutable loan, schedule, events and receipts')


def race(root, sock, requests):
    # Hold the existing policy mutex until both independent CALLs are waiting
    # inside InnoDB. This proves overlap without assuming thread scheduling.
    with closing(connect(sock,RUNTIME,DB)) as a, closing(connect(sock,RUNTIME,DB)) as b, ThreadPoolExecutor(2) as pool:
        root.begin()
        rows(root,"SELECT RoleCode FROM `Role` WHERE RoleCode='Administrator' FOR UPDATE")
        threads=(a.thread_id(),b.thread_id())
        jobs=[pool.submit(post,c,amount,ref,4102) for c,(amount,ref) in zip((a,b),requests)]
        try:
            wait_until(lambda: scalar(root,"""SELECT COUNT(DISTINCT t.PROCESSLIST_ID)
                FROM performance_schema.data_lock_waits w JOIN performance_schema.threads t
                ON t.THREAD_ID=w.REQUESTING_THREAD_ID WHERE t.PROCESSLIST_ID IN (%s,%s)""",threads)==2)
        finally:
            root.commit()
        outcomes=[]
        for job in jobs:
            try:
                outcomes.append(job.result(timeout=10))
            except pymysql.MySQLError as e:
                assert e.args[0]==1644,e
                outcomes.append(e.args[1])
        print(f'  observed both posting connections {threads} waiting in InnoDB')
        return outcomes


def concurrency(root,sock,runtime):
    a,b=race(root,sock,[('250','parallel'),('250.00','parallel')])
    assert isinstance(a,bytes) and a==b and independent_balance(root,4102)==((0,150,200),250,350)
    outcomes=race(root,sock,[('300','race-a'),('300','race-b')])
    assert sum(isinstance(r,bytes) for r in outcomes)==1 and 'Payment exceeds outstanding principal' in outcomes
    assert independent_balance(root,4102)==((0,0,50),550,50)
    outcomes=race(root,sock,[('1','different'),('2','different')])
    assert sum(isinstance(r,bytes) for r in outcomes)==1 and 'Operation reference conflict' in outcomes
    for ref in ('parallel','different'):
        assert scalar(root,"""SELECT COUNT(*) FROM OperationReceipt JOIN AuditEvent USING(OperationID)
                           WHERE OperationReference=%s AND EventType='RepaymentPosted'""",(ref,))==1
    assert body(post(runtime,'1','parallel',loan=4103,actor=72))['outstandingAfter']=='599.00'
    assert scalar(root,"SELECT ObservedCondition FROM Loan WHERE LoanID=4103")=='Delinquent'
    assert body(post(runtime,'199','clear-overdue',loan=4103,actor=72))['outstandingAfter']=='400.00'
    assert rows(root,"SELECT LoanState,ObservedCondition FROM Loan WHERE LoanID=4103")==(('Active','Current'),)
    assert rows(root,"""SELECT OldValue,NewValue FROM AuditChange JOIN AuditEvent USING(AuditEventID)
                      WHERE FieldName='ObservedCondition' AND SubjectKey='4103' ORDER BY AuditEventID""")==(
                        ('Current','Delinquent'),('Delinquent','Current'))
    print('PASS clearing the only overdue installment leaves $400 future principal, Active/Current')
    print('PASS concurrent exact replay, concurrent conflicting reuse, $300/$300 against $350 -> one post, $50 remaining; caller-scoped keys')


def integrity(root,runtime):
    first=body(post(runtime,'0.01','penny',loan=4104))
    assert first['allocations']==[{'installmentNumber':1,'amount':'0.01'}]
    before=state(root)
    # Loan 4104 has no payment #2. #2 on a different loan cannot supply that FK.
    rejected(lambda: rows(root,"INSERT INTO RepaymentAllocation VALUES (4104,2,1,.01)"),1452)
    rejected(lambda: rows(root,"INSERT INTO RepaymentAllocation VALUES (4104,1,2,.01)"),1644,'exceeds')
    assert state(root)==before
    # Distinguish over-credit to an installment from over-credit to a payment.
    root.begin()
    rows(root,"INSERT INTO OperationReceipt (CallerUserID,OperationReference,ActionCode) VALUES (71,'bad-alloc','PostRepayment')")
    rows(root,"INSERT INTO Repayment (LoanID,RepaymentNumber,OperationID,Amount) VALUES(4104,2,LAST_INSERT_ID(),20.00)")
    rejected(lambda: rows(root,"INSERT INTO RepaymentAllocation VALUES(4104,2,1,16.66)"),1644,'exceeds')
    root.rollback()
    assert state(root)==before
    final=body(post(runtime,'99.99','pennies',loan=4104))
    assert [a['amount'] for a in final['allocations']]==['16.65','16.66','16.66','16.66','16.66','16.70']
    assert independent_balance(root,4104)==((0,0,0,0,0,0),100,0)
    print('PASS six-installment cent reconciliation, cross-loan FK and excess allocation rejected')


def legacy(root, script, sock, manifest):
    # The historical seed has its own empty-database safety check. Build its
    # allowed fixture DB on this private server to exercise pre-upgrade bytes.
    db='micro_lending_midterm_test'
    rows(root,f'CREATE DATABASE {db} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci')
    seed = ROOT/'database/04_seed/020_midterm_sample_data.sql'
    for path in manifest:
        if path == FRAGMENT:
            script(seed,db)
        if path != 'database/00_create_database.sql':
            script(ROOT/path,db)
    if FRAGMENT not in manifest:
        script(seed,db)
        script(ROOT/FRAGMENT,db)
    rows(root,f"GRANT EXECUTE ON PROCEDURE {db}.sp_post_repayment TO '{RUNTIME}'@'localhost'")
    with closing(connect(sock,RUNTIME,db)) as runtime:
        original=scalar(root,f"SELECT ReceiptSnapshot FROM {db}.OperationReceipt WHERE OperationID=2002")
        assert post(runtime,'250','pay-501-2',loan=501,actor=1)==original
        assert body(post(runtime,'0.01','next',loan=501,actor=1))['outstandingAfter']=='549.99'
    print('PASS installed on populated historical seed; original receipt replayed verbatim and next cent posted')


def main():
    with tempfile.TemporaryDirectory(prefix='repay-',dir='/private/tmp' if sys.platform=='darwin' else None) as tmp:
        with server(Path(tmp)) as (sock,script), closing(connect(sock)) as root:
            manifest=[p for p in (ROOT/'database/manifest.txt').read_text().splitlines() if p and not p.startswith('#')]
            for path in manifest:
                script(ROOT/path,None if path=='database/00_create_database.sql' else DB)
            if FRAGMENT not in manifest:
                script(ROOT/FRAGMENT,DB)
            root.select_db(DB)
            script(ROOT/'tests/repayments/seed.sql',DB)
            rows(root,f"CREATE USER '{RUNTIME}'@'localhost'")
            rows(root,f"GRANT EXECUTE ON PROCEDURE {DB}.sp_post_repayment TO '{RUNTIME}'@'localhost'")
            with closing(connect(sock,RUNTIME,DB)) as runtime:
                print('MySQL',scalar(root,'SELECT VERSION()'),'on a private socket with TCP disabled')
                for line, in rows(runtime,'SHOW GRANTS'):
                    print(line)
                schedule=rows(root,'SELECT * FROM Installment ORDER BY 1,2')
                permission_and_money(root,runtime)
                first=partial(root,runtime)
                interrupted(root,sock,runtime)
                finish(root,runtime,first)
                concurrency(root,sock,runtime)
                integrity(root,runtime)
                assert rows(root,'SELECT * FROM Installment ORDER BY 1,2')==schedule
            legacy(root,script,sock,manifest)
    print('PASS repayment command on disposable MySQL')


if __name__=='__main__':
    main()
