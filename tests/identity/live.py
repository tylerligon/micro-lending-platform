"""Verify signed Lending writes and role mappings on a disposable socket-only MySQL."""
import argparse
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
sys.path[:0] = [str(ROOT / 'app'), str(ROOT / 'tests/services')]
from live import ODS, api, login, process, rows, server, service_ports
from delegated_identity import DelegatedIdentity, signature
from security import hash_password


ACCOUNTS = {
    '': 'console_operator',
    'INTAKE_': 'borrower_gateway',
    'CREDIT_': 'credit_gateway',
    'REPAYMENT_': 'repay_gateway',
    'ASSESSMENT_': 'assessment_worker',
    'DELINQUENCY_': 'delinquency_worker',
    'EXPIRY_': 'funding_expiry_worker',
    'PRUNE_': 'identity_pruner',
}
HUMAN_SERVICES = ('', 'INTAKE_', 'CREDIT_', 'REPAYMENT_')


def connect(sock, account='root', db=ODS):
    return pymysql.connect(unix_socket=str(sock), user=account, database=db, autocommit=True,
                           charset='utf8mb4', binary_prefix=True, read_timeout=20)


def call(db, sql, arguments=()):
    with db.cursor() as cursor:
        cursor.execute(sql, arguments)
        result = cursor.fetchall()
        while cursor.nextset():
            pass
        return result


def signed(db, key, actor, context, operation, *arguments):
    with db.cursor() as cursor:
        DelegatedIdentity(db, key, actor, context).execute(cursor, operation, *arguments)
        result = cursor.fetchall()
        while cursor.nextset():
            pass
        return result


def proof(db, key, actor, context, operation, arguments):
    ((challenge,),) = call(db, 'CALL sp_delegation_begin()')
    return signature(key, challenge, actor, context, operation, arguments)


def denied(db, statement):
    try:
        call(db, statement)
    except pymysql.MySQLError as exc:
        assert exc.args[0] in (1044, 1142, 1143, 1370), exc
    else:
        raise AssertionError(f'Private statement was callable: {statement}')


def rejected(fn, message='Delegation denied'):
    try:
        fn()
    except pymysql.MySQLError as exc:
        assert exc.args[0] == 1644 and message in exc.args[1], exc
    else:
        raise AssertionError(f'Expected denial containing {message}')


def install(directory, mysql, root, sock, *, upgrade):
    for line in (ROOT / 'database/manifest.txt').read_text().splitlines():
        if not line.startswith('database/'):
            continue
        if upgrade and line.endswith('/060_delegated_identity.sql'):
            root.select_db(ODS)
            rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
                VALUES (59,'upgrade-fixture','Upgrade Fixture','Upgrade Fixture',X'01','fixture')""")
            rows(root, "INSERT INTO UserRole(UserID,RoleCode) VALUES (59,'Borrower')")
            rows(root, "INSERT INTO BorrowerProfile (UserID,MonthlyIncomeCipher,ExternalObligationsCipher) VALUES (59,X'01',X'01')")
            call(root, "CALL sp_create_loan_request(59,'Existing fictional draft','600',3)")
            before = rows(root, 'SELECT * FROM LoanRequestHistory WHERE BorrowerID=59')
            assert before
            env = dict(os.environ, MYSQL_UNIX_SOCKET=str(sock), MYSQL_ADMIN_USER='root', MYSQL_DATABASE=ODS,
                       MYSQL_LOGIN_PATH='cs437-disposable-none', MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'])
            subprocess.run(['bash', 'build/upgrade_delegation.sh'], cwd=ROOT, env=env, check=True)
            assert rows(root, 'SELECT * FROM LoanRequestHistory WHERE BorrowerID=59') == before
            assert rows(root, 'SELECT Purpose FROM LoanRequest WHERE BorrowerID=59') == (('Existing fictional draft',),)
            continue
        mysql(ROOT / line, None if line.endswith('00_create_database.sql') else ODS)
    root.select_db(ODS)
    for name in ACCOUNTS.values():
        # The socket is private to a disposable, network-disabled MySQL instance.
        rows(root, 'CREATE USER %s@localhost', (name,))
    for name in ('entitlements_console', 'lending_service', 'borrower_intake', 'credit_workflow',
                 'repayment', 'delinquency_worker', 'funding_expiry', 'delegation_maintenance'):
        grants = directory / f'{name}_grants.sql'
        grants.write_text((ROOT / 'database' / grants.name).read_text().replace('micro_lending_midterm_demo', ODS))
        mysql(grants, ODS)
    keys = {service: secrets.token_bytes(32) for service in HUMAN_SERVICES}
    for service, key in keys.items():
        rows(root, 'INSERT INTO DelegationSigner VALUES (%s,%s)', (ACCOUNTS[service] + '@localhost', key))

    password = hash_password('Fictional test password')
    users = ((61, 'proof-owner', 'Borrower'), (62, 'proof-other', 'Borrower'),
             (63, 'proof-admin', 'Administrator'), (64, 'proof-lender', 'Lender'))
    for actor, name, role in users:
        rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
            VALUES(%s,%s,%s,%s,X'01',%s)""", (actor, name, name, name, password))
        rows(root, 'INSERT INTO UserRole(UserID,RoleCode) VALUES(%s,%s)', (actor, role))
    return keys


def verify_proof_and_grants(sock, root, keys):
    read = 'role_assets'
    context = secrets.token_hex(16)
    binding = ('Borrower',)
    query = 'CALL sp_delegated_role_assets(%s,%s,%s,%s)'
    with closing(connect(sock, ACCOUNTS[''])) as console, closing(connect(sock, ACCOUNTS[''])) as other:
        for sql in ('SELECT * FROM DelegationSigner', 'SELECT * FROM DelegationAsset', 'SELECT * FROM RolePermission',
                    'UPDATE LoanRequest SET Purpose=Purpose', 'CALL sp_configure_role(63,NULL,NULL,NULL,NULL,NULL)',
                    "CALL sp_record_failure(63,'manual','INVALID_INPUT',UUID_TO_BIN(UUID()),0)",
                    'SELECT fn_delegation_actor(NULL)'):
            denied(console, sql)
        ((session_login,),) = call(console, 'SELECT USER()')
        ((definer,),) = rows(root, """SELECT DEFINER FROM information_schema.ROUTINES
            WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_delegated_role_assets'""")
        assert session_login == 'console_operator@localhost' and session_login != definer
        valid = proof(console, keys[''], 63, context, read, binding)
        rejected(lambda: call(other, query, (63, bytes.fromhex(context), valid, *binding)))
        # User variables cannot provide or replace the verified actor.
        rows(console, 'SET @ml_signed_in_user=62, @@session.timestamp=1')
        mapped = call(console, query, (63, bytes.fromhex(context), valid, *binding))
        assert ('Borrower', 'repayment.post', 'Repayment', 'post repayment', 'OWN') in mapped
        assert ('Borrower', 'repayment.post', 'OperationReceipt', 'record repayment receipt', 'OWN') in mapped
        rejected(lambda: call(console, query, (63, bytes.fromhex(context), valid, *binding)))
        for actor, supplied_context, role in ((62, context, 'Borrower'), (63, '00' * 16, 'Borrower'),
                                               (63, context, 'Administrator')):
            valid = proof(console, keys[''], 63, context, read, binding)
            rejected(lambda: call(console, query, (actor, bytes.fromhex(supplied_context), valid, role)))
        valid = proof(console, keys[''], 63, context, read, binding)
        rejected(lambda: call(console, query, (63, bytes.fromhex(context), bytes(32), *binding)))
        valid = proof(console, keys[''], 63, context, read, binding)
        rows(root, 'UPDATE DelegationCheckout SET ExpiresAt=fn_temporal_utc() WHERE TechnicalAccount=%s',
             (ACCOUNTS[''] + '@localhost',))
        rejected(lambda: call(console, query, (63, bytes.fromhex(context), valid, *binding)))
        valid = proof(console, keys[''], 63, context, read, binding)
        rows(root, 'DELETE FROM DelegationSigner WHERE TechnicalAccount=%s', (ACCOUNTS[''] + '@localhost',))
        rejected(lambda: call(console, query, (63, bytes.fromhex(context), valid, *binding)))
        rows(console, 'SET @ml_signed_in_user=63')
        rejected(lambda: call(console, 'CALL sp_delegation_begin()'))
        assert rows(root, """SELECT ActorUserID,TechnicalAccount FROM AuditEvent
            WHERE SubjectKey='DelegationBegin' AND ReasonCode='NOT_AUTHENTICATED'""") == (

                (None,'console_operator@localhost'),)
        rows(root, 'INSERT INTO DelegationSigner VALUES (%s,%s)', (ACCOUNTS[''] + '@localhost', keys['']))
        rejected(lambda: signed(console, keys[''], 62, secrets.token_hex(16), read, *binding), 'Permission denied')
    with closing(connect(sock, ACCOUNTS[''])) as console:
        actor = 63
        ((user, status, version),) = signed(console, keys[''], actor, secrets.token_hex(16), 'create_user',
                                            'delegated-user', 'Delegated Test User', 'Test Account',
                                            b'fictional-email', hash_password('Fictional account password'))
        assert (status, version) == ('Active', 0)
        signed(console, keys[''], actor, secrets.token_hex(16), 'set_account_status',
               user, version, 'Restricted', 'Fictional status change')
        assert rows(root, """SELECT EventType,ActorUserID,TechnicalAccount FROM AuditEvent
                WHERE SubjectType='User' AND SubjectKey=%s ORDER BY AuditEventID""", (user,)) == (
                    ('UserCreated',actor,'console_operator@localhost'),
                    ('AccountStatusChanged',actor,'console_operator@localhost'))
    assert rows(root, """SELECT ActorUserID,TechnicalAccount,ABS(TIMESTAMPDIFF(SECOND,OccurredAt,fn_temporal_utc()))<15
        FROM DelegationActivity WHERE ContextID=UNHEX(%s)""", (context,)) == ((63,'console_operator@localhost',1),)
    assert rows(root, """SELECT COUNT(*),COUNT(ActorUserID) FROM AuditEvent
        WHERE SubjectKey='role_assets' AND ReasonCode='NOT_AUTHENTICATED'""") == ((8,0),)
    for service, forbidden in {
        'INTAKE_': ['CALL sp_create_loan_request(61,NULL,NULL,NULL)', 'CALL sp_delegated_role_assets(63,NULL,NULL,NULL)'],
        'CREDIT_': ['CALL sp_prepare_credit(NULL,NULL,NULL,NULL,NULL,NULL)', 'CALL sp_delegated_post_repayment(61,NULL,NULL,NULL,NULL,NULL)'],
        'REPAYMENT_': ['CALL sp_post_repayment(61,NULL,NULL,NULL,NULL)', 'CALL sp_delegated_role_assets(63,NULL,NULL,NULL)'],
        'ASSESSMENT_': ['CALL sp_delegation_begin()', 'CALL sp_delegated_role_assets(63,NULL,NULL,NULL)'],
        'DELINQUENCY_': ['CALL sp_evaluate_delinquency(1)', 'CALL sp_delegation_begin()'],
        'EXPIRY_': ['CALL sp_cancel_request(1,1,NULL)', 'CALL sp_delegation_begin()'],
        'PRUNE_': ['CALL sp_delegation_begin()', 'SELECT SigningKey FROM DelegationSigner'],
    }.items():
        with closing(connect(sock, ACCOUNTS[service])) as db:
            for statement in forbidden:
                denied(db, statement)
    with closing(connect(sock, ACCOUNTS['PRUNE_'])) as db:
        rows(db, 'SET @ml_signed_in_user=63')
        call(db, 'CALL sp_prune_delegations()')
    assert rows(root, """SELECT ActorUserID,TechnicalAccount FROM DelegationActivity
        WHERE Operation='delegation.prune'""") == ((None,'identity_pruner@localhost'),)
    print('PASS signed role mapping, replay, expiry, actor/argument/connection mismatch, signer revocation, runtime grants and pruning')


def test_transaction_binding(sock, root, key, request):
    with closing(connect(sock, ACCOUNTS['CREDIT_'])) as credit:
        for interpose in ('SET @ml_credit_request=18446744073709551615',
                          'COMMIT', 'ROLLBACK'):
            context = secrets.token_hex(16)
            prepared = signed(credit, key, 63, context, 'prepare_credit',
                              'ApproveRequest', request, 3, 'Prepared again', None, None)
            assert len(prepared[0]) == 4
            rows(credit, interpose)
            if interpose in ('COMMIT', 'ROLLBACK'):
                rows(credit, 'START TRANSACTION')
                rows(credit, 'SAVEPOINT ml_credit_prepared')
            rejected(lambda: signed(credit, key, 63, context, 'calculate_credit', '5000.00', '0.00'),
                     'Delegation phase denied')
    assert rows(root, 'SELECT RequestState FROM LoanRequest WHERE RequestID=%s', (request,)) == (('PendingReview',),)


def exercise(directory, sock, root, keys):
    port, *_ = service_ports()
    ring = directory / 'financial-keys.json'
    ring.write_text(json.dumps({'current': 'test', 'keys': {'test': base64.b64encode(secrets.token_bytes(32)).decode()}}))
    env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
               MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], MYSQL_LOGIN_PATH='cs437-disposable-none',
               LENDING_INTAKE_KEYRING=str(ring), LENDING_CREDIT_KEYRING=str(ring),
               ENTITLEMENTS_LOG_DIR=str(directory / 'telemetry'))
    for service, name in ACCOUNTS.items():
        env[f'LENDING_{service}MYSQL_USER'] = name
    for service, key in keys.items():
        env[f'LENDING_{service}DELEGATION_KEY_HEX'] = key.hex()

    with process(directory, 'lending', port, 'app/lending_service.py', env):
        owner, stranger, admin, lender = (login(port, 'proof-' + name) for name in ('owner','other','admin','lender'))

        def post(path, data, headers, *, status=200):
            return api(port, path, 'POST', data, headers, status=status)

        profile = {'expectedVersion': None,'monthlyIncome':'5000.00','externalObligations':'0.00'}
        post('/borrower/profile', profile, owner)
        payload = {'purpose': 'Fictional café', 'principal': '600.00', 'installmentCount': '3'}
        assert post('/borrower/requests', payload, {}, status=401)['error']['code'] == 'NOT_AUTHENTICATED'
        first = post('/borrower/requests', payload, owner, status=201)
        request = int(first['RequestID'])
        assert post(f'/borrower/requests/{request}/edit', {**payload, 'expectedVersion':0,'actor':62}, owner,
                    status=400)['error']['code'] == 'INVALID_INPUT'
        post(f'/borrower/requests/{request}/edit', {**payload, 'purpose':'Edited draft', 'expectedVersion':0}, owner)
        post(f'/borrower/requests/{request}/submit', {'expectedVersion':1}, owner)
        assert rows(root, 'SELECT RequestState,RowVersion FROM LoanRequest WHERE RequestID=%s',
                    (request,)) == (('PendingReview',3),)
        assert rows(root, """SELECT ActorUserID,TechnicalAccount FROM AuditEvent
            WHERE EventType='RequestSubmitted' AND SubjectKey=%s""",(request,)) == ((61,'borrower_gateway@localhost'),)
        assert rows(root, """SELECT VerifiedUserID,TechnicalAccount FROM LoanRequestHistory WHERE RequestID=%s
            AND RequestState IN ('Submitted','PendingReview') ORDER BY HistoryID""",(request,)) == (
                (61,'borrower_gateway@localhost'),(None,'assessment_worker@localhost'))
        test_transaction_binding(sock, root, keys['CREDIT_'], request)

        def review(target, version):
            return post(f'/requests/{target}/review', {'decision':'Approve','reason':'Fictional approval',
                                                       'expectedVersion':version}, admin)

        review(request, 3)
        contribution = f'/requests/{request}/contributions'
        post(contribution, {'amount':'300.00'}, dict(lender, **{'Idempotency-Key':'partial'}), status=201)
        rows(root, """CREATE TRIGGER test_identity_rollback BEFORE INSERT ON Installment
            FOR EACH ROW BEGIN IF NEW.InstallmentNumber=2 THEN
                SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Fictional schedule failure'; END IF; END""")
        failure = post(contribution, {'amount':'300.00'}, dict(lender, **{'Idempotency-Key':'last'}), status=503)
        rows(root, 'DROP TRIGGER test_identity_rollback')
        assert rows(root, 'SELECT COUNT(*) FROM Loan WHERE RequestID=%s', (request,)) == ((0,),)
        assert rows(root, """SELECT ActorUserID,TechnicalAccount FROM AuditEvent
            WHERE ContextID=UNHEX(%s) AND Outcome='Failed'""", (failure['error']['context_id'],)) == (
                (64,'credit_gateway@localhost'),)
        funded = post(contribution, {'amount':'300.00'}, dict(lender, **{'Idempotency-Key':'last'}), status=201)
        loan = int(funded['loanID'])
        assert rows(root, """SELECT VerifiedUserID,TechnicalAccount FROM InstallmentHistory
            WHERE LoanID=%s ORDER BY HistoryID""", (loan,)) == ((64,'credit_gateway@localhost'),) * 3

        payment = {'loan_id':loan,'amount':'25.00','reference':'signed-payment'}
        post('/repayments', payment, stranger, status=404)
        paid = post('/repayments', payment, owner, status=201)
        assert post('/repayments',payment,owner,status=201) == paid
        assert rows(root, """SELECT VerifiedUserID,TechnicalAccount,ABS(TIMESTAMPDIFF(SECOND,ValidFrom,fn_temporal_utc()))<30
            FROM RepaymentHistory WHERE LoanID=%s""", (loan,)) == ((61,'repay_gateway@localhost',1),)
        control = rows(root, """SELECT c.SourceTable,c.VerifiedUserID,c.TechnicalAccount,c.AfterConfig FROM ControlChange c
            JOIN RepaymentHistory h ON h.CorrelationID=c.ContextID WHERE h.LoanID=%s ORDER BY c.SourceTable""", (loan,))
        assert [r[:3] for r in control] == [(t,61,'repay_gateway@localhost') for t in
                                             ('DashboardFinancialDay','QuarterlyChange')]
        assert json.loads(control[1][3])['loan_id'] == loan
        with closing(connect(sock, ACCOUNTS['REPAYMENT_'])) as repayment:
            args = (loan,'1.00','revoked')
            context = secrets.token_hex(16)
            valid = proof(repayment, keys['REPAYMENT_'],61,context,'post_repayment',args)
            rows(root, "DELETE FROM RolePermission WHERE RoleCode='Borrower' AND PermissionCode='repayment.post'")
            rejected(lambda: call(repayment,'CALL sp_delegated_post_repayment(%s,%s,%s,%s,%s,%s)',
                                   (61,bytes.fromhex(context),valid,*args)), 'Permission denied')
        assert rows(root, """SELECT ActorUserID,TechnicalAccount FROM AuditEvent
            WHERE ContextID=UNHEX(%s) AND Outcome='Denied'""",(context,)) == ((61,'repay_gateway@localhost'),)

        note = post('/notes', {'loanID':loan,'noteText':'Fictional oversight'},admin,status=201)
        post('/notes',{'loanID':loan,'noteText':'Corrected oversight','correctsNoteID':note['noteID']},admin,status=201)
        post(f'/admin/loans/{loan}/evaluate', {}, admin)
        api(port, '/role-assets?role=Borrower', headers=admin)
        api(port, '/role-assets?role=Borrower', headers=owner, status=403)
        post('/role',{'code':'ProofLender','category':'Lender','description':'Test','active':True,'version':None},admin)
        post('/permission',{'role':'ProofLender','permission':'funding.commit','scope':'ALL','version':0},admin)
        assert post('/membership',{'user':64,'role':'ProofLender','grant':True,'actor':61},admin,
                    status=400)['error']['code'] == 'INVALID_INPUT'
        assert rows(root,"SELECT COUNT(*) FROM UserRole WHERE UserID=64 AND RoleCode='ProofLender'") == ((0,),)
        post('/membership',{'user':64,'role':'ProofLender','grant':True},admin)
        post('/workflow',{'action':'CreateDraft','state':'NotCreated','enabled':True,'version':0},admin)
        episode, = rows(root,"SELECT UserRoleID FROM UserRole WHERE UserID=64 AND RoleCode='ProofLender'")
        for event, subject, key in (
            ('RoleConfigured','Role','ProofLender'),
            ('PermissionConfigured','RolePermission','ProofLender/funding.commit'),
            ('RoleGranted','UserRole',str(episode[0])),
            ('WorkflowConfigured','WorkflowTransition','CreateDraft/NotCreated'),
            ('NoteAppended','OversightNote',str(note['noteID'])),
        ):
            assert rows(root, """SELECT ActorUserID,TechnicalAccount,OCTET_LENGTH(ContextID),
                ABS(TIMESTAMPDIFF(SECOND,OccurredAt,fn_temporal_utc()))<30 FROM AuditEvent
                WHERE EventType=%s AND SubjectType=%s AND SubjectKey=%s AND Outcome='Success'""",
                (event,subject,key)) == ((63,'console_operator@localhost',16,1),), event
        for table, event, person, login_name in (
            ('BorrowerProfile','ProfileSaved',61,'borrower_gateway'),
            ('LoanRequest','RequestSubmitted',61,'borrower_gateway'),
            ('RequestEvaluation','AssessmentCompleted',None,'assessment_worker'),
            ('FundingCommitment','CommitmentAccepted',64,'credit_gateway'),
            ('Loan','LoanActivated',64,'credit_gateway'),
            ('Installment','LoanActivated',64,'credit_gateway'),
            ('Repayment','RepaymentPosted',61,'repay_gateway'),
            ('RepaymentAllocation','RepaymentPosted',61,'repay_gateway'),
        ):
            assert rows(root, f"""SELECT COUNT(*) FROM {table}History h JOIN AuditEvent a ON a.ContextID=h.CorrelationID
                WHERE a.EventType=%s AND a.Outcome='Success' AND h.VerifiedUserID <=> %s
                AND COALESCE(a.ActorUserID,a.InitiatingUserID) <=> h.VerifiedUserID
                AND a.TechnicalAccount=h.TechnicalAccount AND h.TechnicalAccount=%s
                AND ABS(TIMESTAMPDIFF(SECOND,h.ValidFrom,a.OccurredAt))<5""",
                (event,person,login_name+'@localhost'))[0][0] > 0, table
        print('PASS all eight production mirrors matched business event, person or worker, login, correlation and time')
        print('PASS attributable role, permission, membership, workflow and note keys')
        # Cancel a draft under the credit login while the borrower still owns it.
        second = int(post('/borrower/requests',payload,owner,status=201)['RequestID'])
        post(f'/requests/{second}/cancel',{'expectedVersion':0,'reason':'Fictional cancellation'},owner)

        # Create an overdue disposable loan without altering an immutable schedule.
        overdue_request = 900
        rows(root, """INSERT INTO LoanRequest
            (RequestID,BorrowerID,Purpose,Principal,InstallmentCount,PolicyCode,RequestState)
            VALUES (%s,62,'Fictional overdue loan',600,3,'D1','Funded')""", (overdue_request,))
        rows(root, """INSERT INTO Loan (LoanID,RequestID,ActivatedAt,LastEvaluatedAt)
            VALUES (900,%s,'2020-01-01','2020-01-01')""", (overdue_request,))
        rows(root, """INSERT INTO Installment VALUES
            (900,1,'2020-02-01',200),(900,2,'2020-03-01',200),(900,3,'2020-04-01',200)""")
        with closing(connect(sock, ACCOUNTS['DELINQUENCY_'])) as worker:
            rows(worker, 'SET @ml_signed_in_user=63')
            call(worker, 'CALL sp_run_due_delinquency(900)')
        assert rows(root, """SELECT ActorUserID,InitiatingUserID,TechnicalAccount FROM AuditEvent
            WHERE EventType='DelinquencyChanged' AND SubjectKey=%s ORDER BY AuditEventID DESC LIMIT 1""",
                    ('900',)) == ((None,None,'delinquency_worker@localhost'),)
        expiry = int(post('/borrower/requests',payload,owner,status=201)['RequestID'])
        post(f'/borrower/requests/{expiry}/submit', {'expectedVersion':0}, owner)
        review(expiry, 2)
        rows(root, 'UPDATE LoanRequest SET FundingDeadlineAt=fn_temporal_utc()-INTERVAL 1 DAY WHERE RequestID=%s',
             (expiry,))
        with closing(connect(sock, ACCOUNTS['EXPIRY_'])) as worker:
            rows(worker, 'SET @ml_signed_in_user=63')
            call(worker, 'CALL sp_expire_request(%s)', (expiry,))
        assert rows(root, """SELECT ActorUserID,InitiatingUserID,TechnicalAccount FROM AuditEvent
            WHERE EventType='RequestExpired' AND SubjectKey=%s""", (expiry,)) == (
                (None,None,'funding_expiry_worker@localhost'),)

        post('/logout', {}, owner)
        post('/borrower/requests', payload, owner, status=401)
        assert rows(root, 'SELECT COUNT(*) FROM DelegationPhase') == ((0,),)
    print('PASS signed HTTP intake, review, funding, activation rollback, repayment, notes, delinquency, policy and cancellation')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upgrade', action='store_true', help='Start with a populated upstream ODS')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='identity-', dir='/tmp') as tmp:
        directory = Path(tmp)
        with server(directory) as (sock, mysql), closing(connect(sock, db=None)) as root:
            keys = install(directory, mysql, root, sock, upgrade=args.upgrade)
            verify_proof_and_grants(sock, root, keys)
            exercise(directory, sock, root, keys)
    if args.upgrade:
        print('PASS populated ODS upgrade preserved existing business and history rows')


if __name__ == '__main__':
    main()
