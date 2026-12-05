"""Submit, assess, review, fund and repay using a disposable MySQL and Lending process."""
import base64
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
import tempfile

import pymysql
from threading import Barrier

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests/services')]
from live import api, install, login, process, request as http_request, service_ports
from live_quarterly import ODS, connect, denied, rows, server
from app.assessment import assess_request
from financial_envelopes import encrypt_envelope, snapshot_decryptor
from security import hash_password


def call(conn, sql, args=()):
    with conn.cursor() as cursor:
        cursor.execute(sql, args)
        result = cursor.fetchall()
        while cursor.nextset():
            pass
        return result


def submit(root, key, borrower, amount='600.00', income='1700.00', term=3):
    def seal(table, binding, column, value):
        return encrypt_envelope('test', key, table, binding, column, value)

    if not rows(root, 'SELECT 1 FROM BorrowerProfile WHERE UserID=%s', (borrower,)):
        call(root, 'CALL sp_save_profile(%s,NULL,%s,%s,%s,%s)', (borrower, income, '0.00',
            seal('BorrowerProfile', borrower, 'MonthlyIncomeCipher', income),
            seal('BorrowerProfile', borrower, 'ExternalObligationsCipher', '0.00')))
    ((request, *_),) = call(root, "CALL sp_create_loan_request(%s,'Fictional request',%s,%s)",
                            (borrower, amount, term))
    ((_, _, _, context, _, _, _, burden, _),) = call(
        root, 'CALL sp_prepare_submission(%s,%s,0)', (borrower, request))
    call(root, 'CALL sp_submit_request(%s,%s,%s,%s,%s,%s,%s,%s)',
         (borrower, request, bytes.fromhex(context), income, '0.00',
          seal('LoanRequest', request, 'SubmittedIncomeCipher', income),
          seal('LoanRequest', request, 'SubmittedObligationsCipher', '0.00'),
          seal('RequestEvaluation', f'{request}/Submission/{context.lower()}',
               'PlatformBurdenCipher', format(burden,'.2f'))))
    return request


def test_workflow(root, sock, port, key):
    def version(request):
        return rows(root, 'SELECT RowVersion FROM LoanRequest WHERE RequestID=%s', (request,))[0][0]

    def assess(request, expected='Pass'):
        with connect(sock, db=ODS) as worker:
            assert assess_request(worker, request, snapshot_decryptor({'test': key}))['Result'] == expected

    admin, other = login(port,'credit-admin'), login(port,'credit-borrower')
    lender, lender2 = login(port,'lender1'), login(port,'lender2')

    def review(request, decision='Approve', *, status=200, headers=admin, row_version=None):
        return api(port, f'/requests/{request}/review', 'POST',
                   {'decision':decision,'reason':'Test decision',
                    'expectedVersion':version(request) if row_version is None else row_version},
                   headers, status=status)

    def fund(request, amount, ref, *, status=201, headers=lender):
        return api(port, f'/requests/{request}/contributions', 'POST',
                   {'amount':amount}, dict(headers, **{'Idempotency-Key':ref}), status=status)

    def commitments(request):
        return rows(root, 'SELECT Amount,CommitmentState FROM FundingCommitment WHERE RequestID=%s ORDER BY CommitmentID',
                    (request,))

    request = submit(root, key, 61)
    fund(request,'1','before-review',status=409)
    review(request,status=409)
    assess(request)
    review(request,status=403,headers=other)
    review(request,status=409,row_version=1)
    opened = review(request)
    assert opened['state']=='OpenFunding'
    assert rows(root, """SELECT TIMESTAMPDIFF(SECOND,e.DecidedAt,r.FundingDeadlineAt),
        e.AdministratorID,e.Decision,e.Reason
        FROM LoanRequest r JOIN RequestEvaluation e USING(RequestID)
        WHERE r.RequestID=%s AND e.Decision IS NOT NULL""", (request,)) == ((1209600,60,'Approve','Test decision'),)
    review(request,status=409)

    first = fund(request,'350.00','first')
    assert first['remainingAmount']=='250.00' and first['loanID'] is None
    assert fund(request,'350','first') == first
    fund(request,'351','first',status=409)
    for amount in ('250.01','0','-1','1.001'):
        fund(request,amount,'invalid',status=409 if amount=='250.01' else 400)
    fund(request,'1','self-fund',headers=other,status=403)
    second = fund(request,'100','second')
    assert second['remainingAmount']=='150.00'
    fund(request,'150.01','too-large',status=409)
    assert commitments(request) == ((Decimal('350'),'Pending'),(Decimal('100'),'Pending'))
    assert rows(root, 'SELECT LoanID FROM Loan WHERE RequestID=%s', (request,)) == ()

    rows(root, """CREATE TRIGGER test_fail_schedule BEFORE INSERT ON Installment FOR EACH ROW
        BEGIN IF NEW.InstallmentNumber=2 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Test schedule failure'; END IF; END""")
    try:
        fund(request,'150','last',headers=lender2,status=503)
    finally:
        rows(root,'DROP TRIGGER test_fail_schedule')
    assert commitments(request) == ((Decimal('350'),'Pending'),(Decimal('100'),'Pending'))
    assert rows(root, 'SELECT LoanID FROM Loan WHERE RequestID=%s', (request,)) == ()
    assert rows(root, "SELECT COUNT(*) FROM OperationReceipt WHERE OperationReference='last'") == ((0,),)
    assert rows(root, "SELECT COUNT(*) FROM AuditEvent WHERE EventType='LoanActivated'") == ((0,),)
    assert rows(root, """SELECT COUNT(*) FROM AuditEvent WHERE AttemptedOperationReference='last'
                        AND Outcome='Failed' AND ReasonCode='INTEGRITY_FAILURE'""") == ((1,),)

    final = fund(request,'150','last',headers=lender2)
    loan = int(final['loanID'])
    assert fund(request,'150','last',headers=lender2) == final
    assert fund(request,'350','first') == first
    fund(request,'1','after-activation',status=409)
    rows(root,"DELETE FROM RolePermission WHERE RoleCode='Lender' AND PermissionCode='funding.commit'")
    try:
        fund(request,'350','first',status=403)
    finally:
        rows(root,"INSERT INTO RolePermission(RoleCode,PermissionCode,ScopeCode) VALUES"
                  "('Lender','funding.commit','ALL')")
    assert [state for _,state in commitments(request)] == ['Applied']*3
    assert rows(root, 'SELECT ScheduledPrincipal FROM Installment WHERE LoanID=%s ORDER BY InstallmentNumber',
                (loan,)) == ((200,), (200,), (200,))
    assert rows(root, """SELECT COUNT(*) FROM InstallmentHistory h JOIN AuditEvent a ON h.CorrelationID=a.ContextID
        WHERE h.LoanID=%s AND a.EventType='LoanActivated' AND h.VerifiedUserID=302
          AND a.InitiatingUserID=302 AND a.TechnicalAccount=h.TechnicalAccount""", (loan,)) == ((3,),)
    ((activated,),) = rows(root, 'SELECT DATE(ActivatedAt) FROM Loan WHERE LoanID=%s', (loan,))
    expected_due = []
    for installment in range(1,4):
        year, zero_based_month = divmod(activated.year*12+activated.month-1+installment,12)
        month = zero_based_month+1
        expected_due.append((activated.replace(year=year,month=month,
                              day=min(activated.day,monthrange(year,month)[1])),))
    assert rows(root, 'SELECT DueDate FROM Installment WHERE LoanID=%s ORDER BY InstallmentNumber',
                (loan,)) == tuple(expected_due)
    assert rows(root, 'SELECT COUNT(*) FROM QuarterlyActivation WHERE loan_id=%s', (loan,)) == ((1,),)
    api(port, f'/requests/{request}/cancel', 'POST',
        {'expectedVersion':version(request), 'reason':'No cancellation after activation'}, other, status=409)
    assert rows(root, 'SELECT RequestState FROM LoanRequest WHERE RequestID=%s', (request,)) == (('Funded',),)
    payment = api(port,'/repayments','POST',{'loan_id':loan,'amount':'250.00','reference':'activated-payment'},
                  other,status=201)
    assert payment['outstandingAfter'] == '350.00'
    print('PASS submission, assessment, review, partial funding, rollback, activation, audit and repayment', flush=True)

    rejected = submit(root,key,62,'100.00',income='350.00')
    assess(rejected)
    assert review(rejected,'Reject')['state']=='Rejected'
    assert rows(root,"SELECT Decision,Reason FROM RequestEvaluation WHERE RequestID=%s AND Decision IS NOT NULL",
                (rejected,)) == (('Reject','Test decision'),)
    failed = submit(root,key,62,'2000.00',income='350.00')
    assess(failed,'Fail')
    review(failed,status=409)

    target = submit(root,key,62,income='350.00')
    assess(target)
    competing = submit(root,key,62,income='350.00')
    blocked = review(target,status=409)
    assert blocked['error']['code']=='AFFORDABILITY_FAIL'
    assert rows(root,"SELECT Result,Decision FROM RequestEvaluation WHERE RequestID=%s AND EvaluationKind='Review'",
                (target,)) == (('Fail',None),)
    rows(root,"UPDATE LoanRequest SET RequestState='Cancelled', TerminalReason='Test fixture' WHERE RequestID=%s",
         (competing,))
    review(target)
    competing = submit(root,key,62,income='350.00')
    result = fund(target,'100','blocked-current',status=409)
    assert set(result)=={'error'} and result['error']['code']=='CREDIT_INELIGIBLE'
    assert commitments(target) == ()
    assert rows(root,"SELECT Result FROM RequestEvaluation WHERE RequestID=%s AND EvaluationKind='Funding'",
                (target,)) == (('Fail',),)
    rows(root,"UPDATE LoanRequest SET FundingDeadlineAt=UTC_TIMESTAMP(6) WHERE RequestID=%s",(target,))
    assert fund(target,'100','expired',status=409)['error']['code']=='DEADLINE_REACHED'
    rows(root, "UPDATE LoanRequest SET RequestState='Cancelled', TerminalReason='Test fixture' WHERE RequestID=%s",
         (competing,))
    late = submit(root,key,62,'100.00',income='350.00')
    assess(late)
    rows(root, "UPDATE LoanRequest SET RequestState='Funded' WHERE RequestID=%s",(target,))
    rows(root, "INSERT INTO Loan(RequestID,ActivatedAt,LastEvaluatedAt) VALUES (%s,'2020-01-01','2020-01-01')",
         (target,))
    ((overdue_loan,),) = rows(root,'SELECT LoanID FROM Loan WHERE RequestID=%s',(target,))
    rows(root, "INSERT INTO Installment VALUES (%s,1,'2020-02-01',200),(%s,2,'2020-03-01',200),"
         "(%s,3,'2020-04-01',200)",(overdue_loan,)*3)
    blocked = review(late,status=409)
    assert blocked['error']['code']=='DELINQUENCY_PRESENT' and blocked['affordabilityPass']==1
    print('PASS manual and automated rejection, current affordability and delinquency rechecks, and deadline', flush=True)

    race_target = submit(root,key,63,'100.00')
    assess(race_target)
    review(race_target)
    gate = Barrier(2)

    def contender(index):
        gate.wait()
        return http_request(port, f'/requests/{race_target}/contributions','POST',{'amount':'100'},
                            dict((lender,lender2)[index], **{'Idempotency-Key':f'race-{index}'}))[0]

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(contender,range(2))) == [201,409]
    ((race_loan,),) = rows(root, 'SELECT LoanID FROM Loan WHERE RequestID=%s', (race_target,))
    assert rows(root,'SELECT ScheduledPrincipal FROM Installment WHERE LoanID=%s ORDER BY InstallmentNumber',
                (race_loan,)) == tuple((Decimal(a),) for a in ('33.33','33.33','33.34'))
    # Compete for the last $250 both across lenders and within one lender's
    # distinct references. The two prior $175 pledges remain separate receipts.
    for scenario, competitors in (('distinct', (lender, lender2)), ('same', (lender, lender))):
        target = submit(root, key, 63)
        assess(target)
        review(target)
        for n in (1, 2):
            fund(target, '175', f'{scenario}-partial-{n}')
        gate = Barrier(2, timeout=10)

        def close(index):
            gate.wait()
            headers = dict(competitors[index], **{'Idempotency-Key': f'{scenario}-close-{index}'})
            return http_request(port, f'/requests/{target}/contributions', 'POST', {'amount':'250'}, headers)[0]

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(close, range(2))) == [201, 409]
        assert commitments(target) == ((175,'Applied'),(175,'Applied'),(250,'Applied'))
        assert rows(root, 'SELECT COUNT(*) FROM Loan WHERE RequestID=%s', (target,)) == ((1,),)
    print('AC-15/16 two distinct $175 receipts; $250 final-cap races across and within lenders: one loan each', flush=True)

    repeat = submit(root,key,63,'100.00')
    assess(repeat)
    review(repeat)
    gate = Barrier(2)

    def identical(_):
        gate.wait()
        return fund(repeat,'100','same-reference')

    with ThreadPoolExecutor(2) as pool:
        a,b = pool.map(identical,range(2))
    assert a==b and commitments(repeat)==((100,'Applied'),)
    print('PASS concurrent final contributions and identical retries, with one $100 loan per request', flush=True)

    def cancellation(request):
        return http_request(port, f'/requests/{request}/cancel','POST',
                            {'reason':'Withdraw request','expectedVersion':version(request)}, other)[0]

    race = submit(root,key,61,'100.00')
    assess(race)
    review(race)
    fund(race,'50','cancel-partial')
    gate = Barrier(2)

    def final_fund():
        gate.wait()
        return http_request(port,f'/requests/{race}/contributions','POST',{'amount':'50'},
                            dict(lender2, **{'Idempotency-Key':'cancel-race'}))[0]

    def cancel():
        gate.wait()
        return cancellation(race)

    with ThreadPoolExecutor(2) as pool:
        funding = pool.submit(final_fund)
        cancelling = pool.submit(cancel)
        result = (funding.result(), cancelling.result())
    assert result in ((201,409),(409,200)), result
    ((state,),) = rows(root,'SELECT RequestState FROM LoanRequest WHERE RequestID=%s',(race,))
    ((loans,),) = rows(root,'SELECT COUNT(*) FROM Loan WHERE RequestID=%s',(race,))
    if result[0] == 201:
        assert (state,loans) == ('Funded',1)
        assert commitments(race) == ((50,'Applied'),(50,'Applied'))
    else:
        assert (state,loans) == ('Cancelled',0)
        assert commitments(race) == ((50,'Released'),)

    cancelled = submit(root,key,61,'100.00')
    assess(cancelled)
    review(cancelled)
    fund(cancelled,'10','cancelled')
    assert cancellation(cancelled)==200
    assert commitments(cancelled)==((10,'Released'),)
    assert rows(root,'SELECT LoanID FROM Loan WHERE RequestID=%s',(cancelled,))==()

    expiry = submit(root,key,61,'100.00')
    assess(expiry)
    review(expiry)
    fund(expiry,'20','expire-partial')
    rows(root, 'UPDATE LoanRequest SET FundingDeadlineAt=fn_temporal_utc() WHERE RequestID=%s', (expiry,))
    assert fund(expiry,'80','expired',status=409)['error']['code']=='DEADLINE_REACHED'
    with connect(sock,'funding_expiry_worker',ODS) as worker:
        assert call(worker,'CALL sp_expire_request(%s)',(expiry,))[0][1:] == ('Expired',4,1)
    assert commitments(expiry) == ((20,'Released'),)
    assert rows(root,'SELECT LoanID FROM Loan WHERE RequestID=%s',(expiry,)) == ()
    assert rows(root,"""SELECT ActorUserID,ServiceActor,TechnicalAccount FROM AuditEvent
                      WHERE EventType='RequestExpired' AND SubjectKey=%s""",(str(expiry),)) == (
                          (None,'Expiration','funding_expiry_worker@localhost'),)
    print('PASS cancellation and activation race, cancellation release, and refusal to fund after the deadline', flush=True)

    month_end = submit(root,key,64,'100.00')
    assess(month_end)
    # Exercise the calendar edge at the administrative routine boundary. The
    # signed runtime deliberately discards caller-set statement timestamps.
    rows(root, "SET timestamp=UNIX_TIMESTAMP('2028-01-31 12:00:00')")
    try:
        decrypt = snapshot_decryptor({'test': key})
        for actor, action, expected, reason, amount, reference in (
            (60,'ApproveRequest',version(month_end),'Fictional approval',None,None),
            (301,'CommitFunding',None,None,'100','month-end'),
        ):
            rows(root, 'SET @ml_signed_in_user=%s', (actor,))
            ((income, obligations, context, kind),) = call(
                root, 'CALL sp_prepare_credit(%s,%s,%s,%s,%s,%s)',
                (action, month_end, expected, reason, amount, reference))
            arguments = {'request_id': month_end, 'context_hex': context}
            ((burden,),) = call(root, 'CALL sp_calculate_credit(%s,%s)', (
                decrypt(income, field='SubmittedIncomeCipher', **arguments),
                decrypt(obligations, field='SubmittedObligationsCipher', **arguments)))
            envelope = encrypt_envelope('test', key, 'RequestEvaluation',
                                        f'{month_end}/{kind}/{context}', 'PlatformBurdenCipher', burden)
            ((receipt,),) = call(root, 'CALL sp_finish_credit(%s)', (envelope,))
            if isinstance(receipt, bytes):
                receipt = receipt.decode('utf-8')
            january = json.loads(receipt.split('\n', 1)[1])
    finally:
        rows(root, 'SET timestamp=DEFAULT,@ml_signed_in_user=NULL')
    assert rows(root,'SELECT CAST(DueDate AS CHAR) FROM Installment WHERE LoanID=%s ORDER BY InstallmentNumber',
                (int(january['loanID']),)) == (('2028-02-29',),('2028-03-31',),('2028-04-30',))
    print('PASS fixed January 31 activation retained month-end anniversaries', flush=True)


def main():
    with tempfile.TemporaryDirectory(prefix='credit-',dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory,fixed_clock=True) as (sock,mysql), connect(sock) as root:
            install(directory,mysql,root)
            rows(root, "CREATE USER 'credit_gateway'@'localhost'")
            grants = directory / 'credit-grants.sql'
            grants.write_text((ROOT/'database/credit_workflow_grants.sql').read_text().replace(
                'micro_lending_midterm_demo', ODS))
            mysql(grants,ODS)
            rows(root,"CREATE USER 'funding_expiry_worker'@'localhost'")
            expiry_grants = directory / 'expiry-grants.sql'
            expiry_grants.write_text((ROOT/'database/funding_expiry_grants.sql').read_text().replace(
                'micro_lending_midterm_demo',ODS))
            mysql(expiry_grants,ODS)
            with connect(sock,'console_operator',ODS) as runtime:
                denied(runtime,'SELECT PlatformBurdenCipher FROM RequestEvaluation')
                denied(runtime,'UPDATE LoanRequest SET RequestState=RequestState')
                try:
                    call(runtime,"CALL sp_credit_failure(NULL,NULL,NULL,NULL,1644,'test')")
                except pymysql.MySQLError as error:
                    assert error.args[0] == 1370
                else:
                    raise AssertionError('Private helper was callable')
            hashed = hash_password('Fictional test password')
            for user_id,name,role in ((60,'credit-admin','Administrator'),(61,'credit-borrower','Borrower'),
                                       (62,'credit-second','Borrower'),(63,'credit-third','Borrower'),
                                       (64,'credit-fourth','Borrower')):
                rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
                    VALUES (%s,%s,%s,%s,X'01',%s)""", (user_id,name,name,name,hashed))
                rows(root, 'INSERT INTO UserRole(UserID,RoleCode) VALUES (%s,%s)', (user_id,role))
            rows(root, "INSERT INTO UserRole(UserID,RoleCode) VALUES (61,'Lender')")
            rows(root, 'UPDATE `User` SET PasswordHash=%s WHERE UserID IN (301,302)', (hashed,))
            key = os.urandom(32)
            keyring = directory / 'keys.json'
            keyring.write_text(json.dumps({'current':'test','keys':{'test':base64.b64encode(key).decode()}}))
            port, *_ = service_ports()
            env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
                MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
                MYSQL_LOGIN_PATH='cs437-isolated-no-login-path', LENDING_CREDIT_KEYRING=str(keyring),
                LENDING_CREDIT_MYSQL_USER='credit_gateway', LENDING_CREDIT_MYSQL_PASSWORD='',
                ENTITLEMENTS_LOG_DIR=str(directory/'telemetry'))
            with process(directory,'lending',port,'app/lending_service.py',env):
                test_workflow(root,sock,port,key)


if __name__ == '__main__':
    main()
