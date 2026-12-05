"""AC-06, AC-21 and AC-22 through a real Lending process and disposable ODS."""
import base64
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import json
import os
import re
from pathlib import Path
import secrets
import sys
import tempfile
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/services'))
from live import ODS, api, connect, denied, install, login, process, rows, server, service_ports
from security import hash_password

MONTHLY = '/reports/monthly'
QUEUE = '/admin/review/queue'
PARTICIPATION = '/lender/participation'
WORKLIST = '/reports/installments'
DELINQUENCY = '/reports/delinquency'


def get(port, path, session=None, role=None, status=200, **params):
    query = '?' + urlencode(params) if params else ''
    headers = dict(session or {})
    if role:
        headers['X-Acting-Role'] = role
    return api(port, path + query, headers=headers, status=status)


def fixture_accounts(root, mysql):
    password = hash_password('Fictional test password')
    rows(root, 'UPDATE `User` SET PasswordHash=%s', (password,))
    for user, name, role in ((2, 'boundary', 'Borrower'), (7, 'queue-owner', 'Borrower'),
                             (8, 'schedule-owner', 'Borrower'), (74, 'admin', 'Administrator')):
        rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
                      VALUES (%s,%s,%s,%s,X'01',%s)""", (user,name,name,name,password))
        rows(root, 'INSERT INTO UserRole(UserID,RoleCode) VALUES (%s,%s)', (user,role))
    mysql(Path(__file__).with_name('operational_seed.sql'), ODS)


def prepare_queue(root, port, owner, admin, lender):
    rows(root, 'ALTER TABLE LoanRequest AUTO_INCREMENT=611')
    api(port, '/borrower/profile', 'POST',
        {'monthlyIncome':'1234.56','externalObligations':'12.34','expectedVersion':None}, owner)
    for expected in range(611, 617):
        draft = api(port, '/borrower/requests', 'POST',
                    {'purpose':'Queue fixture','principal':'600.00','installmentCount':'6'}, owner, status=201)
        target = draft['RequestID']
        assert target == str(expected)
        if expected == 616:
            # Leave a real committed submission in Submitted for the exclusion check.
            rows(root, """CREATE TRIGGER test_hold_queue_assessment BEFORE UPDATE ON RequestEvaluation FOR EACH ROW
                           BEGIN IF NEW.RequestID=616 AND NEW.CompletedAt IS NOT NULL THEN
                             SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Fixture stops after submission';
                           END IF; END""")
        submitted = api(port, f'/borrower/requests/{target}/submit', 'POST',
                        {'expectedVersion':draft['RowVersion']}, owner, status=202 if expected == 616 else 200)
        if expected == 616:
            rows(root, 'DROP TRIGGER test_hold_queue_assessment')
        if 612 <= expected <= 615:
            api(port, f'/requests/{target}/review', 'POST',
                {'expectedVersion':submitted['RowVersion'], 'decision':'Reject' if expected == 614 else 'Approve',
                 'reason':'Fictional queue decision'}, admin)
    api(port, '/requests/613/contributions', 'POST', {'amount':'100.00'},
        dict(lender, **{'Idempotency-Key':'queue-pledged'}), status=201)
    rows(root, "UPDATE LoanRequest SET FundingDeadlineAt=UTC_TIMESTAMP(6)-INTERVAL 1 SECOND WHERE RequestID=615")
    rows(root, """INSERT INTO OversightNote (RequestID,AdministratorID,CreatedAt,NoteText)
                  VALUES (611,74,UTC_TIMESTAMP(6)-INTERVAL 1 MICROSECOND,'Private earlier note'),
                         (611,74,UTC_TIMESTAMP(6),'Private latest note')""")


def check_monthly(root, port, admin, auditor, borrower, lender):
    filters = {'monthFrom':'2025-01', 'monthTo':'2025-04'}
    expected = [(2,1,'250.00','125.00','250.00'), (1,1,'150.00','150.00','400.00'),
                (1,1,'200.00','200.00','600.00'), (0,0,'0.00',None,'600.00')]
    for role, session in [('Administrator',admin), ('Auditor',auditor)]:
        first = get(port, MONTHLY, session, role, limit=2, **filters)
        assert first['nextCursor'] and first['asOf'].endswith('Z')
        assert first['totals'] == {'TotalRows':4,'TotalRepaymentCount':4,'GrandTotalPrincipal':'600.00'}
        tail = get(port, MONTHLY, session, role, limit=2, cursor=first['nextCursor'], **filters)
        assert tail['nextCursor'] is None and tail['totals'] == first['totals']
        items = first['items'] + tail['items']
        assert [row['MonthUTC'] for row in items] == [f'2025-0{i}-01' for i in range(1, 5)]
        keys = ('RepaymentCount','DistinctLoans','TotalPrincipal','AverageRepayment','RunningPrincipal')
        assert [tuple(row[key] for key in keys) for row in items] == expected, items
        get(port, MONTHLY, session, role, status=400, monthFrom='2025-02',monthTo='2025-04',cursor=first['nextCursor'])
    assert rows(root, """SELECT COUNT(DISTINCT r.OperationID),COUNT(*),SUM(a.AllocatedPrincipal)
                         FROM Repayment r JOIN RepaymentAllocation a USING (LoanID,RepaymentNumber)
                         WHERE r.PostedAt>='2025-01-01' AND r.PostedAt<'2025-05-01'""") == ((4,8,Decimal('600.00')),)
    assert get(port, MONTHLY, admin, 'Administrator', monthFrom='2025-06', monthTo='2025-06')['totals'][
        'GrandTotalPrincipal'] == '0.00'
    for session, role, code in ((None,'Administrator',401),(borrower,'Borrower',403),(lender,'Lender',403),
                                (lender,'Administrator',403),(auditor,'Administrator',403),(admin,None,403)):
        get(port, MONTHLY, session, role, status=code, **filters)
    get(port, MONTHLY, admin, 'Administrator', status=400, asOf='2025-02-01', **filters)
    print('PASS RQ-06 January–April 250/150/200/0; cumulative 250/400/600/600; 4 repayments and 8 allocations')


def check_queue(root, port, admin, auditor, borrower, lender):
    (submitted, entered), = rows(root, """SELECT SubmittedAt,CompletedAt FROM LoanRequest
            JOIN RequestEvaluation USING(RequestID) WHERE RequestID=611 AND EvaluationKind='Submission'""")
    (approved,), = rows(root, "SELECT DecidedAt FROM RequestEvaluation WHERE RequestID=612 AND Decision='Approve'")
    (latest,), = rows(root, "SELECT CreatedAt FROM OversightNote WHERE RequestID=611 AND NoteText='Private latest note'")
    for session in (admin,auditor):
        page = get(port, QUEUE, session, limit=1)
        assert page['totals'] == {'TotalRows':2} and page['nextAfter']
        tail = get(port, QUEUE, session, limit=1, after=page['nextAfter'])
        assert tail['totals'] == page['totals'] and tail['nextAfter'] is None
        (pending,), (opened,) = page['items'], tail['items']
        assert [pending['RequestID'],opened['RequestID']] == ['611','612'], (pending,opened)
        assert set(pending) == {'RequestID','BorrowerID','Category','CategoryLabel','Principal','AssessmentResult',
                               'SubmittedAt','ApprovedAt','FundingDeadlineAt','StateEnteredAt','MinutesInState',
                               'ElapsedSeconds','LatestNoteAt'}
        assert (pending['BorrowerID'],pending['Category'],pending['Principal'],pending['AssessmentResult']) == (
            '7','PendingReview','600.00','Pass')
        assert (pending['ApprovedAt'],pending['FundingDeadlineAt'],pending['LatestNoteAt']) == (
            None,None,latest.isoformat(timespec='microseconds')+'Z')
        assert datetime.fromisoformat(pending['StateEnteredAt'][:-1]) == entered
        assert datetime.fromisoformat(opened['StateEnteredAt'][:-1]) == approved
        assert opened['Category'] == 'OpenFunding' and opened['ApprovedAt'] == opened['StateEnteredAt']
        assert opened['FundingDeadlineAt'] > page['AsOfUtc'] and opened['LatestNoteAt'] is None
        assert pending['ElapsedSeconds'] >= 0 and opened['ElapsedSeconds'] >= 0
    day = submitted.date().isoformat()
    assert [row['RequestID'] for row in get(port, QUEUE, admin, category='PendingReview',
                submittedFrom=day,submittedTo=day)['items']] == ['611']
    assert get(port, QUEUE, admin, submittedTo=submitted.isoformat()+'Z')['items'] == []
    detail = '/admin/review/requests/'
    result = get(port, detail+'611', admin)
    assert result['inputs']['monthlyIncome'] == '1234.56' and result['inputs']['externalObligations'] == '12.34'
    for target in ('612','613','614','615','616','9999'):
        get(port, detail+target, admin, status=404)
    assert get(port, detail+'611', borrower, status=403)
    assert get(port, detail+'611', auditor, 'Administrator', status=403)
    for session, code in ((None,401),(borrower,403),(lender,403)):
        get(port, QUEUE, session, status=code)
    get(port, QUEUE, admin, status=400, actorID=74)
    rows(root, "DELETE FROM RolePermission WHERE RoleCode='Auditor' AND PermissionCode='reports.review_queue.read'")
    get(port, QUEUE, auditor, status=403)
    get(port, MONTHLY, auditor, 'Auditor', monthFrom='2025-01', monthTo='2025-04')
    rows(root, "DELETE FROM RolePermission WHERE RoleCode='Auditor' AND PermissionCode='reports.monthly.read'")
    get(port, MONTHLY, auditor, 'Auditor', status=403, monthFrom='2025-01', monthTo='2025-04')
    print('PASS RQ-07 exact IDs 611/612; timeline and filters; Administrator inputs; Auditor redaction and live revocation')


def prepare_schedules(root, today):
    for request_id, loan, term, amount, offsets in (
        (621,704,6,50,(-10,-5,-2,0,5,10)), (622,705,3,100,(-7,2,8)),
    ):
        rows(root, """INSERT INTO LoanRequest
             (RequestID,BorrowerID,Purpose,Principal,InstallmentCount,PolicyCode,RequestState,CreatedAt,SubmittedAt)
             VALUES (%s,8,'Schedule fixture',300,%s,'D1','Funded',%s,%s)""",
             (request_id,term,today-timedelta(days=60),today-timedelta(days=59)))
        rows(root, 'INSERT INTO Loan (LoanID,RequestID,ActivatedAt,LastEvaluatedAt) VALUES (%s,%s,%s,%s)',
             (loan,request_id,today-timedelta(days=50),today-timedelta(days=1)))
        for sequence, offset in enumerate(offsets,1):
            rows(root, 'INSERT INTO Installment VALUES (%s,%s,%s,%s)', (loan,sequence,today+timedelta(days=offset),amount))
    for attempt, caller, amount in ((1,301,50),(2,301,100),(3,302,150)):
        rows(root, """INSERT INTO RequestEvaluation (RequestID,EvaluationKind,AttemptNumber,EvaluatedAt,PlatformBurdenCipher,
              NoDelinquencyPass,AffordabilityPass,CompletedAt,ContextID)
              VALUES (621,'Funding',%s,%s,X'01',1,1,%s,UUID_TO_BIN(UUID()))""", (attempt,today,today))
        evaluation, = rows(root, 'SELECT LAST_INSERT_ID()')[0]
        rows(root, """INSERT INTO OperationReceipt (CallerUserID,OperationReference,ActionCode)
              VALUES (%s,%s,'CommitFunding')""", (caller,f'schedule-{attempt}'))
        operation, = rows(root, 'SELECT LAST_INSERT_ID()')[0]
        rows(root, """INSERT INTO FundingCommitment (RequestID,OperationID,EvaluationID,Amount,CommitmentState,CreatedAt,AppliedAt)
                      VALUES (621,%s,%s,%s,'Applied',%s,%s)""", (operation,evaluation,amount,today,today))
    rows(root, """INSERT INTO OperationReceipt (CallerUserID,OperationReference,ActionCode)
                  VALUES (8,'schedule-payment','PostRepayment')""")
    operation, = rows(root, 'SELECT LAST_INSERT_ID()')[0]
    rows(root, 'INSERT INTO Repayment (LoanID,RepaymentNumber,OperationID,Amount,PostedAt) VALUES (704,1,%s,75,%s)',
         (operation,today-timedelta(days=8)))
    rows(root, 'INSERT INTO RepaymentAllocation VALUES (704,1,1,50),(704,1,2,25)')


def check_schedules(root, port, admin, auditor, lender):
    today, = rows(root, 'SELECT UTC_DATE()')[0]
    prepare_schedules(root, today)
    owner = login(port, 'schedule-owner')
    stranger = login(port, 'borrower')
    scope = {'borrowerID':8}
    for session, role in ((owner,'Borrower'), (lender,'Lender'), (admin,'Administrator'), (auditor,'Auditor')):
        report = get(port, WORKLIST, session, role, limit=2, **scope)
        full = report['items'][:]
        while report['nextCursor']:
            report = get(port, WORKLIST, session, role, limit=2, cursor=report['nextCursor'], **scope)
            full.extend(report['items'])
        primary = [row for row in full if row['LoanID']=='704']
        assert [(row['InstallmentNumber'],row['DueStatus'],row['RemainingPrincipal']) for row in primary] == [
            (2,'Overdue','25.00'), (3,'Overdue','50.00'), (4,'DueToday','50.00'),
            (5,'Upcoming','50.00'), (6,'Upcoming','50.00')]
        assert len(full) == (5 if role=='Lender' else 8)
        assert get(port, WORKLIST, session, role, loanID=704,dueFrom=today,dueTo=today)['items'][0]['InstallmentNumber'] == 4
        report = get(port, '/loans/704/schedule', session, role)
        assert [row['RemainingPrincipal'] for row in report['schedule']] == ['0.00','25.00',*(['50.00']*4)]
        assert report['loan']['OutstandingPrincipal']=='225.00' and report['loan']['OverduePrincipal']=='75.00'
        assert report['loan']['OldestOverdueDueDate']==str(today-timedelta(days=5)) and report['loan']['DaysPastDue']==5
        assert [row['AllocatedPrincipal'] for row in report['allocations']] == ['50.00','25.00']
        assert [row['Amount'] for row in report['repayments']] == ['75.00']
        assert set(report['loan']) == {'BorrowerID','LoanID','LoanState','ActivatedAt','CompletedAt','LastEvaluatedAt',
            'Principal','TotalRepaid','OutstandingPrincipal','NextUnpaidDueDate','OverduePrincipal',
            'OldestOverdueDueDate','DaysPastDue'}
    get(port, '/loans/704/schedule', stranger, 'Borrower', status=404)
    get(port, '/loans/705/schedule', lender, 'Lender', status=404)
    get(port, '/loans/705/schedule', lender, 'Administrator', status=403)
    get(port, '/loans/704/schedule', lender, 'Lender', status=400, actorID=8)
    assert get(port, WORKLIST, lender, 'Lender',loanID=705)['items'] == []
    for session, role in ((lender,'Lender'), (admin,'Administrator'), (auditor,'Auditor')):
        result = get(port, DELINQUENCY, session, role, **scope)
        assert [row['LoanID'] for row in result['items']] == (['704'] if role=='Lender' else ['705','704'])
        assert result['totals'] == ({'LoanCount':1,'TotalOverdue':'75.00'} if role=='Lender' else
                                    {'LoanCount':2,'TotalOverdue':'175.00'})
        exact = next(row for row in result['items'] if row['LoanID']=='704')
        assert (exact['OverdueInstallmentCount'],exact['DaysPastDue']) == (2,5)
    assert get(port, DELINQUENCY, lender, 'Lender', minDaysPastDue=6, **scope)['items'] == []
    first = get(port, PARTICIPATION, lender, 'Lender',limit=1, **scope)
    last = get(port, PARTICIPATION, lender, 'Lender',cursor=first['nextCursor'],limit=1, **scope)
    assert first['totals'] == {'CommitmentCount':2,'PendingPrincipal':'0.00',
                               'AppliedPrincipal':'150.00','ReleasedPrincipal':'0.00'}
    receipts = first['items']+last['items']
    assert [row['Amount'] for row in receipts] == ['100.00','50.00'], (first, last)
    assert {row['OwnRequestAmount'] for row in receipts} == {'150.00'}
    assert all(re.fullmatch(r'[0-9-]+T[0-9:.]+Z', row['CreatedAt']) for row in receipts)
    assert [(row['LoanID'],row['TotalRepaid'],row['OutstandingPrincipal']) for row in first['loans']] == [
        ('704','75.00','225.00')]
    assert get(port, PARTICIPATION, lender, 'Lender',state='Pending', **scope)['loans'] == []
    assert any(row['RequestID']=='613' and row['CommitmentState']=='Pending' for row in
               get(port, PARTICIPATION, lender, 'Lender',state='Pending')['items'])
    assert get(port, PARTICIPATION, lender, 'Lender',committedFrom=today+timedelta(days=1), **scope)['items'] == []
    rows(root, "UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=301")
    assert get(port, '/loans/704/schedule', lender, 'Lender')['loan']['LoanID']=='704'
    rows(root, "DELETE FROM RolePermission WHERE RoleCode='Lender' AND PermissionCode='loan.read'")
    get(port, '/loans/704/schedule', lender, 'Lender', status=403)
    get(port, PARTICIPATION, lender, 'Lender', status=403)
    print('PASS AC-06/21 two Applied receipts, one loan summary, scoped worklist, complete schedule, distinct delinquency and live revocation')


def main():
    with tempfile.TemporaryDirectory(prefix='ops-',dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock,mysql), closing(connect(sock)) as root:
            install(directory,mysql,root)
            for account in ('borrower_gateway','assessment_worker','credit_gateway'):
                rows(root, f"CREATE USER '{account}'@'localhost'")
            for filename in ('borrower_intake_grants.sql','credit_workflow_grants.sql',
                             'review_queue_grants.sql','lender_marketplace_grants.sql'):
                grant = directory / filename
                grant.write_text((ROOT/'database'/filename).read_text().replace('micro_lending_midterm_demo',ODS)
                                 .replace("'console_operator'","'credit_gateway'"))
                mysql(grant, ODS)
            with closing(connect(sock,'console_operator',ODS)) as gateway:
                for table in ('Repayment','LoanRequest','RequestEvaluation','OversightNote','v_installment_remaining'):
                    denied(gateway, 'SELECT * FROM '+table)
            fixture_accounts(root,mysql)
            ring = directory/'keys.json'
            ring.write_text(json.dumps({'current':'test','keys':{'test':base64.b64encode(secrets.token_bytes(32)).decode()}}))
            ring.chmod(0o600)
            port, *_ = service_ports()
            env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
                       MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
                       MYSQL_LOGIN_PATH='cs437-isolated-no-login-path', ENTITLEMENTS_LOG_DIR=str(directory/'logs'),
                       LENDING_CREDIT_KEYRING=str(ring), LENDING_CREDIT_MYSQL_USER='credit_gateway',
                       LENDING_INTAKE_KEYRING=str(ring), LENDING_INTAKE_MYSQL_USER='borrower_gateway',
                       LENDING_ASSESSMENT_MYSQL_USER='assessment_worker')
            with process(directory,'lending',port,'app/lending_service.py',env):
                admin, auditor, owner, lender = (login(port,login_name) for login_name in ('admin','auditor','queue-owner','lender1'))
                prepare_queue(root,port,owner,admin,lender)
                check_monthly(root,port,admin,auditor,owner,lender)
                check_queue(root,port,admin,auditor,owner,lender)
                check_schedules(root,port,admin,auditor,lender)


if __name__ == '__main__':
    main()
