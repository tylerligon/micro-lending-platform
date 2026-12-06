"""Build, upgrade and exercise the combined services from an exact local tag."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/reporting'))
from live_quarterly import connect, denied, rows, server

BASELINE = '4280c8d4615005ed6e693dcf0427f1cd82d92f6e'
ODS = 'micro_lending_midterm_demo'
REPORTING = 'micro_lending_reporting'
# New permissions are expected. Keep even the old permission rows byte-for-byte.
ADDITIVE = {'Permission','RolePermission','IndicatorValue','BorrowerFormField'}
REPORT_GRANTS = {
    'console_operator': {'sp_delegated_rq08_history','sp_rq03_participation','sp_rq04_worklist','sp_rq05_delinquency',
                         'sp_rq06_monthly','sp_report_loan_detail','sp_oversight_notes'},
    'credit_gateway': {'sp_review_queue_page','sp_review_request_detail','sp_marketplace_receipts',
                       'sp_delegated_finish_credit','sp_delegated_cancel_request_detail'},
    'borrower_gateway': {'sp_delegated_borrower_workspace','sp_delegated_submit_request'},
    'assessment_worker': {'sp_assess_request','sp_pending_assessment_requests'},
    'delinquency_worker': {'sp_run_due_delinquency'},
    'funding_expiry_worker': {'sp_expire_request','sp_due_funding_requests','sp_run_due_funding_request'},
    'repayment_form_admin': {'sp_delegated_set_repayment_amount_format'},
    'repay_gateway': {'sp_delegated_post_repayment_form'},
    'identity_pruner': {'sp_prune_delegations'},
}


def git(*args):
    return subprocess.run(['git','-C',str(ROOT),*args], text=True, check=True, capture_output=True).stdout.strip()


def archive(repo, revision, directory):
    directory.mkdir()
    archive_file = directory.parent / (directory.name+'.tar')
    subprocess.run(['git','-C',str(repo),'archive','--output',str(archive_file),revision], check=True)
    subprocess.run(['tar','-xf',str(archive_file),'-C',str(directory)], check=True)


def installer(directory, sock):
    client = Path(os.environ['MYSQL_CLIENT_BIN']).resolve()
    env = dict(os.environ, MYSQL_UNIX_SOCKET=str(sock), MYSQL_LOGIN_PATH='candidate-installer',
               MYSQL_TEST_LOGIN_FILE=str(directory/'login.cnf'), MYSQL_BIN=str(client), PYTHON_BIN=sys.executable)
    subprocess.run([str(client.with_name('mysql_config_editor')), 'set', '--login-path=candidate-installer',
                    '--user=root', f'--socket={sock}'], env=env, check=True)
    return env


def evaluate(repo, tag, commit, output, env):
    subprocess.run(['bash', str(repo/'build/evaluate_release.sh'),tag,str(output),commit],
                   env=env, check=True, timeout=150)
    record = json.loads((output/'build-record.json').read_text())
    assert record['commit']==commit and record['outcome']=='passed'
    return record


def build_evidence(output):
    names = ('build.log', 'build-record.json', 'source-register.json', 'build-audit.jsonl', 'object-versions.json')
    return (output/name for name in names if (output/name).is_file())


def verify_grants(sock, output):
    import pymysql

    passwords = json.loads((output/'private-service-credentials.json').read_text())
    for account, procedures in REPORT_GRANTS.items():
        connection = pymysql.connect(unix_socket=str(sock), user=account, password=passwords[account], database=ODS)
        with closing(connection):
            grants = '\n'.join(row[0] for row in rows(connection, 'SHOW GRANTS'))
            assert all(procedure in grants for procedure in procedures), account
            denied(connection, 'SELECT * FROM RepaymentHistory LIMIT 1')
            denied(connection, 'UPDATE Loan SET LoanState=LoanState WHERE 1=0')
            denied(connection, "DELETE FROM IndicatorValue WHERE IndicatorCode='D1Installments'")
    for name in ('ta_admin','ta_auditor'):
        with closing(pymysql.connect(unix_socket=str(sock),user=name,password=passwords[name],database=ODS)) as reader:
            denied(reader, 'UPDATE AuditEvent SET Outcome=Outcome WHERE 1=0')
            denied(reader, 'DELETE FROM AuditEvent WHERE 1=0')
    signers = json.loads((output/'private-delegation-keys.json').read_text())
    assert set(signers) == {'console_operator','credit_gateway','borrower_gateway','repay_gateway','repayment_form_admin'}
    for item in build_evidence(output):
        contents = item.read_text()
        assert all(value not in contents for value in (*passwords.values(), *signers.values()))


def verify_integrity(root):
    import pymysql
    root.select_db(ODS)
    checks = (
        ("INSERT INTO `User` SELECT * FROM `User` WHERE UserID=1", 1062),
        ("INSERT INTO BorrowerProfile (UserID,MonthlyIncomeCipher,ExternalObligationsCipher) VALUES (99999,X'01',X'01')", 1452),
        ("INSERT INTO BorrowerProfile (UserID,MonthlyIncomeCipher,ExternalObligationsCipher) VALUES (NULL,X'01',X'01')", 1048),
        ("UPDATE LoanRequest SET RequestState='Repaid' WHERE RequestID=103 AND RequestState='OpenFunding'", 1644),
        ("DELETE FROM `User` WHERE UserID=1", 1451),
        ("DELETE FROM Repayment WHERE LoanID=501 AND RepaymentNumber=1", 1644),
    )
    prior = before_after(root)
    for sql, expected in checks:
        try:
            rows(root,sql)
        except pymysql.MySQLError as exc:
            assert exc.args[0] == expected, (sql,exc.args)
        else:
            raise AssertionError(f'Expected {expected} for {sql}')
    assert before_after(root) == prior
    print('PASS AC-23 duplicate, foreign key, required field, illegal request state, referenced user '
          'and posted payment deletion rejected; all source and history rows preserved', flush=True)


def service_grants(root, accounts):
    return {name: {line for (line,) in rows(root, f"SHOW GRANTS FOR '{name}'@'localhost'")}
            for name in accounts}


def check_models(directory, sock, warehouse):
    subprocess.run([sys.executable, str(directory/'docs/diagrams/tools/check_executable_model.py'),
                    '--socket',str(sock),'--ods',ODS,'--publication',REPORTING,
                    '--warehouse',str(warehouse)], check=True)


def before_after(root):
    def capture(schema):
        tables = rows(root, """SELECT TABLE_NAME FROM information_schema.TABLES
                        WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME""", (schema,))
        return {name: set(rows(root, f'SELECT * FROM `{schema}`.`{name}`')) for (name,) in tables}
    return capture(ODS),capture(REPORTING)


def check_signed_upgrade(directory, prior, candidate, clean_grants):
    signed = '5b414a31f4a128025605c515095a0746f94bf83f'
    tag = 'scratch-signed-predecessor'
    subprocess.run(['git','-C',str(prior),'switch','--quiet','--detach',signed],check=True)
    subprocess.run(['git','-C',str(prior),'tag',tag,signed],check=True)
    upgrade = directory/'signed-upgrade'
    upgrade.mkdir()
    with server(upgrade) as (sock,_), closing(connect(sock)) as root:
        env = dict(installer(upgrade,sock), MYSQL_DATABASE=ODS)
        output = upgrade/'built'
        evaluate(prior,tag,signed,output,env)
        original, publication = before_after(root)
        store = output/'warehouse.duckdb'
        digest = hashlib.sha256(store.read_bytes()).digest()
        commands = [['bash',f'build/upgrade_{stage}.sh'] for stage in ('lending_forms','audit_capture')]
        for command in commands:
            subprocess.run(command,cwd=candidate,env=env,check=True,timeout=150,stdout=subprocess.DEVNULL)
        actual, published = before_after(root)
        for name, snapshot in original.items():
            assert snapshot <= actual[name], name
        for name, snapshot in publication.items():
            assert snapshot == published[name], name
        assert 'ControlChange' in actual and 'PublicationChange' in published
        assert service_grants(root,clean_grants) == clean_grants
        check_models(candidate,sock,store)
        for command in commands:
            retry = subprocess.run(command,cwd=candidate,env=env,capture_output=True,text=True)
            assert retry.returncode and 'Expected' in retry.stderr, (command,retry.stderr)
            assert (actual,published) == before_after(root)
            assert service_grants(root,clean_grants) == clean_grants
        assert hashlib.sha256(store.read_bytes()).digest() == digest
        print(f'PASS signed predecessor {signed}: {len(original)} populated-source tables compared; both offline upgrades, grants, all prior rows, publication and DuckDB preserved; both reruns refused',flush=True)


def check_published_upgrade(directory, prior, candidate, clean_grants):
    base = 'd376817a04dee11aaa06def15f4791ad4ccff7d7'
    tag = 'scratch-published-history-predecessor'
    subprocess.run(['git','-C',str(prior),'switch','--quiet','--detach',base], check=True)
    subprocess.run(['git','-C',str(prior),'tag',tag,base], check=True)
    home = directory/'published-upgrade'
    home.mkdir()
    with server(home) as (sock,_), closing(connect(sock)) as root:
        env = dict(installer(home,sock), MYSQL_DATABASE=ODS)
        output = home/'built'
        evaluate(prior,tag,base,output,env)
        original, published = before_after(root)
        warehouse = output/'warehouse.duckdb'
        digest = hashlib.sha256(warehouse.read_bytes()).digest()
        command = ['bash','build/upgrade_cycle_history.sh']
        subprocess.run(command,cwd=candidate,env=env,check=True,stdout=subprocess.DEVNULL)
        after, report = before_after(root)
        for name, data in original.items():
            if name in ('BorrowerFormField','ControlChange','IndicatorValue','DelegationAsset'):
                assert data < after[name], name
            else:
                assert data == after[name], name
        assert report == published and hashlib.sha256(warehouse.read_bytes()).digest() == digest
        check_models(candidate,sock,warehouse)
        assert service_grants(root,clean_grants) == clean_grants
        assert subprocess.run(command,cwd=candidate,env=env,capture_output=True).returncode != 0
        assert before_after(root) == (after, report)
        print('PASS published December 5 ODS upgrade, unchanged historical financial and audit rows, '
              'publication, warehouse, grant parity and safe repeat refusal',flush=True)


def check_versioned_upgrade(directory, prior, tag, commit, reference, evidence):
    predecessor = 'c966c71c7216553e0d2cf028de0af9ee140c5454'
    prior_tag = 'scratch-before-object-versioning'
    subprocess.run(['git', '-C', str(prior), 'tag', prior_tag, predecessor], check=True)
    for label in ('object-upgrade', 'object-upgrade-drift'):
        target = directory / label
        target.mkdir()
        with server(target) as (sock,_), closing(connect(sock)) as root:
            env = installer(target,sock)
            build = target/'built'
            evaluate(prior, prior_tag, predecessor, build, env)
            store = build/'warehouse.duckdb'
            original, reporting = before_after(root)
            financial = ('User', 'LoanRequest', 'RequestEvaluation', 'FundingCommitment',
                         'Loan', 'Installment', 'Repayment', 'RepaymentAllocation', 'AuditEvent', 'AuditChange')
            passwords = json.loads((build/'private-service-credentials.json').read_text())
            grants = service_grants(root, passwords)
            prior_count = sum(len(original[key]) for key in financial)
            assert prior_count > 0
            if label.endswith('-drift'):
                rows(root, f'CREATE VIEW {REPORTING}.VersionProbe AS SELECT 1 AS Marker')
            result_dir = target/'version-record'
            command = [sys.executable, 'build/upgrade_versioned.py', tag, commit, str(store),
                       str(reference), str(result_dir)]
            result = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, timeout=160)
            state = json.loads((result_dir/'upgrade-record.json').read_text())
            registered = rows(root, """SELECT Outcome FROM build_admin.BuildRun
                WHERE ResolvedCommit=%s ORDER BY StartedAt""", (commit,))
            if label.endswith('-drift'):
                assert result.returncode != 0 and state['outcome']=='failed', result.stderr
                assert state['stage']=='verify' and registered==(('failed',),), state
                differences = json.loads((result_dir/'object-differences.json').read_text())
                assert any(item['name'].lower()=='versionprobe' and item['expected'] is None
                           for item in differences), differences
                assert rows(root, """SELECT COUNT(*) FROM build_admin.StoreVersion
                                      WHERE ReleaseCommit=%s""", (commit,))==((0,),)
                assert rows(root, """SELECT COUNT(*) FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA='build_admin' AND TABLE_NAME='BuildObjectVersion'""")==((0,),)
                print('PASS installed-but-unverified drift retained the predecessor and received no stamps', flush=True)
            else:
                assert result.returncode==0 and state['outcome']=='passed', result.stderr
                assert registered==(('passed',),), state
                actual, reported = before_after(root)
                assert {key: actual[key] for key in financial} == {key: original[key] for key in financial}
                assert reported == reporting and service_grants(root, passwords)==grants
                definitions = json.loads(reference.read_text())
                assert json.loads((result_dir/'objects-after.json').read_text())==definitions
                new, changed, unchanged = rows(root, """SELECT SUM(PriorSHA256 IS NULL),
                    SUM(PriorSHA256 <> DefinitionSHA256), SUM(PriorSHA256 = DefinitionSHA256)
                    FROM build_admin.BuildObjectVersion""")[0]
                assert new > 0 and changed > 0 and unchanged > 0
                retry = subprocess.run(command[:-1] + [str(target/'repeat')], cwd=ROOT, env=env,
                                       text=True, capture_output=True, timeout=160)
                assert retry.returncode != 0 and 'no prior versioned upgrade attempt' in retry.stderr
                assert rows(root, """SELECT COUNT(*) FROM build_admin.BuildRun
                    WHERE ResolvedCommit=%s""", (commit,))==((1,),)
                print(f'PASS versioned populated upgrade: {new} new, {changed} changed, '
                      f'{unchanged} unchanged; business data, audit, publication, grants and warehouse preserved',
                      flush=True)
            if evidence:
                archive_dir = evidence / label
                archive_dir.mkdir()
                for artifact in result_dir.glob('*.json'):
                    shutil.copyfile(artifact, archive_dir/artifact.name)


def verify_audit_inventory(root, warehouse, source):
    expected = {}
    for line in source.splitlines():
        parts = [cell.strip() for cell in line.split('|')]
        if len(parts) == 6 and parts[1] in ('ODS','Warehouse','Reporting','Registry'):
            expected.setdefault(parts[1], []).extend(parts[2].split(', '))
    actual = {}
    for store,schema in (('ODS',ODS),('Reporting',REPORTING),('Registry','build_admin')):
        actual[store] = [name for name, in rows(root, """SELECT TABLE_NAME FROM information_schema.TABLES
            WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE'""", (schema,))]
    with duckdb.connect(str(warehouse), read_only=True) as db:
        actual['Warehouse'] = [name for name, in db.execute('SHOW TABLES').fetchall()]
    for store, tables in actual.items():
        # Duplicate entries also fail to match the live census.
        assert sorted(tables) == sorted(expected[store]), (store, tables, expected[store])
    print('PASS audit inventory matches installed tables:', {k:len(v) for k,v in actual.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag', help='exact local tag already pointing at the reviewed commit')
    parser.add_argument('commit', help='full expected commit SHA')
    parser.add_argument('--evidence-dir', type=Path, help='new directory for the sanitized exact-tag build record')
    args = parser.parse_args()
    if args.evidence_dir:
        args.evidence_dir.mkdir(exist_ok=False)
    ref = f'refs/tags/{args.tag}'
    git('show-ref','--verify',ref)
    assert git('rev-parse',f'{ref}^{{commit}}')==args.commit
    with tempfile.TemporaryDirectory(prefix='relcand-',dir='/tmp') as temp:
        directory = Path(temp)
        candidate = directory/'candidate'
        archive(ROOT,ref,candidate)
        clean = directory/'clean'
        clean.mkdir()
        with server(clean) as (sock,_):
            output = clean/'built'
            record = evaluate(ROOT,args.tag,args.commit,output,installer(clean,sock))
            verify_grants(sock,output)
            with closing(connect(sock)) as root:
                assert rows(root, 'SELECT DISTINCT ReleaseCommit FROM build_admin.StoreVersion') == ((args.commit,),)
                assert rows(root, 'SELECT COUNT(*) FROM build_admin.StoreVersion') == ((3,),)
                assert rows(root, """SELECT COUNT(*) FROM build_admin.BuildObjectVersion
                    WHERE PriorSHA256 IS NULL AND DefinitionSHA256 IS NOT NULL""") == (
                        (record['validation']['object_versions'],),)
                assert rows(root, """SELECT EnvironmentManifest->>'$.installer_account' = USER()
                    FROM build_admin.BuildRun""") == ((1,),)
                verify_audit_inventory(root, output/'warehouse.duckdb',
                                       git('show', f'{args.commit}:docs/evidence/audit-coverage.md'))
                assert rows(root, f"""SELECT DISTINCT r.PermissionCode FROM {ODS}.RolePermission r
                    LEFT JOIN {ODS}.DelegationAsset a USING(PermissionCode)
                    WHERE a.PermissionCode IS NULL""") == ()
                print('PASS every assigned human permission has a role-to-asset entry',flush=True)
                verify_integrity(root)
                clean_grants = service_grants(root, json.loads((output/'private-service-credentials.json').read_text()))
            check_models(candidate, sock, output/'warehouse.duckdb')
            if args.evidence_dir:
                for item in build_evidence(output):
                    shutil.copyfile(item, args.evidence_dir/item.name)
            print('PASS exact-tag build, three registered stores, canonical grant subsets and direct access denials',
                  record['validation']['ods_census'], flush=True)

        prior = directory/'prior'
        subprocess.run(['git','clone','--quiet','--shared','--no-checkout',str(ROOT),str(prior)],check=True)
        subprocess.run(['git','-C',str(prior),'switch','--detach',BASELINE],check=True)
        subprocess.run(['git','-C',str(prior),'tag','scratch-pre-operational-reports',BASELINE],check=True)
        upgrade = directory/'upgrade'
        upgrade.mkdir()
        with server(upgrade) as (sock,_), closing(connect(sock)) as root:
            env = installer(upgrade,sock)
            output = upgrade/'built'
            evaluate(prior,'scratch-pre-operational-reports',BASELINE,output,env)
            accounts = ('credit_gateway','repayment_form_admin','borrower_gateway','assessment_worker',
                        'funding_expiry_worker','delinquency_worker','identity_pruner')
            rows(root, 'CREATE USER ' + ', '.join(f"'{name}'@'localhost'" for name in accounts))
            rows(root, "UPDATE performance_schema.setup_consumers SET ENABLED='YES' WHERE NAME='events_transactions_current'")
            rows(root, "UPDATE performance_schema.setup_instruments SET ENABLED='YES' WHERE NAME='transaction'")
            # The older evaluator did not provision the independently deployed workers.
            # Install their documented predecessor grants before comparing the upgrade.
            for name in ('borrower_intake', 'credit_workflow', 'review_queue', 'lender_marketplace',
                         'funding_expiry', 'delinquency_worker', 'lending_service'):
                grants_sql = (prior/'database'/f'{name}_grants.sql').read_text()
                if name in ('credit_workflow','review_queue','lender_marketplace'):
                    grants_sql = grants_sql.replace("'console_operator'", "'credit_gateway'")
                subprocess.run([env['MYSQL_BIN'],'--login-path=candidate-installer',ODS],
                               input=grants_sql,text=True,env=env,check=True)
            original, publication = before_after(root)
            assert all(publication.values()), 'Expected populated publication tables'
            store = output/'warehouse.duckdb'
            warehouse_digest = hashlib.sha256(store.read_bytes()).digest()
            env = dict(env, MYSQL_DATABASE=ODS, LENDING_MYSQL_USER='console_operator',LENDING_CREDIT_MYSQL_USER='credit_gateway')
            command = ['bash','build/upgrade_operational_reports.sh']
            subprocess.run(command, cwd=candidate, env=env, check=True, timeout=150, stdout=subprocess.DEVNULL)
            actual, after_publication = before_after(root)
            assert actual.keys()-original.keys()=={
                'LendingFormField','DelegationSigner','DelegationCheckout','DelegationPhase',
                'DelegationAsset','DelegationActivity','ControlChange'} and sum(map(len, original.values())) > 0
            assert rows(root,f'SELECT Revision,MinFractionDigits FROM {ODS}.LendingFormField')==((1,0),)
            for name, snapshot in original.items():
                if name in ADDITIVE:
                    assert snapshot < actual[name], name
                else:
                    assert snapshot == actual[name], name
            assert after_publication == {**publication, 'PublicationChange': set()}
            assert hashlib.sha256(store.read_bytes()).digest()==warehouse_digest
            assert rows(root,f'SELECT COUNT(*) FROM {ODS}.RepaymentHistory')[0][0] > 0
            assert rows(root,f'SELECT COUNT(*) FROM {ODS}.QuarterlyChange')[0][0] > 0
            with closing(connect(sock,'credit_gateway',ODS)) as gateway:
                grants = '\n'.join(grant for grant, in rows(gateway, 'SHOW GRANTS'))
                assert 'sp_prepare_credit' not in grants
                assert 'sp_delegated_prepare_credit' in grants
                denied(gateway, 'SELECT * FROM RequestEvaluation LIMIT 1')
                rows(gateway, 'SET @ml_signed_in_user=6')
                assert rows(gateway, 'CALL sp_review_queue_page(NULL,NULL,NULL,NULL,NULL)')[0][0] == 0
            check_models(candidate, sock, store)
            after_grants = service_grants(root, clean_grants)
            for name, expected in clean_grants.items():
                assert after_grants[name] == expected, (name, after_grants[name] ^ expected)
            print(f'PASS all {len(clean_grants)} runtime grant sets match fresh installation', flush=True)
            retry = subprocess.run(command, cwd=candidate, env=env, capture_output=True, text=True)
            assert retry.returncode != 0 and 'Expected a complete predecessor ODS' in retry.stderr
            assert before_after(root) == (actual, after_publication)
            assert service_grants(root, clean_grants) == after_grants
            assert hashlib.sha256(store.read_bytes()).digest() == warehouse_digest
            print(f'PASS populated upgrade: {len(original)} ODS tables, published rows and DuckDB preserved; rerun rejected',
                  flush=True)
        check_signed_upgrade(directory, prior, candidate, clean_grants)
        check_published_upgrade(directory, prior, candidate, clean_grants)
        check_versioned_upgrade(directory, prior, args.tag, args.commit,
                                clean/'built'/'object-versions.json', args.evidence_dir)
        for harness in ('tests/reporting/operational_live.py','tests/borrower_repayment/live.py'):
            subprocess.run([sys.executable,harness],cwd=candidate,check=True,timeout=240)


if __name__=='__main__':
    main()
