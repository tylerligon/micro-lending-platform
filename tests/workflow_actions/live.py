"""Verify signed Administrator cancellation and recurring funding expiry on a built ODS."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/assessment'))
from live_credit import assess_draft, fund, profile, review, setup
from live import ODS, api, connect, denied, login, process, rows, server, service_ports, set_clock


LOOKUP = '/admin/review/cancellation'


def read(port, admin, request_id):
    return api(port, f'{LOOKUP}?requestID={request_id}', headers=admin)


def terminal(root, request_id, state, owner, reason, count, at=None):
    command = 'RequestCancelled' if state == 'Cancelled' else 'RequestExpired'
    account = 'credit_gateway' if owner is not None else 'funding_expiry_worker'
    [(recorded_at, actor, role, service, user, context, reason_code)] = rows(root, """
        SELECT OccurredAt,ActorUserID,ActingRoleCode,ServiceActor,TechnicalAccount,LOWER(HEX(ContextID)),ReasonCode
        FROM AuditEvent WHERE EventType=%s AND Outcome='Success' AND SubjectType='LoanRequest' AND SubjectKey=%s
    """, (command, request_id))
    assert (actor, role, service, user, reason_code) == (
        (owner, 'Administrator', None, 'credit_gateway@localhost', 'ADMIN_DECISION') if owner is not None else
        (None, None, 'Expiration', 'funding_expiry_worker@localhost', 'WORKER_EXPIRED'))
    if at is not None:
        assert recorded_at == at.replace(tzinfo=None)
    assert rows(root, 'SELECT RequestState,TerminalReason FROM LoanRequest WHERE RequestID=%s',
                (request_id,)) == ((state, reason),)
    assert rows(root, """SELECT VerifiedUserID,TechnicalAccount,LOWER(HEX(CorrelationID)),ValidFrom
        FROM LoanRequestHistory WHERE RequestID=%s AND RequestState=%s ORDER BY HistoryID""",
        (request_id, state)) == ((owner, account + '@localhost', context, recorded_at),)
    assert rows(root, 'SELECT LoanID FROM Loan WHERE RequestID=%s', (request_id,)) == ()
    assert rows(root, """SELECT CommitmentState,ReleasedAt FROM FundingCommitment
        WHERE RequestID=%s ORDER BY CommitmentID""", (request_id,)) == (('Released', recorded_at),) * count
    assert rows(root, """SELECT ServiceActor,InitiatingUserID,TechnicalAccount,OccurredAt FROM AuditEvent
        WHERE EventType='CommitmentReleased' AND ContextID=UNHEX(%s) ORDER BY AuditEventID""",
        (context,)) == (('Release', owner, account + '@localhost', recorded_at),) * count
    assert rows(root, """SELECT OldValue,NewValue FROM AuditChange JOIN AuditEvent USING(AuditEventID)
        WHERE EventType=%s AND ContextID=UNHEX(%s) AND FieldName='RequestState'""",
        (command, context)) == (('OpenFunding', state),)
    return {'requestID': request_id, 'state': state, 'released': count, 'loans':0,
            'actor':owner, 'technicalAccount':user, 'context':context,
            'occurredAt':recorded_at.isoformat(timespec='microseconds') + 'Z'}


def await_state(root, request_id, state):
    stop = time.monotonic() + 20
    while time.monotonic() < stop:
        actual, = rows(root, 'SELECT RequestState FROM LoanRequest WHERE RequestID=%s', (request_id,))
        if actual == (state,):
            return
        time.sleep(.08)
    raise AssertionError(f'Request {request_id} failed to reach {state}, last observed {actual}')


def exercise(directory, sock, root, env):
    base = datetime(datetime.now(timezone.utc).year + 1, 1, 25, 15, tzinfo=timezone.utc)
    due = base + timedelta(days=14)
    set_clock(root, base.isoformat())
    port, *_ = service_ports()
    server_args = (directory, 'lending', port, 'app/lending_service.py', env,
                   '--funding-expiry-poll-seconds', '1')
    with process(*server_args):
        admin = login(port, 'credit-admin')
        auditor = login(port, 'auditor')
        borrower = login(port, 'active-pair')
        lender = login(port, 'lender1')
        lender2 = login(port, 'lender2')
        profile(port, borrower, '6000.00')

        def partially_fund(reference, amount='110'):
            submitted = assess_draft(port, borrower, '600')
            assert submitted['Result'] == 'Pass'
            request_id = submitted['RequestID']
            review(port, admin, submitted)
            fund(port, lender, request_id, amount, reference)
            return request_id

        cancel_id = partially_fund('cancel-first')
        fund(port, lender2, cancel_id, '125', 'cancel-second')
        detail = read(port, admin, cancel_id)
        assert detail['CanCancel'] and detail['PendingCount'] == 2 and detail['RequestState'] == 'OpenFunding'
        assert 'SubmittedIncomeCipher' not in detail
        assert api(port, LOOKUP, headers=admin) == {'canLookup': True}
        assert api(port, LOOKUP, headers=auditor) == {'canLookup': False}
        api(port, f'{LOOKUP}?requestID={cancel_id}', headers=auditor, status=403)
        api(port, f'{LOOKUP}?requestID={cancel_id}&actorId=74', headers=admin, status=400)
        api(port, f'{LOOKUP}?requestID=99999999', headers=admin, status=404)
        queue = api(port, '/admin/review/queue', headers=admin)
        assert all(item['RequestID'] != cancel_id for item in queue['items'])
        url = f'/requests/{cancel_id}/cancel'
        cancellation = {'expectedVersion':detail['RowVersion'], 'reason':'Fictional administrator cancellation.'}
        api(port, url, 'POST', cancellation, auditor, status=403)
        api(port, url, 'POST', cancellation, {'Cookie':admin['Cookie']}, status=403)
        api(port, url, 'POST', cancellation, {**admin, 'Origin':'http://other.invalid'}, status=403)
        stale = api(port, url, 'POST',
                    {**cancellation, 'expectedVersion':int(detail['RowVersion']) - 1}, admin, status=409)
        assert stale['error']['code'] == 'STALE_VERSION'
        toggle_cancel = {'action':'CancelRequest', 'state':'OpenFunding'}
        api(port, '/workflow', 'POST', {**toggle_cancel, 'enabled':False, 'version':0}, admin)
        assert read(port, admin, cancel_id)['CanCancel'] is False
        disabled = api(port, url, 'POST', cancellation, admin, status=409)
        assert disabled['error']['code'] == 'INVALID_STATE'
        api(port, '/workflow', 'POST', {**toggle_cancel, 'enabled':True, 'version':1}, admin)
        assert read(port, admin, cancel_id) == detail

        first = partially_fund('expiry-first')
        set_clock(root, (base + timedelta(minutes=1)).isoformat())
        later = partially_fund('expiry-later')
        set_clock(root, (base + timedelta(minutes=2)).isoformat())
        offline = partially_fund('expiry-offline')
        api(port, '/workflow', 'POST',
            {'action':'ExpireFunding', 'state':'OpenFunding', 'enabled':False, 'version':0}, admin)

        browser_cmd = ['node', str(Path(__file__).with_suffix('.cjs')), str(port)]
        with subprocess.Popen(browser_cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as browser:
            def tell(value):
                print(json.dumps(value), file=browser.stdin, flush=True)

            def phase(expected):
                actual, _, value = browser.stdout.readline().strip().partition(' ')
                assert actual == expected, (expected, actual, value)
                return json.loads(value)

            try:
                tell({'cancel':cancel_id, 'expires':first, 'reason':cancellation['reason']})
                phase('opened')
                rows(root, """UPDATE BorrowerFormField SET MaxLength=12, Label='Short cancellation reason'
                    WHERE FormCode='cancel' AND FieldCode='reason'""")
                tell('metadata-changed')
                browser_denial = phase('stale')
                assert rows(root, 'SELECT Outcome,ReasonCode FROM AuditEvent WHERE ContextID=UNHEX(%s)',
                            (browser_denial['context'],)) == (('Denied', 'INVALID_INPUT'),)
                assert read(port, admin, cancel_id)['PendingCount'] == 2
                rows(root, """UPDATE BorrowerFormField SET MaxLength=1000, Label='Cancellation reason'
                    WHERE FormCode='cancel' AND FieldCode='reason'""")
                tell('metadata-restored')
                browser_cancel = phase('cancelled')
                result = {'administratorCancellation': terminal(root, cancel_id, 'Cancelled', 74,
                          cancellation['reason'], 2), 'staleCancellationStatus':409,
                          'disabledCancellationStatus':409,
                          'deniedBrowserMetadataChange':browser_denial}
                assert browser_cancel['releasedCount'] == 2 and browser_cancel['state'] == 'Cancelled'
                api(port, url, 'POST', cancellation, admin, status=409)

                set_clock(root, due.isoformat())
                assert read(port, admin, first)['CanCancel'] is False
                deadline = fund(port, lender, first, '490', 'at-deadline', status=409)
                assert deadline['error']['code'] == 'DEADLINE_REACHED'
                time.sleep(1.3)
                assert read(port, admin, first)['RequestState'] == 'OpenFunding'
                assert read(port, admin, first)['PendingCount'] == 1
                api(port, '/workflow', 'POST',
                    {'action':'ExpireFunding', 'state':'OpenFunding', 'enabled':True, 'version':1}, admin)
                await_state(root, first, 'Expired')
                assert read(port, admin, first)['PendingCount'] == 0
                assert read(port, admin, later)['RequestState'] == 'OpenFunding'
                result.update(deadlineRejection={'status':409, 'code':deadline['error']['code']},
                              disabledPolicyPreservedPending=True,
                              exactDeadlineExpiry=terminal(root, first, 'Expired', None,
                                                           'Funding deadline elapsed', 1, due))
                tell('expired')
                result['browser'] = phase('verified')
                assert browser.wait(timeout=20) == 0
            finally:
                if browser.poll() is None:
                    browser.terminate()

        # A second due date is picked up by a later poll without restarting Lending.
        second_deadline = due + timedelta(minutes=1)
        set_clock(root, second_deadline.isoformat())
        await_state(root, later, 'Expired')
        result['laterPoll'] = terminal(root, later, 'Expired', None, 'Funding deadline elapsed', 1, second_deadline)
        assert read(port, admin, offline)['RequestState'] == 'OpenFunding'

    restart_at = due + timedelta(minutes=3)
    set_clock(root, restart_at.isoformat())
    assert rows(root, 'SELECT RequestState FROM LoanRequest WHERE RequestID=%s', (offline,)) == (('OpenFunding',),)
    with process(*server_args):
        await_state(root, offline, 'Expired')
        result['restartCatchUp'] = terminal(root, offline, 'Expired', None, 'Funding deadline elapsed', 1, restart_at)
        with closing(connect(sock, 'funding_expiry_worker', ODS)) as worker:
            denied(worker, 'SELECT * FROM LoanRequest')
            denied(worker, 'UPDATE FundingCommitment SET Amount=Amount')
            try:
                rows(worker, 'CALL sp_delegation_begin()')
            except pymysql.OperationalError as error:
                assert error.args[0] == 1370, error
            else:
                raise AssertionError('Expiry account could start a human delegation')
            missed = rows(worker, 'CALL sp_run_due_funding_request(%s)', (first,))
            assert missed == ((0, 0),)
        assert terminal(root, first, 'Expired', None, 'Funding deadline elapsed', 1, due) == result['exactDeadlineExpiry']
    result['repeatExpiredRequest'] = {'expired':False, 'released':0}
    return result


def main():
    with tempfile.TemporaryDirectory(prefix='workflow-actions-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory, fixed_clock=True) as (sock, mysql), closing(connect(sock)) as root:
            _, env = setup(directory, sock, mysql, root)
            rows(root, "CREATE USER 'funding_expiry_worker'@'localhost'")
            grants = directory / 'expiry-grants.sql'
            grants.write_text((ROOT / 'database/funding_expiry_grants.sql').read_text()
                              .replace('micro_lending_midterm_demo', ODS))
            mysql(grants, ODS)
            output = exercise(directory, sock, root, {**env, 'LENDING_EXPIRY_MYSQL_USER':'funding_expiry_worker',
                                                     'LENDING_EXPIRY_MYSQL_PASSWORD':''})
            output['executedAtUtc'] = datetime.now(timezone.utc).isoformat()
            output['mysqlVersion'] = rows(root, 'SELECT VERSION()')[0][0]
    if path := os.environ.get('WORKFLOW_EVIDENCE'):
        Path(path).write_text(json.dumps(output, indent=2) + '\n')
    print('PASS signed Administrator cancellation in browser and API, with metadata and stale-version denials')
    print('PASS exact-deadline cutoff, recurring expiry, disabled transition, restart catch-up and safe replay')


if __name__ == '__main__':
    main()
