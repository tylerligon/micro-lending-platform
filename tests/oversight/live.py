"""Exercise FR-23 and AC-18 on a new private MySQL instance and the real console."""
import argparse
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

from pymysql import MySQLError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/integration'))
from assessment_adjacent import DEMO, connect, console, grant, install, login_paths, rows, server
from security import hash_password


def client(url, user=None, password=None):
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    csrf = None

    def request(path, data=None, *, status=200, method=None, token=True):
        headers = {'Content-Type': 'application/json'}
        if token and csrf:
            headers['X-CSRF-Token'] = csrf
        body = json.dumps(data).encode() if data is not None else None
        call = Request(url + path, body, headers, method=method)
        try:
            with opener.open(call, timeout=10) as response:
                actual, content = response.status, response.read()
        except HTTPError as error:
            actual, content = error.code, error.read()
        assert actual == status, (path, actual, status, content)
        if content and content.startswith(b'{'):
            return json.loads(content)
        return content

    if user:
        csrf = request('/login', {'login': user, 'password': password})['csrf']
    return request


def finance(connection):
    return {table: set(rows(connection, f'SELECT * FROM `{table}`')) for table in (
        'LoanRequest', 'RequestEvaluation', 'FundingCommitment', 'OperationReceipt',
        'Loan', 'Installment', 'Repayment', 'RepaymentAllocation',
    )}


def error_number(connection, command, expected):
    try:
        rows(connection, command)
    except MySQLError as error:
        assert error.args[0] == expected, (command, error.args)
    else:
        raise AssertionError(f'Unexpected SQL success for {command}')


def audit(connection, note, target, *, corrects=None):
    notes = rows(connection, """
        SELECT a.ActorUserID, a.ActingRoleCode, a.ServiceActor, a.InitiatingUserID,
            a.TechnicalAccount, a.Outcome, LENGTH(a.ContextID), a.ContextID <> REPEAT(CHAR(0),16),
            a.OccurredAt>=n.CreatedAt, c.FieldName, c.NewValue
        FROM AuditEvent a
        JOIN OversightNote n ON CAST(n.NoteID AS CHAR)=a.SubjectKey
        JOIN AuditChange c USING (AuditEventID)
        WHERE a.SubjectType='OversightNote' AND a.EventType='NoteAppended' AND n.NoteID=%s
    """, (note,))
    fields = {target}
    if corrects is not None:
        fields.add(('CorrectsNoteID', corrects))
    assert {(field, value) for *_, field, value in notes} == fields, notes
    assert all(row[:9] == (5, 'Administrator', None, None, 'console_operator@localhost',
                           'Success', 16, 1, 1) for row in notes), notes


def exercise(directory, sock, script, *, browser=False):
    install(directory, script, DEMO)
    with connect(sock, db=DEMO) as root:
        for account in ('console_operator', 'notes_unprivileged'):
            rows(root, f"CREATE USER '{account}'@'localhost'")
        for filename in ('entitlements_console_grants.sql', 'oversight_notes_grants.sql'):
            grant(directory, script, DEMO, filename, DEMO)
        password = secrets.token_urlsafe(18)
        rows(root, 'UPDATE `User` SET PasswordHash=%s', (hash_password(password),))
        assert rows(root, "SELECT Result FROM RequestEvaluation WHERE RequestID=101 AND EvaluationKind='Submission'") == (('Pass',),)
        seeded = rows(root, 'SELECT * FROM OversightNote ORDER BY NoteID')
        assert len(seeded) == 2
        before = finance(root)
        balance = "SELECT OutstandingPrincipal FROM v_loan_balances WHERE LoanID=501"
        before_balance = rows(root, balance)
        assert before_balance and before_balance[0][0] > 0
        env = {**login_paths(directory, sock, {'notes': 'console_operator'}),
               'MYSQL_LOGIN_PATH': 'notes', 'ENTITLEMENTS_DATABASE': DEMO}
        with console(directory, env) as url:
            admin = client(url, 'demo5', password)
            auditor = client(url, 'demo6', password)
            borrower = client(url, 'demo1', password)
            lender = client(url, 'demo2', password)
            anonymous = client(url)

            endpoint = '/notes?loanID=501'
            original = {'loanID': '501', 'noteText': 'Verify <receipt>\r\nSecond line · café 💬'}
            anonymous(endpoint, status=401)
            anonymous('/notes', original, status=401)
            admin('/notes', original, status=403, token=False)
            for user in (borrower, lender):
                user(endpoint, status=403)
                user('/notes', original, status=403)
            auditor('/notes', original, status=403)
            admin('/notes', {**original, 'administratorID': 1}, status=400)
            admin('/notes', {**original, 'requestID': 101}, status=400)
            admin('/notes', {**original, 'noteText': '\t\r\n'}, status=400)
            admin('/notes', {**original, 'noteText': 'x' * 4001}, status=400)
            admin('/notes', {**original, 'loanID': '18446744073709551615'}, status=400)
            admin(endpoint + '&loanID=502', status=400)

            first = admin('/notes', original, status=201)
            correction = {'noteText': 'Correction: follow up tomorrow.', 'correctsNoteID': first['noteID']}
            wrong = admin('/notes', {'loanID': 502, **correction}, status=400)
            admin('/notes', {'requestID': 101, **correction}, status=400)
            second = admin('/notes', {'loanID': 501, **correction}, status=201)
            request_note = admin('/notes', {'requestID': 101, 'noteText': 'Retain assessment follow-up.'}, status=201)
            assert admin('/notes?requestID=101')['notes'][0]['noteID'] == request_note['noteID']
            at_limit = '🔎' * 4000
            admin('/notes', {'requestID': 101, 'noteText': at_limit}, status=201)
            assert admin('/notes?requestID=101')['notes'][-1]['noteText'] == at_limit
            admin('/notes', {'loanID': 501, 'noteText': 'Replace'}, method='PATCH', status=501)
            admin('/notes', {'loanID': 501, 'noteText': 'Replace'}, method='DELETE', status=501)

            admin_history, auditor_history = admin(endpoint), auditor(endpoint)
            assert admin_history['canAppend'] and not auditor_history['canAppend']
            assert admin_history['notes'] == auditor_history['notes']
            assert admin_history['nextCursor'] is None
            assert [note['noteID'] for note in admin_history['notes']] == ['901', '902', first['noteID'], second['noteID']]
            prior, followup = admin_history['notes'][-2:]
            assert prior['noteText'] == original['noteText'] and prior['correctsNoteID'] is None
            assert followup['noteText'] == correction['noteText'] and followup['correctsNoteID'] == prior['noteID']
            assert prior['administratorID'] == followup['administratorID'] == '5'
            assert prior['requestID'] is None and prior['loanID'] == '501'
            assert first['createdAt'] == prior['createdAt'] <= second['createdAt'] == followup['createdAt']
            assert prior['createdAt'].endswith('Z')
            assert admin(endpoint + '&after=' + prior['noteID'])['notes'] == [followup]
            audit(root, first['noteID'], ('LoanID', '501'))
            audit(root, second['noteID'], ('LoanID', '501'), corrects=first['noteID'])
            audit(root, request_note['noteID'], ('RequestID', '101'))
            rejected = rows(root, """SELECT SubjectKey,ReasonCode FROM AuditEvent
                WHERE Outcome='Denied' AND ContextID=UNHEX(%s)""", (wrong['error']['context_id'],))
            assert rejected == (('POST /notes loan:502', 'INVALID_INPUT'),), rejected

            # Failure after the note insert must roll back both business evidence and the note.
            rows(root, """CREATE TRIGGER notes_test_audit_failure BEFORE INSERT ON AuditEvent
                FOR EACH ROW BEGIN
                    IF NEW.EventType='NoteAppended' THEN
                        SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=1105, MESSAGE_TEXT='Injected audit failure';
                    END IF;
                END""")
            failure = admin('/notes', original, status=503)
            rows(root, 'DROP TRIGGER notes_test_audit_failure')
            assert admin(endpoint) == admin_history
            assert rows(root, """SELECT EventType,Outcome FROM AuditEvent
                WHERE ContextID=UNHEX(%s)""", (failure['error']['context_id'],)) == (('TransactionFailed', 'Failed'),)

            with connect(sock, 'console_operator', DEMO) as gateway:
                error_number(gateway, "CALL sp_append_note(1,NULL,501,'ordinary user',NULL)", 1644)
                error_number(gateway, 'CALL sp_read_notes(2,NULL,501,0)', 1644)
                error_number(gateway, f"CALL sp_append_note(5,NULL,502,'wrong loan',{first['noteID']})", 1644)
                error_number(gateway, "UPDATE OversightNote SET NoteText='edit' WHERE NoteID=901", 1142)
                error_number(gateway, 'DELETE FROM OversightNote WHERE NoteID=901', 1142)
                error_number(gateway, 'SELECT * FROM OversightNote', 1142)
                error_number(gateway, "INSERT INTO OversightNote (LoanID,AdministratorID,NoteText) VALUES (501,5,'bypass')", 1142)
            with connect(sock, 'notes_unprivileged') as unprivileged:
                error_number(unprivileged, f"CALL {DEMO}.sp_append_note(5,NULL,501,'forged actor',NULL)", 1370)
                error_number(unprivileged, f'CALL {DEMO}.sp_read_notes(5,NULL,501,0)', 1370)
            error_number(root, "UPDATE OversightNote SET NoteText='edit' WHERE NoteID=901", 1644)
            error_number(root, 'DELETE FROM OversightNote WHERE NoteID=902', 1644)

            if browser:
                subprocess.run(['node', str(Path(__file__).with_name('browser.cjs')), url],
                               input=json.dumps({'password': password}), text=True, check=True, timeout=60)
            rows(root, "CALL sp_set_role(5,6,'Auditor',FALSE)")
            auditor(endpoint, status=403)
            assert admin(endpoint) == admin_history

        assert rows(root, 'SELECT * FROM OversightNote WHERE NoteID IN (901,902) ORDER BY NoteID') == seeded
        assert before == finance(root)
        assert rows(root, balance) == before_balance
        print(f'PASS FR-23/AC-18 on MySQL {rows(root, "SELECT VERSION()")[0][0]}; loan 501 balance {before_balance[0][0]:.2f} unchanged')
        print('PASS retained notes, typed targets, permissions, live revocation, immutable rows and atomic audit')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', action='store_true', help='also exercise the form in real Chromium')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='mlnotes-', dir='/tmp') as temporary:
        directory = Path(temporary)
        with server(directory) as (sock, script):
            exercise(directory, sock, script, browser=args.browser)
