"""Verify AC-29 and AC-30 through Lending against disposable MySQL."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile

import pymysql
from threading import Barrier

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/services'))
from live import ODS, api, connect, install, install_clock, login, process, rows, server, service_ports, set_clock
from financial_envelopes import snapshot_decryptor
from security import hash_password


def setup(directory, sock, mysql, root):
    install(directory, mysql, root)
    install_clock(root, ('sp_post_repayment','SYSDATE(6)'), ('sp_prepare_submission','UTC_TIMESTAMP(6)'),
                  ('sp_assess_request','UTC_TIMESTAMP(6)'), ('sp_pending_assessment_requests','UTC_TIMESTAMP(6)'))
    for account in ('borrower_gateway', 'assessment_worker', 'credit_gateway'):
        rows(root, f"CREATE USER '{account}'@'localhost'")
    for filename in ('borrower_intake_grants.sql', 'credit_workflow_grants.sql',
                     'review_queue_grants.sql', 'lender_marketplace_grants.sql'):
        grants = directory / filename
        grants.write_text((ROOT / 'database' / filename).read_text()
                          .replace('micro_lending_midterm_demo', ODS)
                          .replace("'console_operator'", "'credit_gateway'"))
        mysql(grants, ODS)
    password = hash_password('Fictional test password')
    rows(root, 'UPDATE `User` SET PasswordHash=%s WHERE UserID IN (301,302)', (password,))
    for actor, name, role in ((70, 'large-pair', 'Borrower'), (71, 'exact-pair', 'Borrower'),
                              (72, 'active-pair', 'Borrower'), (73, 'overdue-pair', 'Borrower'),
                              (74, 'credit-admin', 'Administrator')):
        rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
                      VALUES (%s,%s,%s,%s,X'01',%s)""", (actor, name, name, name, password))
        rows(root, 'INSERT INTO UserRole(UserID,RoleCode) VALUES (%s,%s)', (actor, role))
    key = secrets.token_bytes(32)
    ring = directory / 'keys.json'
    ring.write_text(json.dumps({'current': 'test', 'keys': {'test': base64.b64encode(key).decode()}}))
    ring.chmod(0o600)
    env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
               MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
               MYSQL_LOGIN_PATH='cs437-isolated-no-login-path', LENDING_INTAKE_KEYRING=str(ring),
               LENDING_INTAKE_MYSQL_USER='borrower_gateway', LENDING_ASSESSMENT_MYSQL_USER='assessment_worker',
               LENDING_CREDIT_KEYRING=str(ring), LENDING_CREDIT_MYSQL_USER='credit_gateway',
               ENTITLEMENTS_LOG_DIR=str(directory / 'telemetry'))
    return key, env


def profile(port, borrower, income='1000.00'):
    return api(port, '/borrower/profile', 'POST',
               {'monthlyIncome': income, 'externalObligations': '100.00', 'expectedVersion': None}, borrower)


def draft(port, borrower, principal):
    return api(port, '/borrower/requests', 'POST',
               {'purpose': 'Credit case fixture', 'principal': principal, 'installmentCount': '3'},
               borrower, status=201)


def submit(port, borrower, request, status=200):
    return api(port, f"/borrower/requests/{request['RequestID']}/submit", 'POST',
               {'expectedVersion': request['RowVersion']}, borrower, status=status)


def submission(root, request):
    result = rows(root, """SELECT e.EvaluationID, LOWER(HEX(e.ContextID)), e.PlatformBurdenCipher,
             e.NoDelinquencyPass, e.AffordabilityPass, e.Result, e.Reason, q.RequestState
        FROM RequestEvaluation e JOIN LoanRequest q USING(RequestID)
        WHERE e.RequestID=%s AND e.EvaluationKind='Submission' AND e.AttemptNumber=0""", (request,))
    assert len(result) == 1, result
    return result[0]


def review(port, admin, request, status=200):
    return api(port, f"/requests/{request['RequestID']}/review", 'POST',
               {'decision': 'Approve', 'reason': 'Credit case fixture', 'expectedVersion': request['RowVersion']},
               admin, status=status)


def fund(port, lender, request, amount, ref, status=201):
    return api(port, f'/requests/{request}/contributions', 'POST',
               {'amount': amount}, dict(lender, **{'Idempotency-Key': ref}), status=status)


def assess_draft(port, borrower, principal):
    return submit(port, borrower, draft(port, borrower, principal))


def activate(port, borrower, admin, lender, principal, ref):
    request = assess_draft(port, borrower, principal)
    assert request['Result'] == 'Pass', request
    assert review(port, admin, request)['state'] == 'OpenFunding'
    loan = fund(port, lender, request['RequestID'], principal, ref)['loanID']
    assert loan is not None
    return request['RequestID'], str(loan)


def repay(port, borrower, loan, amount, ref):
    return api(port, '/repayments', 'POST',
               {'loan_id': loan, 'amount': amount, 'reference': ref}, borrower, status=201)


def exposure(root, decrypt, request):
    _, context, cipher, clear, affordable, result, reason, state = submission(root, request)
    burden = decrypt(cipher, request_id=int(request), context_hex=context, field='PlatformBurdenCipher')
    return burden, clear, affordable, result, reason, state


def concurrent_pairs(port, root, decrypt, admin, lender):
    good = 'AFFORDABILITY_PASS; NO_DELINQUENCY'
    cases = (
        ('large-pair', '1200.00', ('700.00', 1, 0, 'Fail', 'AFFORDABILITY_FAIL; NO_DELINQUENCY', 'Rejected')),
        ('exact-pair', '900.00', ('600.00', 1, 1, 'Pass', good, 'PendingReview')),
    )
    for name, principal, second in cases:
        borrower = login(port, name)
        profile(port, borrower)
        source_request, loan = activate(port, borrower, admin, lender, '900.00', name + '-baseline')
        assert exposure(root, decrypt, source_request)[0] == '0.00'
        assert rows(root, """SELECT ScheduledPrincipal FROM Installment WHERE LoanID=%s
                              ORDER BY InstallmentNumber""", (loan,)) == ((Decimal('300.00'),),) * 3
        drafts = [draft(port, borrower, principal) for _ in range(2)]
        start = Barrier(2, timeout=10)

        def contender(request):
            start.wait()
            return submit(port, borrower, request)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(contender, drafts))
        observed = [exposure(root, decrypt, result['RequestID']) for result in outcomes]
        assert sorted(observed) == [('300.00', 1, 1, 'Pass', good, 'PendingReview'), second], observed
        assert sorted(item['Result'] for item in outcomes) == sorted(row[3] for row in observed)
        # Evaluation IDs are allocated under the same policy lock as the snapshot.
        order = rows(root, """SELECT RequestID FROM RequestEvaluation WHERE RequestID IN (%s,%s)
                                AND EvaluationKind='Submission' ORDER BY EvaluationID""", tuple(result['RequestID'] for result in outcomes))
        assert exposure(root, decrypt, order[0][0])[0] == '300.00'
        print(f'AC-29 concurrent ${principal}/3: {sorted((row[0], row[3], row[5]) for row in observed)}', flush=True)


def active_pair(port, root, decrypt, admin, lender):
    borrower = login(port, 'active-pair')
    profile(port, borrower)
    first, one = activate(port, borrower, admin, lender, '600.00', 'active-one')
    second, two = activate(port, borrower, admin, lender, '600.00', 'active-two')
    assert exposure(root, decrypt, first)[0] == '0.00'
    assert exposure(root, decrypt, second)[0] == '200.00'
    probe = assess_draft(port, borrower, '100.00')
    assert exposure(root, decrypt, probe['RequestID'])[0] == '400.00'
    loans = api(port, '/borrower/loans', headers=borrower)['loans']
    assert sorted((row['LoanID'], row['LoanState'], row['Principal']) for row in loans) == sorted(
        (loan, 'Active', '600.00') for loan in (one, two))

    def detail(loan):
        return api(port, f'/borrower/loans/{loan}', headers=borrower)

    before = [detail(loan) for loan in (one, two)]
    for item in before:
        assert [row['ScheduledPrincipal'] for row in item['schedule']] == ['200.00'] * 3
    receipt = repay(port, borrower, one, '250.00', 'active-payment')
    assert receipt['outstandingAfter'] == '350.00'
    after = [detail(loan) for loan in (one, two)]
    assert after[1] == before[1]
    assert [row['RemainingPrincipal'] for row in after[0]['schedule']] == ['0.00', '150.00', '200.00']
    assert all(item['loan']['LoanState'] == 'Active' for item in after)
    for reports, expected in ((before, (1200, 0)), (after, (950, 250))):
        assert tuple(sum(Decimal(item['loan'][field]) for item in reports)
                     for field in ('OutstandingPrincipal', 'TotalRepaid')) == expected
    print('AC-29 two Active $600/3 loans, six $200 installments, $250 paid to one; '
          '$350/$600 outstanding and $950 aggregate', flush=True)

    # Retain a draft for the restricted submit attempt and an approved request for funding.
    held = draft(port, borrower, '100.00')
    review(port, admin, probe)
    rows(root, "CALL sp_set_account_status(74,72,0,'Restricted','Restricted two-loan fixture')")
    submit(port, borrower, held, status=403)
    assert fund(port, lender, probe['RequestID'], '1', 'restricted', 409)['error']['code'] == 'ACCOUNT_RESTRICTED'
    # Expire the open request so that only the outstanding loans can block deactivation.
    original_clock = rows(root, 'SELECT CurrentAt FROM TestClock')[0][0]
    rows(root, 'UPDATE TestClock SET CurrentAt=DATE_ADD(CurrentAt,INTERVAL 15 DAY)')
    rows(root, 'CALL sp_expire_request(%s)', (probe['RequestID'],))
    assert rows(root, 'SELECT RequestState FROM LoanRequest WHERE RequestID=%s', (probe['RequestID'],)) == (('Expired',),)
    for loan, balance, expected_count in ((one, '350.00', 2), (two, '600.00', 1)):
        assert rows(root, "SELECT COUNT(*) FROM Loan JOIN LoanRequest USING(RequestID) "
                    "WHERE BorrowerID=72 AND LoanState='Active'") == ((expected_count,),)
        for command in ("CALL sp_set_account_status(74,72,1,'Inactive','Live loans')",
                        "CALL sp_set_role(74,72,'Borrower',FALSE)"):
            try:
                rows(root, command)
            except pymysql.MySQLError as error:
                assert error.args[0] == 1644 and 'Live participation' in str(error), error
            else:
                raise AssertionError('Outstanding loan accepted a prohibited account change')
        assert repay(port, borrower, loan, balance, 'finish-' + loan)['outstandingAfter'] == '0.00'
    rows(root, "CALL sp_set_account_status(74,72,1,'Inactive','Both loans settled')")
    assert api(port, '/borrower/loans', headers=borrower, status=403)['error']['code'] == 'ACCOUNT_INACTIVE'
    api(port, '/login', 'POST', {'login':'active-pair','password':'Fictional test password'}, status=401)
    rows(root, 'UPDATE TestClock SET CurrentAt=%s', (original_clock,))
    print('AC-02 two active loans then one blocked both deactivation and membership removal; '
          'restricted owner settled both, deactivated, session and new login denied', flush=True)


def overdue_pair(port, root, sock, decrypt, admin, lender, lender2, year):
    borrower = login(port, 'overdue-pair')
    profile(port, borrower, '2000.00')
    _, one = activate(port, borrower, admin, lender, '600.00', 'overdue-one')
    _, two = activate(port, borrower, admin, lender2, '600.00', 'overdue-two')
    set_clock(root, f'{year}-02-14T12:00:00Z')
    pending, opened, empty = [assess_draft(port, borrower, '600.00') for _ in range(3)]
    for item in (pending, opened, empty):
        assert item['Result'] == 'Pass'
    for item in (opened, empty):
        assert review(port, admin, item)['state'] == 'OpenFunding'
    partial, no_commit = opened['RequestID'], empty['RequestID']
    assert fund(port, lender, partial, '350.00', 'overdue-existing')['remainingAmount'] == '250.00'

    def commitments():
        return rows(root, """SELECT RequestID,Amount,CommitmentState FROM FundingCommitment
                             WHERE RequestID IN (%s,%s) ORDER BY CommitmentID""", (partial, no_commit))

    def schedules():
        return rows(root, 'SELECT * FROM Installment WHERE LoanID IN (%s,%s) ORDER BY LoanID,InstallmentNumber',
                    (one, two))

    def overview(loan):
        item = api(port, f'/borrower/loans/{loan}', headers=borrower)['loan']
        return item['ObservedCondition'], item['OverduePrincipal']

    def new_submission(expected_clear, stage):
        created = assess_draft(port, borrower, '100.00')
        expected = ('Pass', 'PendingReview') if expected_clear else ('Fail', 'Rejected')
        actual = exposure(root, decrypt, created['RequestID'])
        assert actual[1:4] == (expected_clear, 1, expected[0]) and actual[-1] == expected[1], actual
        assert actual[4] == 'AFFORDABILITY_PASS; ' + ('NO_DELINQUENCY' if expected_clear else 'DELINQUENCY_PRESENT')
        print(f'AC-30 {stage}: new request snapshot {actual}', flush=True)

    def blocked_credit(stage):
        assert review(port, admin, pending, 409)['error']['code'] == 'DELINQUENCY_PRESENT'
        for request, amount, kind in ((no_commit, '1.00', 'first'), (partial, '1.00', 'additional'),
                                      (partial, '250.00', 'final')):
            assert fund(port, lender, request, amount, f'{stage}-{kind}', 409)['error']['code'] == 'CREDIT_INELIGIBLE'
        assert commitments() == original_commitments
        assert schedules() == original_schedules
        assert tuple(submission(root, item['RequestID']) for item in (pending, opened, empty)) == original_evaluations

    original_schedules = schedules()
    original_commitments = commitments()
    original_evaluations = tuple(submission(root, item['RequestID']) for item in (pending, opened, empty))
    set_clock(root, f'{year}-02-16T12:00:00Z')
    assert [overview(loan) for loan in (one, two)] == [('Current', '200.00')] * 2
    new_submission(0, 'both overdue with stale Current observations')
    blocked_credit('both-overdue')
    for headers, owned, other in ((lender, one, two), (lender2, two, one)):
        items = api(port, '/lender/contributions', headers=headers)['items']
        ids = {row['LoanID'] for row in items}
        assert owned in ids and other not in ids
        scoped = dict(headers, **{'X-Acting-Role': 'Lender'})
        history = api(port, f'/loans/{owned}/schedule', headers=scoped)
        assert history['loan']['OverduePrincipal'] == '200.00' and len(history['schedule']) == 3
        api(port, f'/loans/{other}/schedule', headers=scoped, status=404)
        api(port, f'/admin/loans/{owned}/evaluate', 'POST', {}, headers, status=403)

    assert repay(port, borrower, one, '200.00', 'overdue-cure-one')['outstandingAfter'] == '400.00'
    assert [overview(loan)[1] for loan in (one, two)] == ['0.00', '200.00']
    new_submission(0, 'one loan cured')
    blocked_credit('one-overdue')

    restricted_draft = draft(port, borrower, '100.00')
    rows(root, "CALL sp_set_account_status(74,73,0,'Restricted','Fixture restriction')")
    assert repay(port, borrower, two, '200.00', 'overdue-cure-two')['outstandingAfter'] == '400.00'
    assert [overview(loan)[1] for loan in (one, two)] == ['0.00', '0.00']
    assert rows(root, 'SELECT AccountStatus FROM `User` WHERE UserID=73') == (('Restricted',),)
    submit(port, borrower, restricted_draft, status=403)
    assert review(port, admin, pending, 409)['error']['code'] == 'ACCOUNT_RESTRICTED'
    assert fund(port, lender, partial, '250.00', 'still-restricted', 409)['error']['code'] == 'ACCOUNT_RESTRICTED'
    assert commitments() == original_commitments
    rows(root, "CALL sp_set_account_status(74,73,1,'Active','Fixture reactivation')")
    audit = rows(root, """SELECT a.ActorUserID,c.OldValue,c.NewValue FROM AuditEvent a JOIN AuditChange c USING(AuditEventID)
                          WHERE a.EventType='AccountStatusChanged' AND a.SubjectKey='73'
                            AND c.FieldName='AccountStatus' ORDER BY a.AuditEventID""")
    assert audit == ((74, 'Active', 'Restricted'), (74, 'Restricted', 'Active'))
    assert review(port, admin, pending)['state'] == 'OpenFunding'
    assert fund(port, lender, partial, '250.00', 'after-reactivation')['loanID'] is not None
    new_submission(1, 'both cured and restriction explicitly lifted')
    assert schedules() == original_schedules
    assert tuple(submission(root, item['RequestID'])[:7] for item in (pending, opened, empty)) == tuple(
        item[:7] for item in original_evaluations)
    print('AC-30 approval and first/additional/final commitments denied while overdue; '
          '$350 pending preserved; $250 final accepted after reactivation', flush=True)


def main():
    year = datetime.now(timezone.utc).year + 1
    with tempfile.TemporaryDirectory(prefix='credit-cases-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory, fixed_clock=True) as (sock, mysql), closing(connect(sock)) as root:
            key, env = setup(directory, sock, mysql, root)
            decrypt = snapshot_decryptor({'test': key})
            port, *_ = service_ports()
            set_clock(root, f'{year}-01-15T12:00:00Z')
            with process(directory, 'lending', port, 'app/lending_service.py', env):
                admin = login(port, 'credit-admin')
                lender = login(port, 'lender1')
                concurrent_pairs(port, root, decrypt, admin, lender)
                active_pair(port, root, decrypt, admin, lender)
                overdue_pair(port, root, sock, decrypt, admin, lender, login(port, 'lender2'), year)


if __name__ == '__main__':
    main()
