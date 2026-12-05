"""Reconcile one procedure-owned settlement on a disposable dashboard ODS through all three stores."""
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

from live_quarterly import (
    ODS, ROLES, ROOT, aggregate, connect, permissions, report_state, rows,
    server, source_state, warehouse_state,
)


def load_and_reconcile(sock, path, quarters, root):
    command = [sys.executable, str(ROOT / 'reporting/load_quarterly.py'),
               '--warehouse', str(path), '--quarters', *quarters]
    env = dict(os.environ, ENTITLEMENTS_DATABASE=ODS, MYSQL_UNIX_SOCKET=str(sock),
               ODS_USER='quarterly_extract', ODS_PASSWORD='',
               REPORT_USER='quarterly_publish', REPORT_PASSWORD='')
    started = datetime.now(timezone.utc)
    subprocess.run(command, env=env, check=True, timeout=60)
    source, journal = source_state(root)
    facts, seen, batch = warehouse_state(path)
    report, version = report_state(sock)
    assert (source, journal) == (facts, seen)
    assert report == aggregate(quarters, source['activations'], source['repayments'])
    assert batch == (*version, True)
    print(f'{started.isoformat()} batch={version[0]} cutoff={version[1]} journal={seen} '
          f'repaid_cents={[(r["quarter"], r["repaid_principal_cents"]) for r in report]}', flush=True)
    return source, journal, report, version


def exercise(sock, directory, root):
    day, = rows(root, 'SELECT UTC_DATE()')[0]
    quarter = f'{day.year}-Q{(day.month - 1) // 3 + 1}'
    quarters = selected_quarters(quarter)
    path = directory / 'warehouse.duckdb'
    before = load_and_reconcile(sock, path, quarters, root)
    daily_before, _ = dashboard(sock, root, day)
    assert len(before[0]['repayments']) == 1
    assert rows(root, 'SELECT LoanState,CompletedAt FROM Loan WHERE LoanID=401') == (('Active', None),)
    with connect(sock, 'repay_gateway', ODS) as gateway:
        receipt = post(gateway)
        status, payload = receipt.decode().split('\n', 1)
        result = json.loads(payload)
        assert status == '201' and int(result['loanID']) == 401 and result['repaymentNumber'] == 2
        assert result['amount'] == '102.04' and result['outstandingAfter'] == '0.00'
        assert result['loanState'] == 'Repaid'
        print('Procedure receipt', payload)
    after = load_and_reconcile(sock, path, quarters, root)
    assert len(after[0]['repayments']) == 2 and len(after[1]) == len(before[1]) + 1
    assert after[3][0] != before[3][0]
    assert after[3][1].date() == before[3][1].date() == day
    q_before = next(r for r in before[2] if r['quarter'] == quarter)
    q_after = next(r for r in after[2] if r['quarter'] == quarter)
    assert q_after['repaid_principal_cents'] - q_before['repaid_principal_cents'] == 10204
    allocations = rows(root, 'SELECT InstallmentNumber,AllocatedPrincipal FROM RepaymentAllocation '
                             'WHERE LoanID=401 AND RepaymentNumber=2 ORDER BY InstallmentNumber')
    assert allocations == tuple(enumerate(map(Decimal, ['18.38', '41.83', '41.83']), 1))
    assert tuple((a['installmentNumber'], Decimal(a['amount'])) for a in result['allocations']) == allocations
    effects = rows(root, "SELECT e.EventType FROM AuditEvent e JOIN OperationReceipt r USING(OperationID) "
                         "WHERE r.OperationReference='integration-settlement' ORDER BY e.EventType")
    assert effects == (('LoanCompleted',), ('RepaymentPosted',))
    state, completed = rows(root, 'SELECT LoanState,CompletedAt FROM Loan WHERE LoanID=401')[0]
    assert state == 'Repaid' and completed
    print(f'loan 401 Active -> {state} at {completed}; allocations={allocations}; events={effects}')
    daily_after, details = dashboard(sock, root, day)
    assert daily_after - daily_before == Decimal('102.04') and (401, 2) in [r[:2] for r in details]
    history = temporal(root)
    with connect(sock, 'repay_gateway', ODS) as gateway:
        assert post(gateway) == receipt
    replay = load_and_reconcile(sock, path, quarters, root)
    assert replay == after
    assert temporal(root) == history
    assert rows(root, 'SELECT LoanState,CompletedAt FROM Loan WHERE LoanID=401') == ((state, completed),)
    assert rows(root, "SELECT COUNT(*) FROM OperationReceipt WHERE OperationReference='integration-settlement'") == ((1,),)
    print('PASS identical receipt, unchanged completion, ODS/DuckDB keys, journal, report batch and cents')


def grants(directory, script):
    # Render the checked-in grant examples for these disposable service accounts.
    for filename, old_schema in [('entitlements_console_grants.sql', 'micro_lending_midterm_demo'),
                                 ('repayment_grants.sql', 'micro_lending_dev')]:
        grant = (ROOT / 'database' / filename).read_text().replace(old_schema + '.', ODS + '.')
        path = directory / filename
        path.write_text(grant)
        script(path, ODS)


def post(gateway):
    return rows(gateway, "CALL sp_post_repayment(1,'Borrower',401,'102.04','integration-settlement')")[0][0]


def dashboard(sock, root, day):
    with connect(sock, 'console_operator', ODS) as gateway, gateway.cursor() as cursor:
        cursor.execute('CALL sp_dashboard_summary(5,%s)', (day,))
        summary, = cursor.fetchall()
        assert cursor.nextset()
        revision, = cursor.fetchall()
        while cursor.nextset():
            pass
        details = rows(gateway, "CALL sp_dashboard_financial_page(5,%s,%s,%s,0,20,'repayments')",
                       (day, summary[1], revision[2]))
    expected = rows(root, 'SELECT LoanID,RepaymentNumber,PostedAt,Amount FROM Repayment '
                          'WHERE DATE(PostedAt)=%s ORDER BY PostedAt,LoanID,RepaymentNumber', (day,))
    assert details == expected
    assert summary[-1] == sum(row[-1] for row in expected)
    print(f'Auditor summary={summary[-1]} detail={details}')
    return summary[-1], details


def temporal(root):
    capture = rows(root, "SELECT h.LoanState,h.ValidTo,h.HistoryOp,h.TechnicalAccount FROM LoanHistory h "
                         "WHERE h.LoanID=401 ORDER BY h.HistoryID")
    assert len(capture) == 2 and capture[0][0] == 'Active' and capture[0][1]
    assert capture[1] == ('Repaid', None, 'UPDATE', 'repay_gateway@localhost')
    correlations = rows(root, "SELECT HEX(CorrelationID) FROM LoanHistory WHERE LoanID=401 AND LoanState='Repaid' "
                             "UNION ALL SELECT HEX(CorrelationID) FROM RepaymentHistory WHERE LoanID=401 AND RepaymentNumber=2 "
                             "UNION ALL SELECT HEX(CorrelationID) FROM RepaymentAllocationHistory WHERE LoanID=401 AND RepaymentNumber=2 "
                             "UNION ALL SELECT HEX(e.ContextID) FROM AuditEvent e JOIN OperationReceipt r USING(OperationID) "
                             "WHERE r.OperationReference='integration-settlement'")
    print(f'history={capture}; action correlation IDs={correlations}')
    assert len(correlations) == 7 and len(set(correlations)) == 1
    return capture, correlations


def selected_quarters(current):
    quarters = sorted({'2026-Q1', '2026-Q2', current})
    return quarters if len(quarters) == 3 else quarters + ['2026-Q3']


def reporting_services(script, root):
    script(ROOT / 'database/quarterly_reporting.sql')
    for role in ROLES:
        rows(root, f"CREATE USER '{role}'@'localhost'")
    script(ROOT / 'database/quarterly_grants.sql')


def upgraded_fixture(directory, sock, script, root, existing_journal):
    revision = '8fb8b54e7c7ae80ee922c5e77c63d0cc2a3b3f0b'
    def git_file(name):
        return subprocess.check_output(['git', 'show', f'{revision}:{name}'], cwd=ROOT)

    staged = directory / 'old.sql'
    for name in git_file('database/manifest.txt').decode().splitlines():
        if name.startswith('database/') and '/05_validation/' not in name:
            staged.write_bytes(git_file(name))
            script(staged, None if name.endswith('/00_create_database.sql') else ODS)
    root.select_db(ODS)
    if existing_journal:
        script(ROOT / 'database/02_programmability/013_quarterly_source.sql', ODS)
    script(ROOT / 'tests/reporting/quarterly_seed.sql', ODS)
    rows(root, "CALL sp_save_profile(1,NULL,'1100','100',X'01',X'02')")
    rows(root, "CALL sp_create_loan_request(1,'Upgrade audit fixture','300',3)")
    if existing_journal:
        reporting_services(script, root)
        quarter = rows(root, "SELECT CONCAT(YEAR(UTC_DATE()),'-Q',QUARTER(UTC_DATE()))")[0][0]
        quarters = selected_quarters(quarter)
        prior_publication = load_and_reconcile(sock, directory / 'warehouse.duckdb', quarters, root)
    tables = [r[0] for r in rows(root, "SHOW FULL TABLES WHERE Table_type='BASE TABLE'")]
    before = {t: set(rows(root, f'SELECT * FROM `{t}`')) for t in tables}
    client = Path(os.environ.get('MYSQL_CLIENT_BIN') or shutil.which('mysql')).resolve()
    env = {**os.environ, 'MYSQL_BIN': str(client), 'MYSQL_DATABASE': ODS, 'MYSQL_LOGIN_PATH': 'integration',
           'MYSQL_TEST_LOGIN_FILE': str(directory / 'login.cnf')}
    subprocess.run([str(client.with_name('mysql_config_editor')), 'set', '--login-path=integration',
                    '--user=root', f'--socket={sock}'], env=env, check=True)
    cmd = ['bash', 'build/upgrade_final_wave.sh']
    subprocess.run(cmd, env=env, cwd=ROOT, check=True)
    for table, original in before.items():
        current = set(rows(root, f'SELECT * FROM `{table}`'))
        if table.lower() in ('permission', 'rolepermission', 'requestworkflowaction', 'requestworkflowtransition'):
            assert original <= current
        else:
            assert current == original, table
    mirrors = [('BorrowerProfile','UserID'), ('LoanRequest','RequestID'), ('RequestEvaluation','EvaluationID'),
               ('FundingCommitment','CommitmentID'), ('Loan','LoanID'), ('Installment','LoanID,InstallmentNumber'),
               ('Repayment','LoanID,RepaymentNumber'), ('RepaymentAllocation','LoanID,RepaymentNumber,InstallmentNumber')]
    for table, keys in mirrors:
        live = rows(root, f'SELECT {keys} FROM {table} ORDER BY {keys}')
        history = rows(root, f"SELECT {keys} FROM {table}History WHERE HistoryOp='BASELINE' ORDER BY {keys}")
        assert history == live, table
    refused = subprocess.run(cmd, env=env, cwd=ROOT, text=True, capture_output=True)
    assert refused.returncode and not refused.stdout and 'before upgrading' in refused.stderr, refused
    if existing_journal:
        assert report_state(sock) == (prior_publication[2], prior_publication[3])
        assert load_and_reconcile(sock, directory / 'warehouse.duckdb', quarters, root) == prior_publication
        print('PASS existing warehouse and reporting publication survived ODS cutover and replay')
    print(f'PASS populated upgrade from {revision} journal={existing_journal}; verified {len(before)} prior '
          f'tables, eight baseline key sets, second invocation refused before DDL', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upgrade', choices=('dashboard', 'quarterly'), help='start from the populated prior ODS')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='integrated-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock, script), connect(sock) as root:
            if args.upgrade:
                upgraded_fixture(directory, sock, script, root, args.upgrade == 'quarterly')
            else:
                for path in (ROOT / 'database/manifest.txt').read_text().splitlines():
                    if path.startswith('database/'):
                        script(ROOT / path, None if path.endswith('/00_create_database.sql') else ODS)
                script(ROOT / 'tests/reporting/quarterly_seed.sql', ODS)
            if args.upgrade != 'quarterly':
                reporting_services(script, root)
            for role in ('repay_gateway', 'console_operator'):
                rows(root, f"CREATE USER '{role}'@'localhost'")
            root.select_db(ODS)
            grants(directory, script)
            permissions(sock)
            exercise(sock, directory, root)
    print('PASS integrated settlement, history, dashboard and three-store replay')


if __name__ == '__main__':
    main()
