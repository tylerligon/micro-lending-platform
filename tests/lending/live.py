"""Exercise the feature through its trusted gateway on a fresh socket-only MySQL instance."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier, Event
import json
import secrets
import sys
import tempfile
import time

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'app'), str(ROOT/'tests/reporting')]
from lending import FrozenMoney, Lending, LendingError, dispatch_lending, _call
from live_quarterly import connect, rows, server
from fixtures import seed_pending, seed_users

DB = 'micro_lending_dev'
FRAGMENT = 'database/02_programmability/036_lending.sql'


def scalar(conn, sql, args=()):
    return rows(conn, sql, args)[0][0]


def denied(call, code):
    try:
        call()
    except LendingError as e:
        assert e.code == code, (e.code, code)
        return
    raise AssertionError(f'Expected {code}')


def access_denied(conn, sql, expected):
    try:
        rows(conn, sql)
    except pymysql.MySQLError as e:
        assert e.args[0] == expected, e.args
        return
    raise AssertionError('Expected SQL denial')


def review(s, req, decision='Approve', actor=5, role='Administrator', version=2):
    return dispatch_lending(s,'POST',f'/requests/{req}/review',actor,role,
                            {'decision':decision,'expectedVersion':version,'reason':'Class review'}, {})[1]


def pledge(s, req, amount, key, actor=3):
    return s.decision(actor,'Lender',req,'CommitFunding',amount=amount,reference=key)['ReceiptSnapshot']


def cancel(s, req, actor=5, role='Administrator', version=3):
    return dispatch_lending(s,'POST',f'/requests/{req}/cancel',actor,role,
                            {'expectedVersion':version,'reason':'Class cancellation'}, {})[1]


def listings(s, actor=3, **filters):
    return dispatch_lending(s,'GET','/fundable-requests',actor,'Lender',filters,{})[1]['items']


def check_review(root, s):
    seed_pending(root,s.money,101,1)
    seed_pending(root,s.money,102,2)
    seed_pending(root,s.money,103,1,state='Submitted')
    seed_pending(root,s.money,104,2,state='Rejected',affordable=False)
    denied(lambda: review(s,101,actor=3,role='Lender'),'ROLE_REQUIRED')
    denied(lambda: review(s,101,version=1),'STALE_VERSION')
    denied(lambda: review(s,103),'INVALID_STATE')
    denied(lambda: review(s,104),'INVALID_STATE')
    result = review(s,101)
    assert result['RequestState']=='OpenFunding'
    assert rows(root,"""SELECT TIMESTAMPDIFF(MICROSECOND,DecidedAt,FundingDeadlineAt),AdministratorID,Reason
                        FROM RequestEvaluation JOIN LoanRequest USING(RequestID) WHERE Decision='Approve'""")==(
                        (14*86400*1000000,5,'Class review'),)
    assert review(s,102,'Reject')['RequestState']=='Rejected'
    rejected = rows(root,"SELECT Decision,Reason,TerminalReason FROM RequestEvaluation JOIN LoanRequest USING(RequestID) WHERE RequestID=102 AND Decision IS NOT NULL")
    assert rejected==(('Reject','Class review','Class review'),)
    denied(lambda: pledge(s,102,'1','closed'),'INVALID_STATE')
    # Public projection and self/role boundaries on reads.
    visible = listings(s)
    assert [r['RequestID'] for r in visible]==[101]
    assert set(visible[0])=={'RequestID','PublicAlias','Purpose','Principal','PendingTotal','RemainingAmount',
                            'InstallmentCount','LargestInstallment','ApprovedAt','FundingDeadlineAt'}
    assert not listings(s,actor=1) and not listings(s,minPrincipal='600.01') and not listings(s,installmentCount='6')
    denied(lambda: dispatch_lending(s,'GET','/me/requests/101',2,'Borrower',{},{}),'ROLE_REQUIRED')
    owner = dispatch_lending(s,'GET','/me/requests/101',1,'Borrower',{}, {})[1]
    assert [v['Result'] for v in owner['evaluations']]==['Pass','Pass'] and owner['request']['BorrowerID']==1
    # Unfinished preparations are valid only inside the same enclosing transaction.
    with closing(s.connect()) as cx:
        rows(cx,"SET time_zone='+00:00',@ml_context=UUID_TO_BIN(UUID())")
        cx.begin()
        rows(cx,"CALL sp_prepare_lending(3,'Lender',101,'CommitFunding',NULL,'1','aborted')")
        cx.rollback()
        access_denied(cx,"CALL sp_commit_funding('1000.00','0.00',REPEAT('x',40))",1305)
    print('PASS AC-05/06 seeded review, deadline exactly 14 days, rejection, unauthorized and out-of-order decisions, scoped fields/filters')


def check_funding(root, s):
    early = pledge(s,101,'350','early')
    assert rows(root,"SELECT COUNT(*) FROM Loan WHERE RequestID=101")==((0,),)
    for amount, code in [('250.01','CAPACITY_EXCEEDED'),('0','INVALID_INPUT'),('-1','INVALID_INPUT'),
                         ('0.001','INVALID_INPUT'),('1e2','INVALID_INPUT')]:
        denied(lambda: pledge(s,101,amount,'invalid'),code)
    denied(lambda: pledge(s,101,'1','self',1),'SELF_FUNDING')
    denied(lambda: pledge(s,101,'349.99','early'),'OPERATION_CONFLICT')
    denied(lambda: pledge(s,102,'350','early'),'OPERATION_CONFLICT')
    denied(lambda: pledge(s,999999,'350','early'),'OPERATION_CONFLICT')
    second = pledge(s,101,'100','second')
    row = listings(s)[0]
    assert row['PendingTotal']=='450.00' and row['RemainingAmount']=='150.00'
    denied(lambda: pledge(s,101,'150.01','over'),'CAPACITY_EXCEEDED')
    last = pledge(s,101,'150','last',4)
    assert rows(root,"SELECT Amount,CommitmentState FROM FundingCommitment WHERE RequestID=101 ORDER BY CommitmentID")==(
        (350,'Applied'),(100,'Applied'),(150,'Applied'))
    assert rows(root,"SELECT ScheduledPrincipal FROM Installment JOIN Loan USING(LoanID) WHERE RequestID=101 ORDER BY InstallmentNumber")==((200,),(200,),(200,))
    assert json.loads(last.split(b'\n')[1])['pendingTotal']=='0.00'
    assert pledge(s,101,'350.00','early')==early and pledge(s,101,'100.00','second')==second and pledge(s,101,'150','last',4)==last
    denied(lambda: pledge(s,101,'1','another'),'INVALID_STATE')
    stmt = dispatch_lending(s,'GET','/me/contributions',3,'Lender',{}, {})[1]
    assert len(stmt['commitments'])==2 and stmt['totals'][0]['OwnTotal']=='450.00' and len(stmt['loans'])==1
    assert stmt['loans'][0]['Principal']=='600.00' and stmt['loans'][0]['OutstandingPrincipal']=='600.00'
    assert scalar(root,"SELECT COUNT(*) FROM AuditEvent WHERE EventType='CommitmentAccepted'")==3
    assert scalar(root,"SELECT COUNT(*) FROM AuditEvent WHERE EventType='LoanActivated'")==1
    print('PASS AC-07/08/15 $350 + $100 + $150, one $600 loan, three $200 installments, $450 own total, exact receipt replay')


def main():
    with tempfile.TemporaryDirectory(prefix='lending-', dir='/tmp') as directory:
        with server(Path(directory)) as (sock,script), closing(connect(sock)) as root:
            manifest=[line for line in (ROOT/'database/manifest.txt').read_text().splitlines() if line and not line.startswith('#')]
            # Independent workstream. The integration suite owns the final whole-database census.
            for path in manifest:
                if '/05_validation/' in path:
                    continue
                script(ROOT/path, None if path.endswith('00_create_database.sql') else DB)
            if FRAGMENT not in manifest:
                script(ROOT/FRAGMENT,DB)
            root.select_db(DB)
            for user in ('lending_gateway','lending_expirer'):
                rows(root,f"CREATE USER '{user}'@'localhost'")
            script(ROOT/'database/lending_grants.sql',DB)
            money = FrozenMoney('lendtest',secrets.token_bytes(32))
            def client(user):
                return pymysql.connect(unix_socket=str(sock),user=user,database=DB,autocommit=True,binary_prefix=True)
            s = Lending(lambda: client('lending_gateway'), money)
            worker = Lending(lambda: client('lending_expirer'))
            with closing(client('lending_gateway')) as runtime:
                for sql in ('SELECT * FROM LoanRequest','UPDATE Installment SET ScheduledPrincipal=3','SELECT * FROM OperationReceipt'):
                    access_denied(runtime,sql,1142)
                for sql in ('CALL sp_lending_evaluate(NULL,NULL,NULL,NULL,NULL,@a,@b)','CALL sp_expire_request(101)'):
                    access_denied(runtime,sql,1370)
            print('MySQL',scalar(root,'SELECT VERSION()'),'on private Unix socket, TCP disabled; gateway has EXECUTE only')
            seed_users(root)
            check_review(root,s)
            check_funding(root,s)
            extended(root,s,worker)


def check_eligibility(root, s, worker):
    seed_pending(root,s.money,201,7,income='200.00')
    seed_pending(root,s.money,202,7,principal='100.00')
    # Test owner places a tentative marker in the action transaction. Its absence
    # proves the historical failed check committed in a separate transaction.
    rows(root,"CREATE TABLE test_denied_action (id INT PRIMARY KEY)")
    rows(root,"SET time_zone='+00:00', @ml_context=UUID_TO_BIN(UUID())")
    root.begin()
    rows(root,'INSERT INTO test_denied_action VALUES(1)')
    prep=_call(root,'sp_prepare_lending',5,'Administrator',201,'ApproveRequest',2,None,None)[0][0]
    token=scalar(root,'SELECT LOWER(HEX(@ml_context))')
    cipher=s.money.encrypt(format(prep['Burden'],'.2f'),'RequestEvaluation',f'201/Review/{token}','PlatformBurdenCipher')
    assert _call(root,'sp_review_request','200.00','0.00',cipher,'Class review')[0][0]=={'Denied':'AFFORDABILITY_FAIL'}
    root.commit()
    rows(root,'SET @ml_context=NULL')
    assert scalar(root,'SELECT COUNT(*) FROM test_denied_action')==0
    rows(root,'DROP TABLE test_denied_action')
    assert rows(root,"SELECT Result,Decision,AffordabilityPass,NoDelinquencyPass FROM RequestEvaluation WHERE RequestID=201 ORDER BY EvaluationID")==(
        ('Pass',None,1,1),('Fail',None,0,1))
    cancel(s,202,version=2)
    assert review(s,201)['RequestState']=='OpenFunding'
    pledge(s,201,'1','initial-201')
    seed_pending(root,s.money,203,7,principal='100.00')
    assert 201 not in [i['RequestID'] for i in listings(s)]
    denied(lambda: pledge(s,201,'1','later-201'),'AFFORDABILITY_FAIL')
    assert rows(root,"SELECT Reason,Decision,AffordabilityPass FROM RequestEvaluation WHERE RequestID=201 AND EvaluationKind='Funding' ORDER BY AttemptNumber")==(
        (None,None,1),(None,None,0))
    assert rows(root,"SELECT AdministratorID,Decision,Reason,DecidedAt FROM RequestEvaluation WHERE RequestID=201 AND EvaluationKind='Review' AND Result='Fail'")==((5,None,None,None),)
    denied(lambda: dispatch_lending(s,'POST','/requests/201/contributions',3,'Lender',{'amount':'1'},
                                    {'Idempotency-Key':'public-denial'}),'REQUEST_NOT_FUNDABLE')
    review(s,203,'Reject')
    pledge(s,201,'1','later-201')
    rows(root,"UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=7")
    assert 201 not in [i['RequestID'] for i in listings(s)]
    denied(lambda: pledge(s,201,'1','restricted'),'ACCOUNT_RESTRICTED')
    assert cancel(s,201,actor=7,role='Borrower')['ReleasedCount']==2
    assert scalar(root,"SELECT COUNT(*) FROM Loan WHERE RequestID=201")==0
    assert rows(root,"SELECT CommitmentState FROM FundingCommitment WHERE RequestID=201")== (('Released',),('Released',))
    rows(root,"UPDATE `User` SET AccountStatus='Active' WHERE UserID=7")
    # One cent below the largest installment is insufficient even with no other obligations.
    seed_pending(root,s.money,204,7,principal='100.00',income='33.33')
    denied(lambda: review(s,204),'AFFORDABILITY_FAIL')
    assert review(s,204,'Reject')['RequestState']=='Rejected'
    seed_pending(root,s.money,208,7,income='10000.00')
    review(s,208)
    pledge(s,208,'1','before-delinquency')
    assert 208 in [i['RequestID'] for i in listings(s)]
    seed_pending(root,s.money,205,7,income='200.00')
    # A stale Current loan with an unpaid installment due yesterday blocks review.
    rows(root,"INSERT INTO LoanRequest(RequestID,BorrowerID,Purpose,Principal,InstallmentCount,RequestState) VALUES(206,7,'Old loan',100,3,'Funded')")
    rows(root,"INSERT INTO Loan(RequestID,ActivatedAt,LastEvaluatedAt) VALUES(206,UTC_DATE()-INTERVAL 1 YEAR,UTC_TIMESTAMP())")
    loan=scalar(root,'SELECT LoanID FROM Loan WHERE RequestID=206')
    for i,amt in enumerate(('33.33','33.33','33.34'),1):
        rows(root,'INSERT INTO Installment VALUES(%s,%s,UTC_DATE()-INTERVAL %s DAY,%s)',(loan,i,4-i,amt))
    assert 208 not in [i['RequestID'] for i in listings(s)]
    denied(lambda: pledge(s,208,'1','stale-current'),'DELINQUENCY_PRESENT')
    assert scalar(root,"SELECT SUM(Amount) FROM FundingCommitment WHERE RequestID=208")==1
    # Simultaneous RQ-01 population includes Draft, Submitted, PendingReview,
    # Rejected, Funded, Cancelled, expired/overdue-open, restricted and delinquent.
    rows(root,"INSERT INTO LoanRequest(RequestID,BorrowerID,Purpose,Principal,InstallmentCount) VALUES(210,8,'Draft fixture',101,3)")
    for req,owner,principal,term in ((211,1,'600.00',3),(212,8,'300.00',6),(213,2,'600.00',3),(214,8,'600.00',3)):
        seed_pending(root,s.money,req,owner,principal=principal,term=term)
        review(s,req)
    rows(root,"UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=2")
    rows(root,"UPDATE LoanRequest SET FundingDeadlineAt=UTC_TIMESTAMP(6)-INTERVAL 1 DAY WHERE RequestID=214")
    pledge(s,212,'10','mixed-list-repeat')
    assert [r['RequestID'] for r in listings(s)]==[211,212]
    assert [r['RequestID'] for r in listings(s,minPrincipal='300.00',maxPrincipal='300.00',installmentCount='6')]==[212]
    assert [r['RequestID'] for r in listings(s,actor=1)]==[212]
    assert worker.expire(214)['RequestState']=='Expired'
    assert [r['RequestID'] for r in listings(s)]==[211,212]
    rows(root,"UPDATE `User` SET AccountStatus='Active' WHERE UserID=2")
    for req in (211,212,213):
        cancel(s,req)
    print('PASS AC-06 mixed listing exactly [211, 212], inclusive $300/six-term filter [212], participant included, all private fields excluded')
    cancel(s,208)
    denied(lambda: review(s,205),'DELINQUENCY_PRESENT')
    assert rows(root,"SELECT AffordabilityPass,NoDelinquencyPass FROM RequestEvaluation WHERE RequestID=205 AND EvaluationKind='Review'")==((0,0),)
    # Corrupted/falsely rebound frozen inputs fail closed, without retaining an eligibility result.
    seed_pending(root,s.money,207,8)
    bad=FrozenMoney('lendtest',secrets.token_bytes(32))
    denied(lambda: review(Lending(s.connect,bad),207),'CIPHER_INVALID')
    assert scalar(root,"SELECT COUNT(*) FROM RequestEvaluation WHERE RequestID=207")==1
    print('PASS live exposure, $33.33/$33.34 affordability boundary, blocked funding retained, stale Current delinquency, restriction, restricted-owner release, GCM authentication')


def check_calendar(root,s,worker):
    # Replace only the clock function on the private server. There is no test
    # date parameter or caller-settable clock in the installed fragment.
    rows(root,"CREATE TABLE fixture_clock (instant DATETIME(6) NOT NULL)")
    rows(root,"INSERT INTO fixture_clock VALUES('2028-01-31 11:12:13.123456')")
    rows(root,'DROP FUNCTION fn_lending_now')
    rows(root,'CREATE FUNCTION fn_lending_now() RETURNS DATETIME(6) READS SQL DATA RETURN (SELECT instant FROM fixture_clock)')
    seed_pending(root,s.money,301,8,principal='100.00',income='10000.00')
    review(s,301)
    pledge(s,301,'100','calendar')
    sched = rows(root,"SELECT DueDate,ScheduledPrincipal FROM Loan JOIN Installment USING(LoanID) WHERE RequestID=301 ORDER BY InstallmentNumber")
    assert [(str(d),str(a)) for d,a in sched]==[('2028-02-29','33.33'),('2028-03-31','33.33'),('2028-04-30','33.34')]
    access_denied(root,"UPDATE Installment SET DueDate='2030-01-01' WHERE LoanID=(SELECT LoanID FROM Loan WHERE RequestID=301)",1644)
    access_denied(root,"DELETE FROM Installment WHERE LoanID=(SELECT LoanID FROM Loan WHERE RequestID=301)",1644)
    access_denied(root,"UPDATE RequestEvaluation SET Reason='replace' WHERE RequestID=301 AND EvaluationKind='Review'",1644)
    access_denied(root,"UPDATE FundingCommitment SET Amount=1 WHERE RequestID=301",1644)
    seed_pending(root,s.money,302,8)
    review(s,302)
    deadline=scalar(root,'SELECT FundingDeadlineAt FROM LoanRequest WHERE RequestID=302')
    rows(root,'UPDATE fixture_clock SET instant=%s',(deadline-timedelta(microseconds=1),))
    denied(lambda: worker.expire(302),'INVALID_STATE')
    partial=pledge(s,302,'1','before-deadline')
    # Hold the same policy lock as a real writer. Confirm a second session is
    # waiting before moving T to the deadline and releasing it.
    root.begin()
    rows(root,"CALL sp_lock_policy()")
    with ThreadPoolExecutor(max_workers=1) as pool:
        blocked=pool.submit(pledge,s,302,'599','wait-deadline')
        try:
            until=time.monotonic()+5
            while not scalar(root,"SELECT COUNT(*) FROM performance_schema.data_lock_waits"):
                assert time.monotonic()<until, 'Funding writer did not reach the lock'
                time.sleep(.01)
            rows(root,'UPDATE fixture_clock SET instant=%s',(deadline,))
            root.commit()
        finally:
            root.rollback()
        denied(lambda: blocked.result(timeout=5),'DEADLINE_REACHED')
    denied(lambda: pledge(s,302,'599','at-deadline'),'DEADLINE_REACHED')
    denied(lambda: cancel(s,302),'DEADLINE_REACHED')
    assert all(r['RequestID']!=302 for r in listings(s))
    assert worker.expire(None)['ReleasedCount']==1
    assert worker.expire(None) is None
    assert pledge(s,302,'1','before-deadline')==partial
    assert rows(root,"SELECT RequestState,CommitmentState,ReleasedAt FROM LoanRequest JOIN FundingCommitment USING(RequestID) WHERE RequestID=302")==(
        ('Expired','Released',deadline),)
    assert scalar(root,"SELECT COUNT(*) FROM Loan WHERE RequestID=302")==0
    # Jan 31 in a nonleap year as well. Independent six-month cent reconciliation.
    rows(root,"UPDATE fixture_clock SET instant='2029-01-31 01:02:03'")
    seed_pending(root,s.money,303,2,principal='100.00',term=6)
    review(s,303)
    pledge(s,303,'100','six-calendar')
    assert rows(root,"SELECT GROUP_CONCAT(DATE_FORMAT(DueDate,'%m-%d') ORDER BY InstallmentNumber), SUM(ScheduledPrincipal),MAX(ScheduledPrincipal) FROM Loan JOIN Installment USING(LoanID) WHERE RequestID=303")==(
        ('02-28,03-31,04-30,05-31,06-30,07-31',100,Decimal('16.70')),)
    # Restore the wall clock before other contention scenarios.
    rows(root,'UPDATE fixture_clock SET instant=UTC_TIMESTAMP(6)')
    print('PASS AC-09 cancellation/expiry, deadline minus 1 microsecond/exact deadline; Jan 31 leap/nonleap schedules, immutable dates/amounts, six-term remainder')


def check_rollback(root,s):
    seed_pending(root,s.money,401,8)
    review(s,401)
    pledge(s,401,'350','rollback-base')
    def snapshot():
        tables = ('OperationReceipt','FundingCommitment','Loan','Installment','QuarterlyChange',
                  'RequestEvaluation','LoanRequest','LoanHistory','InstallmentHistory','RequestEvaluationHistory',
                  'LoanRequestHistory','FundingCommitmentHistory','AuditChange')
        return [rows(root,f'SELECT * FROM {t} ORDER BY 1,2') for t in tables]+[
            rows(root,"SELECT * FROM AuditEvent WHERE Outcome='Success' ORDER BY AuditEventID")]
    before=snapshot()
    rows(root,"""CREATE TRIGGER test_schedule_failure BEFORE INSERT ON Installment FOR EACH ROW
                 BEGIN IF NEW.InstallmentNumber=2 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INTEGRITY_FAILURE'; END IF; END""")
    denied(lambda: pledge(s,401,'250','rollback-last',4),'INTEGRITY_FAILURE')
    assert before==snapshot()
    rows(root,'DROP TRIGGER test_schedule_failure')
    # Fail again after all changes, including Applied states and activation success, are tentative.
    rows(root,"""CREATE TRIGGER test_receipt_failure BEFORE UPDATE ON OperationReceipt FOR EACH ROW
                 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='INTEGRITY_FAILURE'""")
    denied(lambda: pledge(s,401,'250','rollback-last',4),'INTEGRITY_FAILURE')
    assert before==snapshot()
    rows(root,'DROP TRIGGER test_receipt_failure')
    final=pledge(s,401,'250','rollback-last',4)
    assert final==pledge(s,401,'250','rollback-last',4)
    assert rows(root,"SELECT COUNT(*),SUM(Amount) FROM FundingCommitment WHERE RequestID=401 AND CommitmentState='Applied'")==((2,600),)
    print('PASS AC-10 injected failure after Loan + first installment, then after tentative activation audit; both exact snapshots restored, original $350 preserved, retry activated once')


def race(*calls):
    barrier=Barrier(len(calls))
    def run(call):
        barrier.wait(10)
        try:
            return 'success',call()
        except LendingError as e:
            return 'denied',e.code
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(run,calls))


def check_races(root,s):
    for request,kind in ((501,'distinct'),(502,'same'),(503,'retry'),(504,'cancel')):
        seed_pending(root,s.money,request,8)
        review(s,request)
        pledge(s,request,'350',f'initial-{request}')
        first=lambda: pledge(s,request,'250',f'first-{request}')
        if kind=='cancel':
            second=lambda: cancel(s,request)
        else:
            second=lambda: pledge(s,request,'250',f'first-{request}' if kind=='retry' else f'next-{request}',4 if kind=='distinct' else 3)
        results=race(first,second)
        if kind=='retry':
            assert results[0]==results[1] and results[0][0]=='success',results
        else:
            assert sorted(k for k,_ in results)==['denied','success'],results
            assert [v for k,v in results if k=='denied'][0] in ('INVALID_STATE','STALE_VERSION'),results
        state=scalar(root,'SELECT RequestState FROM LoanRequest WHERE RequestID=%s',(request,))
        assert state in ('Funded','Cancelled')
        assert scalar(root,'SELECT COUNT(*) FROM Loan WHERE RequestID=%s',(request,))==(state=='Funded')
        assert rows(root,"SELECT CommitmentState,COUNT(*),SUM(Amount) FROM FundingCommitment WHERE RequestID=%s GROUP BY CommitmentState",(request,))==(
            (('Applied',2,600),) if state=='Funded' else (('Released',1,350),))
        print(f'PASS AC-16 {kind} simultaneous calls on separate connections -> {state}, one valid terminal result')
    # Force each side of the terminal race to reach its commit point first.
    # The other connection waits on an InnoDB lock with the first result still private.
    for req,first_is_cancel in ((506,True),(507,False)):
        seed_pending(root,s.money,req,8)
        review(s,req)
        pledge(s,req,'350',f'base-{req}')
        prepared,release=Event(),Event()
        def held():
            conn=s.connect()
            commit=conn.commit
            def delayed_commit():
                prepared.set()
                if not release.wait(8):
                    raise AssertionError('Held writer timed out')
                commit()
            conn.commit=delayed_commit
            return conn
        first_service=Lending(held,s.money)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(cancel,first_service,req) if first_is_cancel else pool.submit(pledge,first_service,req,'250',f'win-{req}')
            assert prepared.wait(5)
            second=(pool.submit(pledge,s,req,'250',f'late-{req}') if first_is_cancel else pool.submit(cancel,s,req))
            try:
                until=time.monotonic()+5
                while not scalar(root,"SELECT COUNT(*) FROM performance_schema.data_lock_waits"):
                    assert time.monotonic()<until, 'Competing writer did not reach the lock'
                    time.sleep(.01)
            finally:
                release.set()
            first.result(timeout=5)
            denied(lambda: second.result(timeout=5),'INVALID_STATE' if first_is_cancel else 'STALE_VERSION')
        assert scalar(root,'SELECT RequestState FROM LoanRequest WHERE RequestID=%s',(req,))==('Cancelled' if first_is_cancel else 'Funded')
        assert scalar(root,'SELECT COUNT(*) FROM Loan WHERE RequestID=%s',(req,))==int(not first_is_cancel)
    print('PASS AC-16 forced both terminal winners, observed InnoDB lock waits, losing write left no mixed state')
    # Same lender, same amount, distinct references on a still-open request.
    seed_pending(root,s.money,505,8)
    review(s,505)
    a=pledge(s,505,'1','same-amount-a')
    b=pledge(s,505,'1','same-amount-b')
    assert a!=b
    # A repayment key is occupied even though it does not name a commitment.
    rows(root,"INSERT INTO OperationReceipt(CallerUserID,OperationReference,ActionCode,ReceiptSnapshot) VALUES(3,'historical-payment','PostRepayment','fixture')")
    denied(lambda: pledge(s,505,'1','historical-payment'),'OPERATION_CONFLICT')
    rows(root,"DELETE FROM RolePermission WHERE RoleCode='Lender' AND PermissionCode='funding.commit'")
    denied(lambda: pledge(s,505,'1','same-amount-a'),'ROLE_REQUIRED')
    rows(root,"INSERT INTO RolePermission VALUES('Lender','funding.commit','ALL')")
    print('PASS AC-15 distinct equal contributions, shared repayment/funding reference namespace, authorization checked on replay')


def extended(root,s,worker):
    check_eligibility(root,s,worker)
    check_calendar(root,s,worker)
    check_rollback(root,s)
    check_races(root,s)


if __name__=='__main__':
    main()
