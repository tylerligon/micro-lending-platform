"""Lending HTTP process. Owns authentication, lending writes, and ODS read APIs."""
import argparse
import hmac
import logging
import os
from threading import Event, Thread

from admin_console import make_server
from audit_trail import make_audit_reader
from borrower_loans import make_borrower_loan_reader
from operational_reports import make_reader


def reporting_snapshot(authorization):
    token = os.environ.get('REPORTING_EXTRACT_TOKEN')
    if not token:
        return 503, {'error': {'code': 'EXTRACT_UNAVAILABLE'}}
    if not hmac.compare_digest(authorization.encode(), f'Bearer {token}'.encode()):
        return 401, {'error': {'code': 'NOT_AUTHENTICATED'}}

    # The credential and consistent MySQL transaction stay on the ODS side.
    from ods_snapshot import read_source_snapshot
    database = os.environ.get('ENTITLEMENTS_DATABASE', 'micro_lending_midterm_demo')
    try:
        return 200, read_source_snapshot(database)
    except Exception as error:
        logging.error('ODS extract unavailable (%s)', type(error).__name__)
        return 503, {'error': {'code': 'EXTRACT_UNAVAILABLE'}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default=8765, type=int)
    parser.add_argument('--dashboard-url', default='http://127.0.0.1:8766/dashboard')
    parser.add_argument('--funding-expiry-poll-seconds', default=60, type=int,
                        help='Polling interval when the private expiry account is configured')
    args = parser.parse_args()
    if args.funding_expiry_poll_seconds < 1:
        parser.error('--funding-expiry-poll-seconds must be positive')
    credit_handler = review_reader = marketplace_reader = None
    keyring_path = os.environ.get('LENDING_CREDIT_KEYRING')
    if keyring_path:
        from credit_workflow import make_credit_handler
        from review_queue import make_review_reader
        from lender_marketplace import make_marketplace_reader
        credit_handler = make_credit_handler(keyring_path)
        review_reader = make_review_reader(keyring_path)
        marketplace_reader = make_marketplace_reader(keyring_path)
    borrower_handler = recover_assessments = None
    intake_keyring = os.environ.get('LENDING_INTAKE_KEYRING')
    if intake_keyring:
        from borrower_intake import make_borrower_handler
        borrower_handler, recover_assessments = make_borrower_handler(intake_keyring)
    with make_server(args.port, dashboard_url=args.dashboard_url,
                     extract_snapshot=reporting_snapshot, credit_handler=credit_handler,
                     borrower_handler=borrower_handler, review_reader=review_reader,
                     marketplace_reader=marketplace_reader, loan_reader=make_borrower_loan_reader(),
                     audit_reader=make_audit_reader(), delinquency=True, oversight=True,
                     report_reader=make_reader(), lending_forms=True) as server:
        stop = Event()
        if recover_assessments:
            Thread(target=recover_assessments, args=(stop,), name='assessment-recovery', daemon=True).start()
        if os.environ.get('LENDING_EXPIRY_MYSQL_USER'):
            from funding_expiry_worker import run
            Thread(target=run, args=(stop, args.funding_expiry_poll_seconds),
                   name='funding-expiry', daemon=True).start()
        try:
            server.serve_forever()
        finally:
            stop.set()


if __name__ == '__main__':
    main()
