"""Execute the manual loader against a private MySQL instance and persistent DuckDB file."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import getpass
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import duckdb
import pymysql

from check_quarterly import HERE, MEASURES, ROW_FIELDS, aggregate, read_json, verify_snapshots


ROOT = HERE.parents[1]
ODS = 'micro_lending_dev'
REPORT = 'micro_lending_reporting'
ROLES = ('quarterly_admin', 'quarterly_auditor', 'quarterly_extract', 'quarterly_publish', 'quarterly_denied')
QUARTERS = read_json(HERE / 'fixture.json')['selected_quarters']


def rows(conn, query, params=()):
    with conn.cursor() as cursor:
        cursor.execute(query, params or None)
        return cursor.fetchall()


def connect(sock, user='root', db=None):
    return pymysql.connect(unix_socket=str(sock), user=user, database=db, autocommit=True,
                           read_timeout=20, write_timeout=20)


@contextmanager
def server(directory, *, fixed_clock=False):
    binary = os.environ.get('MYSQLD_BIN') or shutil.which('mysqld')
    client = os.environ.get('MYSQL_CLIENT_BIN') or shutil.which('mysql')
    if not binary or not client:
        raise SystemExit('Set MYSQLD_BIN and MYSQL_CLIENT_BIN to MySQL 8 binaries.')
    data = directory / 'data'
    sock = directory / 'mysql.sock'
    log = directory / 'server.log'
    options = [binary, '--no-defaults', f'--user={getpass.getuser()}', f'--basedir={Path(binary).resolve().parents[1]}',
               f'--datadir={data}', f'--log-error={log}']
    initialized = subprocess.run([*options, '--initialize-insecure'])
    if initialized.returncode:
        raise RuntimeError(log.read_text() if log.exists() else 'MySQL initialization failed')
    if fixed_clock:
        options.append('--sysdate-is-now')
    proc = subprocess.Popen([*options, '--skip-networking', '--mysqlx=0', f'--socket={sock}'])
    try:
        for _ in range(200):
            try:
                with connect(sock):
                    break
            except pymysql.OperationalError:
                if proc.poll() is not None:
                    raise RuntimeError(log.read_text())
                time.sleep(0.1)
        else:
            raise RuntimeError(log.read_text())

        def script(path, db=None):
            args = [client, '--no-defaults', '--protocol=SOCKET', f'--socket={sock}', '--user=root']
            with path.open('rb') as source:
                subprocess.run(args + ([db] if db else []), stdin=source, stdout=subprocess.DEVNULL, check=True)

        yield sock, script
    finally:
        proc.terminate()
        proc.wait(timeout=30)


def clock(conn, timestamp):
    # Only non-superuser connections inherit this test clock. Each load opens new sessions.
    epoch = int(datetime.fromisoformat(timestamp.replace('Z', '+00:00')).timestamp())
    rows(conn, 'SET GLOBAL init_connect=%s', (f'SET SESSION timestamp={epoch}',))


def utc(value):
    return value.isoformat() + 'Z'


def fact_rows(names, data):
    return [dict(zip(names, [utc(v) if isinstance(v, datetime) else int(v) for v in row])) for row in data]


def source_state(conn):
    # Independent queries use operational tables, never the extractor views or warehouse SQL.
    rows(conn, 'START TRANSACTION WITH CONSISTENT SNAPSHOT')
    try:
        activations = rows(conn, 'SELECT l.LoanID,l.ActivatedAt,q.Principal*100 FROM Loan l '
                                'JOIN LoanRequest q USING (RequestID) ORDER BY l.LoanID')
        repayments = rows(conn, 'SELECT LoanID,RepaymentNumber,PostedAt,Amount*100 FROM Repayment '
                                'ORDER BY LoanID, RepaymentNumber')
        ids = [r[0] for r in rows(conn, 'SELECT change_id FROM QuarterlyChange ORDER BY change_id')]
    finally:
        conn.rollback()
    return {'activations': fact_rows(ROW_FIELDS['activations'], activations),
            'repayments': fact_rows(ROW_FIELDS['repayments'], repayments)}, ids


def warehouse_state(path):
    with duckdb.connect(str(path), read_only=True) as db:
        facts = {}
        for name in ('activations', 'repayments'):
            fields = ROW_FIELDS[name]
            columns = {r[0] for r in db.execute(f'DESCRIBE {name}').fetchall()}
            assert columns == set(fields), (name, columns)
            query = f"SELECT {', '.join(fields)} FROM {name} ORDER BY 1" + (',2' if name == 'repayments' else '')
            facts[name] = fact_rows(fields, db.execute(query).fetchall())
        ids = [r[0] for r in db.execute('SELECT change_id FROM seen_changes ORDER BY change_id').fetchall()]
        batch = db.execute('SELECT batch_id,source_cutoff,published FROM batches ORDER BY batch_seq DESC LIMIT 1').fetchone()
    return facts, ids, batch


REPORT_QUERY = (f"SELECT quarter,activated_count,funded_principal_cents,repaid_principal_cents,batch_id,source_cutoff "
                f"FROM {REPORT}.PublishedQuarterly ORDER BY quarter")


def report_state(sock):
    with connect(sock, 'quarterly_auditor') as auditor, connect(sock, 'quarterly_admin') as admin:
        result = rows(auditor, REPORT_QUERY)
        assert result == rows(admin, REPORT_QUERY)
    assert len(result) == len(QUARTERS) and len({row[4:] for row in result}) == 1, result
    totals = [{'quarter': r[0], **dict(zip(MEASURES, map(int, r[1:4])))} for r in result]
    return totals, result[0][4:]


def denied(conn, sql):
    try:
        rows(conn, sql)
    except pymysql.MySQLError as exc:
        assert exc.args[0] in (1044, 1142, 1143), exc
        print(f'  {sql} -> denied ({exc.args[0]})')
        return
    raise AssertionError(f'Unexpected privilege: {sql}')


def permissions(sock):
    def check_columns(conn, table, expected):
        actual = {column[0] for column in rows(conn, f'SHOW COLUMNS FROM {table}')}
        assert actual == set(expected), (table, actual, expected)

    for role in ROLES:
        with connect(sock, role) as conn:
            denied(conn, f'SELECT * FROM {REPORT}.PublicationChange')
            grants = [r[0] for r in rows(conn, 'SHOW GRANTS')]
            print(role, '|', ' | '.join(grants))
            if role in ('quarterly_admin', 'quarterly_auditor'):
                check_columns(conn, f'{REPORT}.PublishedQuarterly', ('quarter', *MEASURES, 'batch_id', 'source_cutoff'))
                denied(conn, f'SELECT * FROM {ODS}.Repayment')
                denied(conn, f'SELECT * FROM {REPORT}.QuarterlyTotals')
                denied(conn, f'DELETE FROM {REPORT}.QuarterlyTotals WHERE 1=0')
            elif role == 'quarterly_extract':
                check_columns(conn, f'{ODS}.QuarterlyActivation', ROW_FIELDS['activations'])
                check_columns(conn, f'{ODS}.QuarterlyRepayment', ROW_FIELDS['repayments'])
                check_columns(conn, f'{ODS}.QuarterlyChange', ('change_id', 'loan_id', 'repayment_number'))
                denied(conn, f'SELECT * FROM {ODS}.`User`')
                denied(conn, f'DELETE FROM {ODS}.QuarterlyChange WHERE 1=0')
            elif role == 'quarterly_publish':
                denied(conn, f'SELECT * FROM {ODS}.Repayment')
                denied(conn, f'DROP TABLE {REPORT}.QuarterlyTotals')
            else:
                denied(conn, REPORT_QUERY)


def exercise(sock, path, root):
    env = {**os.environ, 'ENTITLEMENTS_DATABASE': ODS, 'MYSQL_UNIX_SOCKET': str(sock), 'ODS_USER': 'quarterly_extract', 'ODS_PASSWORD': '',
           'REPORT_USER': 'quarterly_publish', 'REPORT_PASSWORD': ''}
    command = [sys.executable, 'reporting/load_quarterly.py', '--warehouse', str(path), '--quarters', *QUARTERS]
    print('Manual load:', ' '.join(command))
    def load(expect_error=None):
        print('Load started at', datetime.now(timezone.utc).isoformat())
        result = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, timeout=60)
        if expect_error is None:
            assert result.returncode == 0, result.stdout + result.stderr
            print(result.stdout.strip())
        else:
            message = result.stdout + result.stderr
            assert result.returncode != 0 and expect_error.lower() in message.lower(), message
            print('EXPECTED loader failure:', next(line for line in reversed(message.splitlines()) if expect_error.lower() in line.lower()))

    def fail_publication():
        rows(root, f"CREATE TRIGGER {REPORT}.test_fail_publish BEFORE INSERT ON {REPORT}.QuarterlyTotals FOR EACH ROW "
                   "BEGIN IF NEW.quarter='2026-Q2' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='induced publication failure'; END IF; END")

    def dashboard(cutoff, repaid_cents):
        # Same stored query used by the existing daily dashboard, scoped to seeded Auditor 5.
        result = rows(root, "CALL sp_daily_ods_metrics(5,'2026-04-01',%s)", (cutoff.replace('T',' ').rstrip('Z'),))
        assert len(result) == 1 and int(result[0][-1] * 100) == repaid_cents, result
        print('Same ODS | Auditor | April 1 dashboard SQL:', result[0])

    def capture(label, before=None, historical=False):
        # No independent writer commits between the two source snapshots bracketing the CLI.
        if historical:
            # Retained independent base-table snapshot taken at this pending batch's read boundary.
            src, ids = before
        else:
            src, ids = source_state(root)
            if before is not None:
                assert before == (src, ids), (before, src, ids)
        facts, seen, batch = warehouse_state(path)
        assert (facts, seen) == (src, ids), (src, facts, ids, seen)
        totals, version = report_state(sock)
        assert totals == aggregate(QUARTERS, src['activations'], src['repayments']), totals
        assert batch == (*version, True), (batch, version)
        print(label, '| batch', version[0], '| cutoff', utc(version[1]), '| visible IDs', ids)
        print('  reader (quarter, activated count, funded cents, repaid cents):',
              [tuple(r.values()) for r in totals])
        print('  reconciled ODS/DuckDB keys, UTC events, cents:', json.dumps(facts))
        shared = {'quarters': totals, 'source_cutoff': utc(version[1])}
        return {**shared, **src}, {**shared, **facts}, version

    expected = read_json(HERE / 'expected.json')
    ods_runs, warehouse_runs = {}, {}
    clock(root, expected['initial']['source_cutoff'])
    dashboard(expected['initial']['source_cutoff'], 2345)
    initial_source = source_state(root)
    assert initial_source[1] == [] and initial_source[0]['repayments'] and initial_source[0]['activations']
    print('Bootstrap from populated ODS: activation and repayment predate journal installation')
    load()
    ods_runs['initial'], warehouse_runs['initial'], initial_version = capture('initial', initial_source)
    initial_wh = warehouse_state(path)
    previous = report_state(sock)
    with duckdb.connect(str(path)) as db:
        print('DuckDB', db.execute('SELECT version()').fetchone()[0], 'persisted column segments:',
              db.execute("SELECT DISTINCT column_name,segment_type,persistent FROM pragma_storage_info('activations') "
                         "WHERE segment_type <> 'VALIDITY' ORDER BY column_name").fetchall())
        db.execute('CREATE UNIQUE INDEX test_fail_stage ON repayments(loan_id)')

    clock(root, expected['incremental']['source_cutoff'])
    root.begin()
    rows(root, "INSERT INTO OperationReceipt (OperationID,CallerUserID,OperationReference,ActionCode) "
               "VALUES (4,1,'p2','PostRepayment')")
    rows(root, "INSERT INTO Repayment VALUES (401,2,4,17.68,'2026-04-01 12:30:00')")
    rows(root, 'INSERT INTO RepaymentAllocation VALUES (401,2,1,17.68)')
    root.commit()
    print('COMMIT PostRepayment controlled ODS transaction:', rows(root, 'SELECT UTC_TIMESTAMP(6),Amount FROM Repayment '
                                                                      'WHERE LoanID=401 AND RepaymentNumber=2')[0])
    dashboard(expected['incremental']['source_cutoff'], 4113)
    incremental_source = source_state(root)
    load('constraint')
    assert initial_wh == warehouse_state(path) and previous == report_state(sock)
    print('PASS failed warehouse transaction preserved its prior facts, seen set, batch and reader publication')
    with duckdb.connect(str(path)) as db:
        db.execute('DROP INDEX test_fail_stage')
    rows(root, f"""CREATE TRIGGER {REPORT}.test_fail_publish BEFORE INSERT ON {REPORT}.PublicationChange
        FOR EACH ROW BEGIN IF NEW.source_table='QuarterlyPublication' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='induced checkpoint audit failure'; END IF; END""")
    load('induced checkpoint audit failure')
    facts, seen, pending = warehouse_state(path)
    assert (facts, seen) == incremental_source and pending[2] is False and pending[0] != initial_version[0]
    assert previous == report_state(sock)
    def publication_changes(batch):
        return rows(root, f"""SELECT source_table,operation,record_key,technical_account,prior_batch_id
            FROM {REPORT}.PublicationChange WHERE batch_id=%s ORDER BY change_id""", (batch,))

    assert publication_changes(pending[0]) == ()
    print('PASS failed publication | durable pending', pending, '| reader still sees', previous)
    rows(root, f'DROP TRIGGER {REPORT}.test_fail_publish')
    load()
    ods_runs['incremental'], warehouse_runs['incremental'], inc_version = capture('incremental', incremental_source)
    assert pending[:2] == inc_version
    writes = publication_changes(inc_version[0])
    assert len(writes) == 2 * len(QUARTERS) + 1
    for action in ('INSERT','DELETE'):
        assert {key for table,op,key,_,_ in writes if table=='QuarterlyTotals' and op==action} == set(QUARTERS)
    assert writes[-1] == ('QuarterlyPublication','UPDATE','1','quarterly_publish@localhost',initial_version[0])
    assert {row[3] for row in writes} == {'quarterly_publish@localhost'}
    load()
    ods_runs['replay'], warehouse_runs['replay'], replay_version = capture('replay', incremental_source)
    assert inc_version == replay_version and publication_changes(inc_version[0]) == writes
    print('PASS publication captured 6 quarter keys and one checkpoint; failed batch and exact replay added zero rows')
    verify_snapshots(ods_runs, expected)
    verify_snapshots(warehouse_runs, expected)
    with duckdb.connect(str(path), read_only=True) as db:
        print('Stored Q2 load deltas:', db.execute("SELECT batch_seq, activated_delta, CAST(funded_delta AS BIGINT), "
                                                  "CAST(repaid_delta AS BIGINT) FROM batch_quarters WHERE quarter='2026-Q2' "
                                                  "ORDER BY batch_seq").fetchall())
        failure_details = db.execute("SELECT detail FROM attempts WHERE outcome='failed'").fetchall()
        assert len(failure_details) >= 2
        assert all(detail.startswith(f'uid={os.geteuid()} ') and detail.split()[-1].isidentifier()
                   for detail, in failure_details)
        print('Durable attempt outcomes:', db.execute("SELECT stage,outcome,COUNT(*) FROM attempts "
                                                      "GROUP BY stage,outcome ORDER BY 1,2").fetchall())
    print('PASS independent expected.json vs both actual ODS/reader and DuckDB/reader exports, including exact fixture UTC cutoffs')

    # The dashboard now serializes writes to the same UTC day's revision row.
    # Keep the two writers on different days while preserving their quarter totals.
    clock(root, '2026-04-03T12:00:00Z')
    rows(root, "UPDATE Repayment SET PostedAt='2026-04-02' WHERE LoanID=401 AND RepaymentNumber=1")
    # Hold the earlier allocated change open while the other writer commits two keys.
    with connect(sock, db=ODS) as lower, connect(sock, db=ODS) as higher:
        lower.begin()
        rows(lower, "UPDATE Repayment SET PostedAt='2026-03-31 23:59:59.999999', Amount=19.01 "
                    "WHERE LoanID=401 AND RepaymentNumber=1")
        low = rows(lower, 'SELECT MAX(change_id) FROM QuarterlyChange WHERE loan_id=401 AND repayment_number=1')[0][0]
        higher.begin()
        rows(higher, 'UPDATE Repayment SET Amount=20.00 WHERE LoanID=401 AND RepaymentNumber=2')
        rows(higher, "INSERT INTO OperationReceipt (OperationID,CallerUserID,OperationReference,ActionCode) "
                     "VALUES (5,1,'p3','PostRepayment')")
        rows(higher, "INSERT INTO Repayment VALUES (401,3,5,3.11,'2026-04-01 12:31:00')")
        higher_ids = [r[0] for r in rows(higher, 'SELECT change_id FROM QuarterlyChange WHERE change_id>%s ORDER BY 1', (low,))]
        assert len(higher_ids) == 2, higher_ids
        higher.commit()
        between = source_state(root)
        assert low not in between[1] and set(higher_ids) <= set(between[1])
        print('overlap | open writer', rows(lower,'SELECT CONNECTION_ID()')[0][0], 'allocated', low,
              '| writer', rows(higher,'SELECT CONNECTION_ID()')[0][0], 'committed higher IDs', higher_ids)
        load()
        observed, _, _ = capture('higher IDs committed first', between)
        assert observed['quarters'][1]['repaid_principal_cents'] == 4656
        lower.commit()

    after = source_state(root)
    assert low in after[1]
    load()
    observed, _, _ = capture('lower ID committed late', after)
    assert [r['repaid_principal_cents'] for r in observed['quarters']] == [1901,2311,0]
    with connect(sock, db=ODS) as writer:
        writer.begin()
        rows(writer, 'DELETE FROM Repayment WHERE LoanID=401 AND RepaymentNumber=3')
        rolled = rows(writer, 'SELECT MAX(change_id) FROM QuarterlyChange WHERE loan_id=401 AND repayment_number=3')[0][0]
        assert rolled not in after[1] and source_state(root) == after
        writer.rollback()
    before = report_state(sock)
    load()
    capture('after rollback', after)
    assert report_state(sock) == before
    print(f'PASS rollback discarded journal ID {rolled} and left all published rows and batch unchanged')
    root.begin()
    rows(root, 'UPDATE Repayment SET RepaymentNumber=4 WHERE LoanID=401 AND RepaymentNumber=3')
    root.commit()
    moved = source_state(root)
    load()
    facts, _, _ = capture('corrected repayment key', moved)
    assert [r['repayment_number'] for r in facts['repayments']] == [1,2,4]
    rows(root, 'DELETE FROM Repayment WHERE LoanID=401 AND RepaymentNumber=4')
    removed = source_state(root)
    fail_publication()
    load('induced publication failure')
    # Change the source after warehouse success, before the pending publication can be repaired.
    rows(root, "UPDATE Loan SET ActivatedAt='2026-04-01' WHERE LoanID=401")
    newer = source_state(root)
    assert removed != newer
    rows(root, f'DROP TRIGGER {REPORT}.test_fail_publish')
    load()
    facts, _, _ = capture('removed repayment, restored from pending batch', removed, historical=True)
    assert [r['repayment_number'] for r in facts['repayments']] == [1, 2]
    load()
    facts, _, _ = capture('next batch includes later activation correction', newer)
    assert [r['funded_principal_cents'] for r in facts['quarters']] == [0, 12549, 0]

    # Recreate the durable state after report COMMIT but before local acknowledgement.
    final_report = report_state(sock)
    with duckdb.connect(str(path)) as db:
        db.execute('UPDATE batches SET published=false WHERE batch_id=?', [final_report[1][0]])
    load()
    assert report_state(sock) == final_report
    assert warehouse_state(path)[2] == (*final_report[1], True)
    print('PASS recovered missing local acknowledgement of committed report, same batch and rows')


def main():
    with tempfile.TemporaryDirectory(prefix='quarterly-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock, script), connect(sock) as root:
            # This upgrade fixture models the pre-posting ODS. Its owner deliberately
            # corrects/deletes old source facts to test the journal and recovery.
            # The current immutable ODS and real posting path run in repayment_flow.py.
            manifest = (ROOT / 'database/manifest.txt').read_text().splitlines()
            manifest = manifest[:manifest.index('# database/04_seed/020_midterm_sample_data.sql')]
            capture_sql, = [line for line in manifest if line.endswith('013_quarterly_source.sql')]
            for line in manifest:
                if line.startswith('database/') and line != capture_sql:
                    script(ROOT / line, None if '00_create_database' in line else ODS)
            script(HERE / 'quarterly_seed.sql', ODS)
            script(ROOT / capture_sql, ODS)
            script(ROOT / 'database/quarterly_reporting.sql')
            for role in ROLES:
                rows(root, f"CREATE USER '{role}'@'localhost'")
            script(ROOT / 'database/quarterly_grants.sql')
            root.select_db(ODS)
            print('MySQL version, server UUID:', rows(root,'SELECT VERSION(),@@server_uuid')[0])
            print('Actual stores:', ODS, REPORT, directory / 'warehouse.duckdb')
            permissions(sock)
            exercise(sock, directory / 'warehouse.duckdb', root)
    print('PASS disposable three-store quarterly pipeline')


if __name__ == '__main__':
    main()
