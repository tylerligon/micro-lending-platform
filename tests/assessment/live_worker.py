"""Real submitted requests + authenticated snapshots; disposable DB from shell runner.
No production keys, private amounts, or raw envelopes are printed.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

import pymysql
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.assessment import assess_request
from app.financial_envelopes import snapshot_decryptor

DB = 'micro_lending_assessment_test'
MYSQL = os.environ.get('MYSQL_BIN', '/usr/local/mysql/bin/mysql')
LOGIN = os.environ.get('MYSQL_LOGIN_PATH', 'cs437')
# This account is created solely for this test with a random password and dropped.
USER = 'assessment_' + uuid.uuid4().hex[:12]
PASSWORD = uuid.uuid4().hex + uuid.uuid4().hex
KEY = AESGCM.generate_key(bit_length=256)
DECRYPT = snapshot_decryptor({'test1': KEY})


def admin(sql):
    return subprocess.run([MYSQL, '--login-path='+LOGIN, '--batch', '--skip-column-names', DB],
                          input=sql, text=True, capture_output=True, check=True).stdout.strip()


def connect():
    return pymysql.connect(unix_socket=os.environ.get('MYSQL_SOCKET', '/tmp/mysql.sock'),
                           user=USER, password=PASSWORD, database=DB, autocommit=True)


def call(conn, sql, args=()):
    with conn.cursor() as c:
        c.execute(sql, args)
        result = c.fetchall()
        while c.nextset():
            pass
        return result


def encrypt(table, binding, column, value):
    nonce = os.urandom(12)
    aad = json.dumps([table, str(binding), column], separators=(',', ':')).encode()
    return b'ML1\x05test1' + nonce + AESGCM(KEY).encrypt(nonce, value.encode(), aad)


def reject(action):
    try:
        action()
    except (pymysql.MySQLError, ValueError):
        return
    raise AssertionError('Expected rejection')


def fixture(conn, name, income='300.00', overdue=False, corrupt=False):
    ((borrower, *_),) = call(conn, 'CALL sp_create_user(1,%s,%s,%s,%s,%s)',
                              (name, name, name, b'fake-email', 'fixture-only'))
    call(conn, "CALL sp_set_role(1,%s,'Borrower',1)", (borrower,))
    call(conn, 'CALL sp_save_profile(%s,NULL,%s,%s,%s,%s)', (borrower, income, '100.00',
         encrypt('BorrowerProfile',borrower,'MonthlyIncomeCipher',income),
         encrypt('BorrowerProfile',borrower,'ExternalObligationsCipher','100.00')))
    if overdue:
        ((old, *_),) = call(conn, "CALL sp_create_loan_request(%s,'Existing loan','600',3)", (borrower,))
        admin(f"UPDATE LoanRequest SET RequestState='Funded' WHERE RequestID={old}; "
              f"INSERT INTO Loan(RequestID,ActivatedAt,LastEvaluatedAt) VALUES({old},'2020-01-01','2020-01-01'); "
              "SET @loan=LAST_INSERT_ID(); INSERT INTO Installment(LoanID,InstallmentNumber,DueDate,ScheduledPrincipal) "
              "VALUES(@loan,1,'2020-02-01',200),(@loan,2,'2020-03-01',200),(@loan,3,'2020-04-01',200);")
    ((request, *_),) = call(conn, "CALL sp_create_loan_request(%s,'Worker fixture','600',3)", (borrower,))
    ((rid, version, profile_version, context, when, ic, oc, burden, clear),) = call(
        conn, 'CALL sp_prepare_submission(%s,%s,0)', (borrower, request))
    # Authenticate current profile before producing fresh request-bound submission envelopes.
    def profile_value(blob, column):
        aad=json.dumps(['BorrowerProfile',str(borrower),column],separators=(',', ':')).encode()
        return AESGCM(KEY).decrypt(blob[9:21],blob[21:],aad).decode()
    retained_income=profile_value(ic,'MonthlyIncomeCipher')
    retained_obligations=profile_value(oc,'ExternalObligationsCipher')
    income_cipher=encrypt('LoanRequest',request,'SubmittedIncomeCipher',retained_income)
    if corrupt:
        income_cipher=income_cipher[:-1]+bytes([income_cipher[-1]^1])
    result=call(conn,'CALL sp_submit_request(%s,%s,%s,%s,%s,%s,%s,%s)',
        (borrower,request,bytes.fromhex(context),retained_income,retained_obligations,income_cipher,
         encrypt('LoanRequest',request,'SubmittedObligationsCipher',retained_obligations),
         encrypt('RequestEvaluation',f'{request}/Submission/{context.lower()}',
                 'PlatformBurdenCipher',format(burden,'.2f'))))
    return borrower, request, result[0][3]


def evidence(request):
    return admin(f"SELECT r.RequestState,COALESCE(e.Result,'NULL'),IF(e.CompletedAt IS NULL,0,1),"
                 "(SELECT COUNT(*) FROM AuditEvent WHERE EventType='AssessmentCompleted' AND SubjectType='RequestEvaluation' AND SubjectKey=CAST(e.EvaluationID AS CHAR)),"
                 "(SELECT COUNT(*) FROM RequestEvaluationHistory h WHERE h.EvaluationID=e.EvaluationID) "
                 "FROM LoanRequest r JOIN RequestEvaluation e USING(RequestID) "
                 f"WHERE r.RequestID={request} AND e.EvaluationKind='Submission'")


def failure_reasons(request):
    return admin("SELECT CONCAT_WS('|',EventType,Outcome,ReasonCode,ServiceActor,TechnicalAccount) "
                 "FROM AuditEvent WHERE SubjectType='Attempt' "
                 f"AND SubjectKey='AssessRequest/{request}' ORDER BY AuditEventID").splitlines()


def assert_success_audit(request, evaluation):
    event = admin(f"""SELECT CONCAT_WS('|',a.Outcome,a.ServiceActor,a.TechnicalAccount)
        FROM AuditEvent a JOIN RequestEvaluation e ON e.EvaluationID={evaluation}
        WHERE a.EventType='AssessmentCompleted' AND a.SubjectType='RequestEvaluation'
          AND a.SubjectKey=CAST(e.EvaluationID AS CHAR) AND a.ContextID=e.ContextID
          AND a.ActorUserID IS NULL AND a.ActingRoleCode IS NULL
          AND a.InitiatingUserID IS NULL AND a.OperationID IS NULL""")
    assert event == f'Success|Assessment|{USER}@localhost'
    fields = admin(f"""SELECT c.FieldName, COALESCE(c.OldValue,'NULL'), COALESCE(c.NewValue,'NULL')
        FROM AuditChange c JOIN AuditEvent a USING(AuditEventID)
        WHERE a.EventType='AssessmentCompleted' AND a.SubjectType='RequestEvaluation'
          AND a.SubjectKey='{evaluation}' ORDER BY c.FieldName""").splitlines()
    completed = admin(f'SELECT CompletedAt FROM RequestEvaluation WHERE EvaluationID={evaluation}')
    assert fields == [
        'AffordabilityPass\tNULL\t1', f'CompletedAt\tNULL\t{completed}',
        'NoDelinquencyPass\t1\t1', f'RequestID\tNULL\t{request}',
        'RequestState\tSubmitted\tPendingReview', 'Result\tNULL\tPass',
    ]


def main():
    admin(f"CREATE USER '{USER}'@'localhost' IDENTIFIED BY '{PASSWORD}'; " + ' '.join(
        f"GRANT EXECUTE ON PROCEDURE {DB}.{routine} TO '{USER}'@'localhost';" for routine in
        ('sp_create_user','sp_set_role','sp_save_profile','sp_create_loan_request',
         'sp_prepare_submission','sp_submit_request','sp_prepare_assessment','sp_assess_request',
         'sp_abort_assessment_cipher')))
    try:
        with connect() as conn:
            borrower, passed, evaluation = fixture(conn,'worker_pass')
            _, failed, _ = fixture(conn,'worker_short','299.99')
            _, overdue, _ = fixture(conn,'worker_overdue','500.00',overdue=True)
            _, corrupt, _ = fixture(conn,'worker_invalid_cipher',corrupt=True)
            # Edited profile must not affect frozen submission decryption or outcome.
            call(conn,'CALL sp_save_profile(%s,0,%s,%s,%s,%s)',(borrower,'1.00','100.00',b'changed',b'changed'))
            # A low privilege account has no direct table reads/writes.
            admin(f"REVOKE EXECUTE ON PROCEDURE {DB}.sp_prepare_assessment FROM '{USER}'@'localhost'")
            try:
                call(conn,'CALL sp_prepare_assessment(%s)',(passed,))
            except pymysql.MySQLError as error:
                assert error.args[0]==1370
            else:
                raise AssertionError('Assessment prepare ran without the required grant')
            finally:
                admin(f"GRANT EXECUTE ON PROCEDURE {DB}.sp_prepare_assessment TO '{USER}'@'localhost'")
            reject(lambda: call(conn,'SELECT * FROM BorrowerProfile'))
            reject(lambda: call(conn,"UPDATE LoanRequest SET RequestState='PendingReview'"))
            reject(lambda: call(conn,'CALL sp_assess_request(%s,NULL,NULL,NULL,NULL,NULL,NULL)',(passed,)))
            call(conn,'CALL sp_prepare_assessment(%s)',(passed,))
            conn.commit()
            reject(lambda: call(conn,'CALL sp_assess_request(%s,NULL,NULL,NULL,NULL,NULL,NULL)',(passed,)))
            reject(lambda: call(conn,"CALL sp_record_assessment_failure(1,1644,'CIPHER_INVALID')"))
            reject(lambda: assess_request(conn,999998,DECRYPT))
            assert failure_reasons(999998)==[f'AttemptRejected|Denied|UNKNOWN_TARGET|Assessment|{USER}@localhost']
            # A separate prepared transaction holds the policy lock until rollback.
            with connect() as blocker:
                call(blocker,'CALL sp_prepare_assessment(%s)',(passed,))
                call(conn,'SET SESSION innodb_lock_wait_timeout=1')
                reject(lambda: assess_request(conn,passed,DECRYPT))
                blocker.rollback()
            assert failure_reasons(passed)[-1]==f'TransactionFailed|Failed|DB_LOCK_TIMEOUT|Assessment|{USER}@localhost'
            before=evidence(passed)
            call(conn,'SET @interrupt=1')
            reject(lambda: assess_request(conn,passed,DECRYPT))
            call(conn,'SET @interrupt=0')
            assert evidence(passed)==before=='Submitted\tNULL\t0\t0\t1'
            assert failure_reasons(passed)[-1]==f'TransactionFailed|Failed|INTEGRITY_FAILURE|Assessment|{USER}@localhost'
            print('interruption:',before.replace('\t',' | '))
            result=assess_request(conn,passed,DECRYPT)
            assert result['EvaluationID']==evaluation and result['Result']=='Pass'
            assert admin(f"SELECT COUNT(*) FROM RequestEvaluationHistory h JOIN RequestEvaluation e USING(EvaluationID) WHERE e.EvaluationID={evaluation} AND h.CompletedAt IS NOT NULL AND h.CorrelationID=e.ContextID")=='1'
            assert_success_audit(passed,evaluation)
            after=evidence(passed)
            assert after=='PendingReview\tPass\t1\t1\t2'
            assert assess_request(conn,passed,DECRYPT)==result and evidence(passed)==after
            print('pass/retry:',after.replace('\t',' | '))
            result=assess_request(conn,failed,DECRYPT)
            assert result['Result']=='Fail' and result['AffordabilityPass']==0
            print('rejection:',evidence(failed).replace('\t',' | '))
            result=assess_request(conn,overdue,DECRYPT)
            assert result['Result']=='Fail' and result['AffordabilityPass']==1 and result['NoDelinquencyPass']==0
            bad_before=evidence(corrupt)
            reject(lambda: assess_request(conn,corrupt,DECRYPT))
            assert evidence(corrupt)==bad_before
            assert failure_reasons(corrupt)==[f'AttemptRejected|Denied|CIPHER_INVALID|Assessment|{USER}@localhost']
            _, concurrent, _=fixture(conn,'worker_concurrent')
        def run_one():
            with connect() as conn:
                return assess_request(conn,concurrent,DECRYPT)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _: run_one(),range(2)))
        assert results[0]==results[1] and evidence(concurrent)=='PendingReview\tPass\t1\t1\t2'
        print('Authenticated worker, restricted grants, temporal rollback and concurrent retry checks passed')
    finally:
        admin(f"DROP USER '{USER}'@'localhost'")


if __name__=='__main__':
    main()
