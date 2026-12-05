"""Verify the review queue in Chrome against disposable Lending and MySQL."""
import base64
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/services'))
from live import ODS, connect, denied, install, process, rows, server, service_ports
from security import hash_password


def exercise(directory, sock, root):
    password = 'Fictional test password'
    hashed = hash_password(password)
    for user_id, login, role in ((70, 'review-borrower', 'Borrower'), (74, 'review-admin', 'Administrator')):
        rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
            VALUES (%s,%s,%s,%s,X'01',%s)""", (user_id, login, login, login, hashed))
        rows(root, 'INSERT INTO UserRole(UserID,RoleCode) VALUES (%s,%s)', (user_id, role))
    rows(root, 'UPDATE `User` SET PasswordHash=%s WHERE UserID=301', (hashed,))
    ring = directory / 'keys.json'
    ring.write_text(json.dumps({'current':'test','keys':{'test':base64.b64encode(secrets.token_bytes(32)).decode()}}))
    ring.chmod(0o600)
    port, *_ = service_ports()
    env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
               MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], LENDING_MYSQL_USER='console_operator',
               MYSQL_LOGIN_PATH='cs437-isolated-no-login-path', LENDING_INTAKE_KEYRING=str(ring),
               LENDING_INTAKE_MYSQL_USER='borrower_gateway', LENDING_ASSESSMENT_MYSQL_USER='assessment_worker',
               LENDING_CREDIT_KEYRING=str(ring), LENDING_CREDIT_MYSQL_USER='credit_gateway',
               ENTITLEMENTS_LOG_DIR=str(directory / 'telemetry'))
    command = ['node', str(ROOT / 'tests/review/browser.cjs'), str(port)]
    with process(directory, 'lending', port, 'app/lending_service.py', env), subprocess.Popen(
            command, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as browser:
        def send(value):
            print(value, file=browser.stdin, flush=True)

        def phase(name):
            stage, _, details = browser.stdout.readline().strip().partition(' ')
            assert stage == name, (stage, details)
            return json.loads(details)

        try:
            send(password)
            opened = phase('opened')
            request = opened['request']
            before = rows(root, 'SELECT RequestState,RowVersion FROM LoanRequest WHERE RequestID=%s', (request,))
            field = "WHERE FormCode='review' AND FieldCode='reason'"
            rows(root, "UPDATE BorrowerFormField SET Label='Short review reason',MaxLength=12 " + field)
            send('continue')
            refreshed = phase('refreshed')
            assert rows(root, 'SELECT RequestState,RowVersion FROM LoanRequest WHERE RequestID=%s', (request,)) == before
            assert rows(root, 'SELECT COUNT(*) FROM RequestEvaluation WHERE RequestID=%s AND FinalReviewMarker=1',
                        (request,)) == ((0,),)
            for context in refreshed['contexts']:
                assert rows(root, 'SELECT Outcome,ReasonCode FROM AuditEvent WHERE ContextID=UNHEX(%s)', (context,)) == (
                    ('Denied', 'INVALID_INPUT'),)
            rows(root, "UPDATE BorrowerFormField SET Label='Decision reason',MaxLength=1000 " + field)
            send('continue')
            output, _ = browser.communicate(timeout=90)
            assert browser.returncode == 0
            print('PASS old review form and direct POST rejected against new limit; refresh showed new label and limit')
            return json.loads(output)
        finally:
            if browser.poll() is None:
                browser.terminate()


def verify(root, decisions, sock):
    for decision, event, state, reason in (
        ('Approve','ReviewApproved','OpenFunding','Verified the frozen inputs.'),
        ('Reject','ReviewRejected','Rejected','Application evidence was incomplete.'),
    ):
        request_id = decisions[decision]
        decision_rows = rows(root, """SELECT r.RequestState,e.Decision,e.Reason,e.AdministratorID,e.EvaluationID,
              e.DecidedAt,r.FundingDeadlineAt,r.TerminalReason
            FROM RequestEvaluation e JOIN LoanRequest r USING(RequestID)
            WHERE RequestID=%s AND e.FinalReviewMarker=1""", (request_id,))
        [(stored_state, stored_decision, stored_reason, actor, evaluation, when, deadline, terminal)] = decision_rows
        assert (stored_state, stored_decision, stored_reason, actor) == (state, decision, reason, 74)
        if decision == 'Approve':
            assert (deadline - when).total_seconds() == 14 * 86400
        else:
            assert deadline is None
        assert terminal == (reason if decision == 'Reject' else None)
        assert rows(root, """SELECT ActorUserID,TechnicalAccount,OccurredAt
            FROM AuditEvent WHERE EventType=%s AND SubjectType='RequestEvaluation' AND SubjectKey=%s""",
                    (event, str(evaluation))) == ((74,'credit_gateway@localhost',when),)
        assert rows(root, """SELECT VerifiedUserID,TechnicalAccount FROM LoanRequestHistory
            WHERE RequestID=%s AND RequestState=%s""", (request_id,state)) == ((74,'credit_gateway@localhost'),)

    assert rows(root, """SELECT COUNT(*) FROM RequestEvaluation
        WHERE RequestID=%s AND FinalReviewMarker=1""", (decisions['FailedAssessment'],)) == ((0,),)


    (pending, submitted), = rows(root, """SELECT RequestID,SubmittedAt FROM LoanRequest
        WHERE RequestState='PendingReview' ORDER BY RequestID LIMIT 1""")
    rows(root, """INSERT INTO OversightNote (RequestID,AdministratorID,CreatedAt,NoteText)
         VALUES (%s,74,%s,'Early note'),(%s,74,%s+INTERVAL 1 SECOND,'Latest note')""",
         (pending, submitted, pending, submitted))
    with closing(connect(sock, 'credit_gateway', ODS)) as gateway, gateway.cursor() as cursor:
        cursor.execute('SET @ml_signed_in_user=5')
        cursor.execute("CALL sp_review_queue_page('PendingReview',NULL,NULL,NULL,NULL)")
        cursor.nextset()
        cursor.nextset()
        note = next(row[-1] for row in cursor.fetchall() if row[0] == str(pending))
        assert (note - submitted).total_seconds() == 1


def main():
    with tempfile.TemporaryDirectory(prefix='review-browser-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock, mysql), closing(connect(sock)) as root:
            install(directory, mysql, root)
            for account in ('borrower_gateway', 'assessment_worker', 'credit_gateway'):
                rows(root, f"CREATE USER '{account}'@'localhost'")
            for filename in ('borrower_intake_grants.sql','credit_workflow_grants.sql','review_queue_grants.sql'):
                grants = directory / filename
                grants.write_text((ROOT / 'database' / filename).read_text()
                                  .replace('micro_lending_midterm_demo', ODS)
                                  .replace("'console_operator'", "'credit_gateway'"))
                mysql(grants, ODS)
            with closing(connect(sock, 'credit_gateway', ODS)) as gateway:
                denied(gateway, 'SELECT SubmittedIncomeCipher FROM LoanRequest')
            verify(root, exercise(directory, sock, root), sock)
    print('PASS browser review queue, paging, redaction, workflow, decisions, and database audit')


if __name__ == '__main__':
    main()
