"""Exercise RQ-08 through signed HTTP and check the persisted AC-20 evidence."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from urllib.parse import urlencode

import pymysql

from live import ODS, api, connect, login, request, rows

HISTORY = '/reports/financing-history'


def exercise_history(port, sock, root, sample):
    request_id, loan_id = sample['requestId'], sample['loanId']
    target = {'requestID': request_id}
    loan = {'loanID': loan_id}
    sessions = {role: {**login(port, name), 'X-Acting-Role': role}
                for role, name in (('Administrator', 'audit-admin'), ('Auditor', 'auditor'),
                                   ('Borrower', 'audit-owner'), ('Lender', 'lender1'))}

    # Cross the 20-event boundary with actual committed payments.
    for i in range(14):
        api(port, '/repayments', 'POST', {'loan_id': loan_id, 'amount': '1.00',
                                        'reference': f'audit-page-{i}'}, sessions['Borrower'], status=201)

    def search(filters, role='Administrator', status=200):
        return api(port, HISTORY + '?' + urlencode(filters), headers=sessions[role], status=status)

    def enumerate_events(filters, role):
        page = search(filters, role)
        assert (page['RequestID'], page['LoanID'], page['RoleClass']) == (request_id, loan_id, role)
        events = page['items'].copy()
        while page['nextCursor']:
            page = search({**filters, 'cursor': page['nextCursor']}, role)
            assert page['items']
            events.extend(page['items'])
        return events

    api(port, HISTORY + '?' + urlencode(target), status=401)
    for role in ('Borrower', 'Lender'):
        search(target, role, 403)
        api(port, HISTORY + '?' + urlencode(target),
            headers={**sessions[role], 'X-Acting-Role': 'Administrator'}, status=403)
    api(port, HISTORY + '?' + urlencode(target),
        headers={**sessions['Auditor'], 'X-Acting-Role': 'Administrator'}, status=403)
    for bad in ({}, {**target, **loan}, {**target, 'actorId': '74'}, {**target, 'outcome': 'success'}):
        search(bad, status=400)
    search({'requestID': '9999999'}, status=404)
    first = search(target)
    assert len(first['items']) == 20 and first['nextCursor']
    search({**target, 'outcome': 'Success', 'cursor': first['nextCursor']}, status=400)
    search({**loan, 'cursor': first['nextCursor']}, status=400)
    search({**target, 'cursor': first['nextCursor']}, 'Auditor', 400)
    events = enumerate_events(target, 'Administrator')
    assert events == enumerate_events(loan, 'Administrator')
    auditor = enumerate_events(loan, 'Auditor')
    assert auditor == [{**event, 'OperationReference': None,
                        'ReferenceRedacted': event['OperationReference'] is not None} for event in events]
    ordered = [(datetime.fromisoformat(event['OccurredAt']), int(event['AuditEventID'])) for event in events]
    assert ordered == sorted(set(ordered))
    assert any(a[0] == b[0] for a, b in zip(ordered, ordered[1:]))  # Activation shares a timestamp.
    assert [(item['EventType'], item['Outcome']) for item in events[:3]] == [
        ('RequestSaved', 'Success'), ('RequestSaved', 'Success'), ('RequestSubmitted', 'Success')]
    by_type = {item['EventType']: item for item in reversed(events)}
    for event_type, actor, role, account in (
        ('RequestSubmitted', '70', 'Borrower', 'borrower_gateway'),
        ('ReviewApproved', '74', 'Administrator', 'credit_gateway'),
        ('CommitmentAccepted', '301', 'Lender', 'credit_gateway'),
        ('RepaymentPosted', '70', 'Borrower', 'repay_gateway'),
    ):
        event = by_type[event_type]
        assert (event['ActorUserID'], event['ActingRoleCode'], event['TechnicalAccount']) == (
            actor, role, account + '@localhost'), event
    assert by_type['AssessmentCompleted']['ServiceActor'] == 'Assessment'
    assert by_type['AssessmentCompleted']['Changes']['RequestState'] == {'old': 'Submitted', 'new': 'PendingReview'}
    activation = by_type['LoanActivated']
    assert activation['InitiatingUserID'] == '301' and activation['SubjectKey'] == loan_id
    assert activation['Changes']['RequestState'] == {'old': 'OpenFunding', 'new': 'Funded'}
    paid = by_type['RepaymentPosted']
    assert paid['SubjectKey'] == loan_id + '/1' and paid['OperationReference'] == 'audit-repayment'
    assert paid['Changes']['OutstandingBefore']['new'] == '600.00'
    assert paid['Changes']['OutstandingAfter']['new'] == '350.00'
    assert paid['Allocations'] == {'1': '200.00', '2': '50.00'}
    rejected = search({**loan, 'outcome': 'Denied', 'eventType': 'AttemptRejected'})['items']
    denied_event, = rejected
    assert denied_event['ContextID'] == sample['attemptId'] and denied_event['ReasonCode'] == 'OVERPAYMENT'
    assert denied_event['ActorUserID'] == '70' and denied_event['SubjectKey'] == 'PostRepayment/' + loan_id
    assert denied_event['OperationID'] is None and not denied_event['Allocations']
    assert not any(event['Outcome'] == 'Success' and event['ContextID'] == sample['attemptId'] for event in events)
    assert search({**target, 'eventType': 'LoanActivated', 'from': activation['OccurredAt'],
                   'to': activation['OccurredAt']})['items'] == [activation]

    # The data is really present in the source, with presence markers in audit
    # storage. Neither role receives the private field names/values in RQ-08.
    assert rows(root, 'SELECT SubmittedIncomeCipher IS NOT NULL, SubmittedObligationsCipher IS NOT NULL '
                      'FROM LoanRequest WHERE RequestID=%s', (request_id,)) == ((1, 1),)
    auditor_json = json.dumps(auditor)
    for private in ('1500.00', '19.37', 'SubmittedIncomeCipher', 'SubmittedObligationsCipher',
                    'PlatformBurdenCipher', 'private-rejected-reference'):
        assert private not in auditor_json
    for event in events:
        stored = rows(root, 'SELECT LOWER(HEX(ContextID)),OccurredAt,Outcome,ActorUserID FROM AuditEvent '
                            'WHERE AuditEventID=%s', (event['AuditEventID'],))
        assert stored == ((event['ContextID'], datetime.fromisoformat(event['OccurredAt']).replace(tzinfo=None),
                           event['Outcome'], int(event['ActorUserID']) if event['ActorUserID'] else None),)

    # Verify same contents before and after attempted modifications by both
    # signed-in web roles and their corresponding execute-only named SQL readers.
    counter = 'SELECT * FROM AuditEvent WHERE AuditEventID=%s'
    frozen = rows(root, counter, (paid['AuditEventID'],))
    modifications = {}
    for role, account, uid in (('Administrator', 'rq08_admin', 74), ('Auditor', 'rq08_auditor', 5)):
        rows(root, f"CREATE USER '{account}'@'localhost'")
        rows(root, 'INSERT INTO TemporalReaderBinding (TechnicalAccount, UserID) VALUES (%s,%s)',
             (account + '@localhost', uid))
        rows(root, f"GRANT EXECUTE ON PROCEDURE {ODS}.sp_temporal_changes TO '{account}'@'localhost'")
        path = HISTORY + '?' + urlencode({**loan, 'eventID': paid['AuditEventID']})
        statuses = {method: request(port, path, method, {'outcome': 'Failed'}, sessions[role])[0]
                    for method in ('POST', 'PUT', 'DELETE')}
        assert statuses == {'POST': 404, 'PUT': 501, 'DELETE': 501}, statuses
        sql = {}
        with closing(connect(sock, account, ODS)) as reader:
            for method, statement in (
                ('UPDATE', 'UPDATE AuditEvent SET Outcome=Outcome WHERE AuditEventID=%s'),
                ('DELETE', 'DELETE FROM AuditEvent WHERE AuditEventID=%s'),
            ):
                try:
                    rows(reader, statement, (paid['AuditEventID'],))
                except pymysql.MySQLError as exc:
                    assert exc.args[0] == 1142, exc
                    sql[method] = exc.args[0]
                else:
                    raise AssertionError(f'{role} was allowed to {method} audit history')
        modifications[role] = {'http': statuses, 'mysql': sql}
        assert rows(root, counter, (paid['AuditEventID'],)) == frozen

    # Both GUI roles share the runtime login. That login also lacks raw privileges.
    with closing(connect(sock, 'console_operator', ODS)) as gateway:
        for statement in ('SELECT * FROM AuditEvent LIMIT 1',
                          'UPDATE AuditEvent SET Outcome=Outcome WHERE AuditEventID=0',
                          'DELETE FROM AuditEvent WHERE AuditEventID=0'):
            try:
                rows(gateway, statement)
            except pymysql.MySQLError as exc:
                assert exc.args[0] == 1142, exc
            else:
                raise AssertionError(f'Unexpected direct runtime access: {statement}')

    print('PASS AC-20 signed API chronology, actors and stored correlations, filters, cursor scope, redaction, '
          'distinct denial, and HTTP/MySQL audit immutability', flush=True)
    evidence = {'executedAtUtc': datetime.now(timezone.utc).isoformat(),
                'mysqlVersion': rows(root, 'SELECT VERSION()')[0][0],
                'requestID': request_id, 'loanID': loan_id, 'administrator': events, 'auditor': auditor,
                'blockedModifications': modifications}
    browser = subprocess.run(['node', str(Path(__file__).with_suffix('.cjs')), str(port)],
                             input=json.dumps({**sample, 'activationAt': activation['OccurredAt']}) + '\n',
                             text=True, check=True, timeout=140, stdout=subprocess.PIPE)
    evidence['browser'] = json.loads(browser.stdout)
    print('PASS AC-20 browser financing history and lender reports with live API responses', flush=True)
    return evidence


def save_evidence(evidence):
    if output := os.environ.get('RQ08_EVIDENCE'):
        Path(output).write_text(json.dumps(evidence, indent=2) + '\n')
