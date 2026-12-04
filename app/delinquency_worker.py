"""Poll MySQL for outstanding loans that need their UTC-day evaluation."""
import argparse
from contextlib import closing
import logging
import os
import time

import pymysql
from pymysql.cursors import DictCursor


def call(cursor, sql, *args):
    cursor.execute(sql, args)
    result = cursor.fetchall()
    while cursor.nextset():
        pass
    return result


def sweep():
    after = scanned = evaluated = changed = failed = 0
    with closing(pymysql.connect(
        user=os.environ['LENDING_DELINQUENCY_MYSQL_USER'],
        password=os.environ.get('LENDING_DELINQUENCY_MYSQL_PASSWORD', ''),
        database=os.environ.get('ENTITLEMENTS_DATABASE', 'micro_lending_midterm_demo'),
        unix_socket=os.environ.get('MYSQL_UNIX_SOCKET') or '/tmp/mysql.sock',
        charset='utf8mb4', autocommit=True, connect_timeout=5, read_timeout=15, write_timeout=5,
    )) as connection, connection.cursor(DictCursor) as cursor:
        cursor.execute('SET SESSION innodb_lock_wait_timeout=3')
        while candidates := call(cursor, 'CALL sp_due_delinquency_loans(%s)', after):
            for candidate in candidates:
                after = candidate['LoanID']
                scanned += 1
                try:
                    [result] = call(cursor, 'CALL sp_run_due_delinquency(%s)', after)
                except pymysql.MySQLError as error:
                    if not connection.open:
                        raise
                    logging.error('Loan %d evaluation failed (MySQL %s)', after, error.args[0])
                    failed += 1
                    continue
                evaluated += result['evaluated']
                changed += result['conditionChanged']
    return scanned, evaluated, changed, failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='Run one sweep and exit')
    parser.add_argument('--poll-seconds', type=int, default=60)
    args = parser.parse_args()
    if args.poll_seconds < 1:
        parser.error('--poll-seconds must be positive')
    if not os.environ.get('LENDING_DELINQUENCY_MYSQL_USER'):
        parser.error('Set LENDING_DELINQUENCY_MYSQL_USER to the private worker login')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    logging.Formatter.converter = time.gmtime

    while True:
        try:
            scanned, evaluated, changed, failed = sweep()
            if scanned or args.once:
                logging.info('Scanned %d, evaluated %d, changed %d, failed %d', scanned, evaluated, changed, failed)
        except pymysql.MySQLError as error:
            logging.error('Delinquency sweep could not finish (MySQL %s)', error.args[0])
            failed = 1
        if args.once:
            return int(failed > 0)
        time.sleep(args.poll_seconds)


if __name__ == '__main__':
    raise SystemExit(main())
