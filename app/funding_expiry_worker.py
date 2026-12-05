"""Poll for due funding requests from the Lending process."""
from contextlib import closing
import logging
import os

import pymysql
from pymysql.cursors import DictCursor

from delinquency_worker import call


def sweep(stop):
    after = expired = released = failed = 0
    with closing(pymysql.connect(
        user=os.environ['LENDING_EXPIRY_MYSQL_USER'],
        password=os.environ.get('LENDING_EXPIRY_MYSQL_PASSWORD', ''),
        database=os.environ.get('ENTITLEMENTS_DATABASE', 'micro_lending_midterm_demo'),
        unix_socket=os.environ.get('MYSQL_UNIX_SOCKET') or '/tmp/mysql.sock',
        charset='utf8mb4', autocommit=True, connect_timeout=5, read_timeout=15, write_timeout=5,
    )) as connection, connection.cursor(DictCursor) as cursor:
        cursor.execute('SET SESSION innodb_lock_wait_timeout=3')
        while not stop.is_set():
            candidates = call(cursor, 'CALL sp_due_funding_requests(%s)', after)
            if not candidates:
                break
            for candidate in candidates:
                if stop.is_set():
                    return expired, released, failed
                after = candidate['RequestID']
                try:
                    result, = call(cursor, 'CALL sp_run_due_funding_request(%s)', after)
                except pymysql.MySQLError as error:
                    logging.error('Funding expiry failed for request %d (MySQL %s)', after, error.args[0])
                    if not connection.open:
                        raise
                    failed += 1
                    continue
                expired += result['Expired']
                released += result['ReleasedCount']
    return expired, released, failed


def run(stop, poll_seconds):
    while not stop.is_set():
        try:
            expired, released, failed = sweep(stop)
            if expired or failed:
                logging.info('Funding expiry expired %d requests, released %d commitments, failed %d',
                             expired, released, failed)
        except pymysql.MySQLError as error:
            logging.error('Funding expiry sweep could not finish (MySQL %s)', error.args[0])
        stop.wait(poll_seconds)
