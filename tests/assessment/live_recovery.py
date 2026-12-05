"""Kill Lending between submit commit and assessment, then verify automatic recovery."""
from contextlib import closing
from datetime import datetime, timezone
from http.client import RemoteDisconnected
from pathlib import Path
import json
import secrets
import tempfile
import time

import pymysql

from live_credit import ROOT, ODS, set_clock, connect, draft, login, process, profile, rows, server, service_ports
from live_credit import setup, submission, submit
from assessment import assess_request
from delegated_identity import DelegatedIdentity
from financial_envelopes import encrypt_envelope, snapshot_decryptor


def query_queue(worker):
    with worker.cursor() as cursor:
        cursor.execute('CALL sp_pending_assessment_requests(0,NULL)')
        (through,), = cursor.fetchall()
        cursor.nextset()
        pending = cursor.fetchall()
        while cursor.nextset():
            pass
        return through, pending


def await_state(predicate, description):
    deadline = time.monotonic() + 35
    while not predicate():
        assert time.monotonic() < deadline, description
        time.sleep(0.1)


def exercise(directory, root, sock, key, env, year):
    port, *_ = service_ports()
    killer = directory / 'lending_crash.py'
    killer.write_text(f"""import os
import signal
import sys
sys.path.insert(0, {str(ROOT / 'app')!r})
import borrower_intake
from lending_service import main

def interrupt(*args):
    os.kill(os.getpid(), signal.SIGKILL)

borrower_intake.assess_request = interrupt
main()
""")
    set_clock(root, f'{year}-01-15T12:00:00Z')
    with process(directory, 'lending', port, str(killer), env):
        borrower = login(port, 'large-pair')
        profile(port, borrower, '300.00')
        request = draft(port, borrower, '600.00')
        other_draft = draft(port, borrower, '600.00')
        request_id = int(request['RequestID'])
        try:
            submit(port, borrower, request)
        except (RemoteDisconnected, ConnectionResetError):
            pass
        else:
            raise AssertionError('The submission response survived the simulated process crash')

    original = submission(root, request_id)
    evaluation = original[0]
    assert original[4:] == (None, None, None, 'Submitted')
    assert rows(root, "SELECT RowVersion FROM LoanRequest WHERE RequestID=%s", (request_id,)) == ((1,),)
    print('Recovery: process died after commit; one retained evaluation, Submitted, version 1', flush=True)

    def history():
        return rows(root, """SELECT VerifiedUserID,TechnicalAccount,LOWER(HEX(CorrelationID)),
                             CompletedAt IS NOT NULL FROM RequestEvaluationHistory
                             WHERE EvaluationID=%s ORDER BY HistoryID""", (evaluation,))

    def successes():
        return rows(root, """SELECT ActorUserID,InitiatingUserID,ServiceActor,TechnicalAccount,LOWER(HEX(ContextID))
                            FROM AuditEvent WHERE EventType='AssessmentCompleted'
                            AND SubjectType='RequestEvaluation' AND SubjectKey=%s""", (str(evaluation),))

    assert history() == ((70, 'borrower_gateway@localhost', original[1], 0),)
    assert successes() == ()

    # Change the live profile through its scoped routine. A recalculation would
    # now fail affordability, while the committed $300/$100 snapshot still passes.
    with closing(connect(sock, 'borrower_gateway', ODS)) as intake:
        try:
            query_queue(intake)
        except pymysql.MySQLError as error:
            assert error.args[0] == 1370
        else:
            raise AssertionError('Intake account can enumerate assessment work')
        income = encrypt_envelope('test', key, 'BorrowerProfile', 70, 'MonthlyIncomeCipher', '1.00')
        debt = encrypt_envelope('test', key, 'BorrowerProfile', 70, 'ExternalObligationsCipher', '100.00')
        keys = json.loads((directory / 'delegation-env.json').read_text())
        with intake.cursor() as cursor:
            identity = DelegatedIdentity(intake, bytes.fromhex(keys['LENDING_INTAKE_DELEGATION_KEY_HEX']),
                                         70, secrets.token_hex(16))
            identity.execute(cursor, 'save_profile', 0, '1.00', '100.00', income, debt)
            while cursor.nextset():
                pass

    with closing(connect(sock, 'assessment_worker', ODS)) as worker:
        assert query_queue(worker) == (int(other_draft['RequestID']), ())
    set_clock(root, f'{year}-01-15T12:00:11Z')
    with closing(connect(sock, 'assessment_worker', ODS)) as worker:
        assert query_queue(worker) == (int(other_draft['RequestID']), ((request_id,),))

    rows(root, f"""CREATE TRIGGER test_recovery_failure BEFORE UPDATE ON RequestEvaluation
        FOR EACH ROW BEGIN IF NEW.EvaluationID={evaluation} AND NEW.CompletedAt IS NOT NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Injected recovery failure'; END IF; END""")

    def failures():
        return rows(root, """SELECT ActorUserID,ServiceActor,TechnicalAccount,ReasonCode
                            FROM AuditEvent WHERE EventType='TransactionFailed' AND SubjectKey=%s""",
                    (f'AssessRequest/{request_id}',))

    # Two restarted processes can discover the same row. Neither needs an HTTP
    # session, and any duplicate finish must be a read-only replay.
    another, *_ = service_ports()
    replica_dir = directory / 'replica'
    replica_dir.mkdir()
    env = {**env, **json.loads((directory/'delegation-env.json').read_text())}
    with process(directory, 'lending', port, 'app/lending_service.py', env):
        await_state(failures, 'Background worker did not attempt assessment')
        assert set(failures()) == {(None, 'Assessment', 'assessment_worker@localhost', 'INTEGRITY_FAILURE')}
        assert submission(root, request_id) == original and successes() == () and len(history()) == 1
        rows(root, 'DROP TRIGGER test_recovery_failure')
        with process(replica_dir, 'lending', another, 'app/lending_service.py', env):
            await_state(lambda: bool(successes()), 'No automatic completion after the fault cleared')
            completed = submission(root, request_id)
            assert completed[:4] == original[:4]
            assert completed[4:] == (1, 'Pass', 'AFFORDABILITY_PASS; NO_DELINQUENCY', 'PendingReview')
            assert successes() == ((None, None, 'Assessment', 'assessment_worker@localhost', original[1]),)
            assert history() == ((70, 'borrower_gateway@localhost', original[1], 0),
                                 (None, 'assessment_worker@localhost', original[1], 1))
            with closing(connect(sock, 'assessment_worker', ODS)) as worker:
                assert query_queue(worker) == (int(other_draft['RequestID']), ())
                replay = assess_request(worker, request_id, snapshot_decryptor({'test': key}))
                assert (replay['EvaluationID'], replay['Result']) == (evaluation, 'Pass')
            assert submission(root, request_id) == completed and len(successes()) == 1 and len(history()) == 2
            assert rows(root, "SELECT RowVersion FROM LoanRequest WHERE RequestID=%s", (request_id,)) == ((2,),)
    print('Recovery: failed attempt rolled back; no borrower retry; same evaluation, PendingReview/Pass, '
          'version 2, one completion event and two history versions', flush=True)


def main():
    year = datetime.now(timezone.utc).year + 1
    with tempfile.TemporaryDirectory(prefix='assessment-recovery-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory, fixed_clock=True) as (sock, mysql), closing(connect(sock)) as root:
            key, env = setup(directory, sock, mysql, root)
            exercise(directory, root, sock, key, env, year)


if __name__ == '__main__':
    main()
