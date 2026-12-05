"""Start a disposable MySQL server and exercise SQL, migration and real HTTP concurrency.
MYSQLD_BIN and MYSQL_CLIENT_BIN select installed binaries. No running/development DB is used.
"""
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
from pathlib import Path
import json,os,secrets,select,shutil,socket,subprocess,sys,tempfile,threading,time
import urllib.request,urllib.error
from unittest.mock import patch

ROOT=Path(__file__).parents[2]
sys.path.insert(0,str(ROOT/'app'))
from admin_console import make_server,Database,ActionError
from security import hash_password
from telemetry import Telemetry


def check_daily_ods_metrics(sql, db, commands, screen):
    sql((ROOT / 'tests/sql/daily_ods_metrics.sql').read_text(), db)

    day = '2026-09-12'
    cutoff = f'{day} 12:00:00.000000'
    header = 'DayUTC\tCutoffUTC\tRequestsSubmitted\tLoansActivated\tFundedPrincipal\tRepaymentsPosted'

    def metrics(actor, selected_day=day, as_of=cutoff):
        # The ODS uses UTC DATETIME values regardless of the client's time zone.
        return sql(f"SET SESSION time_zone='-07:00'; CALL sp_daily_ods_metrics({actor}, '{selected_day}', '{as_of}');",
                   db, ok=False)

    def expect(actor, expected, selected_day=day, as_of=cutoff):
        result = metrics(actor, selected_day, as_of)
        assert result.returncode == 0, result.stderr
        row = '\t'.join((selected_day, as_of, *expected))
        assert result.stdout.splitlines() == [header, row], (actor, row, result.stdout)
        return result.stdout.splitlines()[1]

    def expect_denied(actor):
        result = metrics(actor)
        assert result.returncode and result.stdout == '', result
        assert 'ERROR 1644 (45000)' in result.stderr and 'Permission denied' in result.stderr, result.stderr

    # Requests 103, 104, 109. Loans 502 and 504: 600.01 + 600.01.
    # Payments (502,1), (502,2), (504,1), (501,2): 200.02 + 199.99 + 10.01 + 10.01.
    midday = ('3', '2', '1200.02', '420.03')
    admin_midday = expect(5, midday)
    auditor_midday = expect(6, midday)

    # Change a counted request's state and commit three events one microsecond after cutoff.
    sql("""
        START TRANSACTION;
        UPDATE LoanRequest SET RequestState='Rejected', TerminalReason='Fictional review'
        WHERE RequestID=103;
        INSERT INTO LoanRequest (RequestID, BorrowerID, Purpose, Principal, InstallmentCount,
                                 PolicyCode, RequestState, CreatedAt, SubmittedAt)
        VALUES (105, 1, 'After cutoff', 100.07, 3, 'D1', 'Funded', '2026-09-11', '2026-09-12 12:00:00.000001');
        INSERT INTO Loan (LoanID, RequestID, ActivatedAt, LastEvaluatedAt)
        VALUES (505, 105, '2026-09-12 12:00:00.000001', '2026-09-12 12:00:00.000001');
        INSERT INTO OperationReceipt (OperationID, CallerUserID, OperationReference, ActionCode)
        VALUES (606, 1, 'payment-after-cutoff', 'PostRepayment');
        INSERT INTO Repayment (LoanID, RepaymentNumber, OperationID, Amount, PostedAt)
        VALUES (501, 3, 606, 2.22, '2026-09-12 12:00:00.000001');
        INSERT INTO RepaymentAllocation (LoanID, RepaymentNumber, InstallmentNumber, AllocatedPrincipal)
        VALUES (501, 3, 1, 2.22);
        COMMIT;
    """, db)

    for actor in (5, 6):
        expect(actor, midday)
        # Remove the at-cutoff request, loan and two equal-amount payments.
        expect(actor, ('2', '1', '600.01', '400.01'), as_of=f'{day} 11:59:59.999999')
        # Add request 105, loan 505 (100.07), and payments 2.22 + 3.33 to midday.
        expect(actor, ('4', '3', '1300.09', '425.58'), as_of='2026-09-13 00:00:00.000001')
        # Previous day: requests 101, 102, 110, loan 501, payment (501,1).
        expect(actor, ('3', '1', '300.00', '12.34'), selected_day='2026-09-11')
        # Next day: requests 106/107, loans 506/507 (100.08 + 100.09), and 4.44 + 5.55.
        expect(actor, ('2', '2', '200.17', '9.99'), '2026-09-13', '2026-09-13 00:00:00.000001')
        expect(actor, ('0', '0', '0.00', '0.00'), selected_day='2026-09-10')
        expect(actor, ('0', '0', '0.00', '0.00'), as_of='2026-09-11 23:59:59.999999')

    expect_denied(1)
    # Revoke each existing summary grant and show that authorization is rechecked.
    sql("CALL sp_configure_permission(5,'Auditor','loan.read',NULL,0);", db)
    expect_denied(6)
    expect(5, midday)
    sql("CALL sp_configure_permission(5,'Auditor','loan.read','ALL',1);", db)
    expect(6, midday)
    sql("CALL sp_configure_permission(5,'Auditor','request.read',NULL,2);", db)
    expect_denied(6)
    sql("CALL sp_configure_permission(5,'Auditor','request.read','ALL',3);", db)
    expect(6, midday)
    print('PASS FR-34 / AC-31 dashboard SQL: UTC boundaries, exact cents, cutoff, event grain and scope', flush=True)
    print(f'{header}\n{admin_midday} (Administrator)\n{auditor_midday} (Auditor)', flush=True)
    print('Dashboard denial: Borrower and Auditor after each grant revocation returned 1644 (45000), no rows', flush=True)

    screen.prepare()
    # Independent coordinator read for comparison with the authenticated service.
    detail_query = f"""
        SELECT RequestID FROM LoanRequest
        WHERE SubmittedAt >= '{day}' AND SubmittedAt < DATE_ADD('{day}', INTERVAL 1 DAY)
            AND SubmittedAt <= '{cutoff}'
        ORDER BY RequestID;
    """
    writer = subprocess.Popen(
        commands + ['--unbuffered', '--skip-column-names', db],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        writer.stdin.write("""
            START TRANSACTION;
            INSERT INTO LoanRequest (RequestID, BorrowerID, Purpose, Principal, InstallmentCount,
                                     PolicyCode, RequestState, CreatedAt, SubmittedAt)
            VALUES (111, 1, 'Late commit', 120.00, 3, 'D1', 'Submitted',
                    '2026-09-11', '2026-09-12 11:30:00');
            SELECT 'pending commit';
        """)
        writer.stdin.flush()
        assert select.select([writer.stdout], [], [], 10)[0], 'Late writer did not reach its commit barrier'
        assert writer.stdout.readline().strip() == 'pending commit', 'Late writer did not stage the fixture'
        expect(5, midday)
        before_keys = sql(detail_query, db).stdout.splitlines()[1:]
        assert before_keys == ['103', '104', '109'], before_keys
        screen.before_commit()
        _, stderr = writer.communicate('COMMIT;\n', timeout=10)
        assert writer.returncode == 0, stderr
    finally:
        if writer.poll() is None:
            writer.kill()
            writer.communicate()

    screen.after_commit()
    after_keys = sql(detail_query, db).stdout.splitlines()[1:]
    assert after_keys == ['103', '104', '109', '111'], after_keys
    refreshed = expect(5, ('4', *midday[1:]))
    refreshed_count = refreshed.split('\t')[2]
    print(f'PASS late-commit diagnostic at fixed cutoff: displayed count 3 with keys {", ".join(before_keys)}; '
          f'fresh SQL detail keys {", ".join(after_keys)}; refreshed count {refreshed_count}', flush=True)


def main():
    binary=os.environ.get('MYSQLD_BIN') or shutil.which('mysqld')
    client=os.environ.get('MYSQL_CLIENT_BIN') or shutil.which('mysql')
    if not binary or not client:raise SystemExit('Set MYSQLD_BIN and MYSQL_CLIENT_BIN to installed MySQL binaries')
    with tempfile.TemporaryDirectory(prefix='lending-integration-') as directory:
        directory=Path(directory);data=directory/'data';data.mkdir()
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        options=['--no-defaults','--user='+__import__('getpass').getuser(),f'--basedir={Path(binary).parent.parent}',f'--datadir={data}']
        subprocess.run([binary]+options+['--initialize-insecure',f'--log-error={directory}/init.log'],check=True)
        mysql_socket = directory/'mysql.sock'
        process=subprocess.Popen([binary]+options+[f'--socket={mysql_socket}','--bind-address=127.0.0.1',f'--port={port}','--mysqlx=0',f'--log-error={directory}/server.log'])
        commands=[client,'--no-defaults','--protocol=TCP','--host=127.0.0.1',f'--port={port}','--user=root','--batch','--binary-as-hex']
        def sql(text,db=None,ok=True):
            result=subprocess.run(commands+([db] if db else []),input=text,text=True,capture_output=True)
            if ok and result.returncode:raise AssertionError(result.stderr+result.stdout[-1600:])
            return result
        try:
            for _ in range(100):
                if not sql('SELECT 1',ok=False).returncode:break
                if process.poll() is not None:raise AssertionError((directory/'server.log').read_text())
                time.sleep(.1)
            else:raise AssertionError('MySQL startup timed out')
            print('MySQL server ' + sql('SELECT VERSION();').stdout.splitlines()[-1], flush=True)
            from dashboard_checks import DashboardChecks, mysql_wrapper
            db = 'micro_lending_dev'
            setup_wrapper = mysql_wrapper(directory/'setup-mysql', commands[:6])
            with patch.dict(os.environ, {'MYSQL_BIN': str(setup_wrapper)}):
                for script in ('setup_local.sh', 'build_database.sh'):
                    subprocess.run(['bash', 'build/'+script], cwd=ROOT, check=True)
            print('PASS normal setup_local.sh and build_database.sh on empty disposable MySQL', flush=True)
            paths = [p for p in (ROOT/'database/manifest.txt').read_text().splitlines()
                     if p.startswith('database/') and '00_create_database' not in p and '/05_validation/' not in p]
            sql("CREATE USER 'console_operator'@'localhost';")
            grants = (ROOT/'database/entitlements_console_grants.sql').read_text()
            sql(grants.replace('micro_lending_midterm_demo',db), db)
            runtime_commands = commands[:5] + ['--user=console_operator']
            with DashboardChecks(directory, sql, db, runtime_commands) as screen:
                check_daily_ods_metrics(sql, db, commands, screen)
            for db in ['micro_lending_midterm_test','micro_lending_workflow_test']:
                sql(f'CREATE DATABASE {db} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;')
                if db=='micro_lending_midterm_test':
                    with patch.dict(os.environ, {'MYSQL_BIN': str(setup_wrapper)}):
                        subprocess.run(['bash','build/build_database.sh','--sample',db],cwd=ROOT,check=True)
                    result=sql((ROOT/'tests/sql/midterm_demo.sql').read_text(),db)
                    assert result.stdout.splitlines()[-2:] == ['PassedMidtermChecks', '45']
                    sql((ROOT/'tests/sql/entitlements.sql').read_text(),db)
                    sql((ROOT/'tests/sql/request_workflow.sql').read_text(),db)
                    print(sql((ROOT/'database/05_validation/010_object_validation.sql').read_text(),db).stdout,flush=True)
                    print('PASS 45 midterm checks, entitlement SQL and table-driven workflow regressions',flush=True)
                else:
                    for path in paths:sql((ROOT/path).read_text(),db)
                    result=sql((ROOT/'tests/sql/early_workflows.sql').read_text(),db)
                    assert '\npassed_checks\n87\n' in '\n' + result.stdout, 'Expected 87 early-workflow checks'
                    print('PASS 87 early-workflow checks',flush=True)
            # Upgrade from committed 1deed92, retaining existing business/audit records.
            upgrade='upgrade_test';sql('CREATE DATABASE '+upgrade+' CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;')
            revision = '1deed928192f0f203e4f780e1b1a87daa957951a'
            historical_manifest = subprocess.check_output(
                ['git', 'show', revision + ':database/manifest.txt'], cwd=ROOT, text=True
            )
            for path in historical_manifest.splitlines():
                if not path.startswith('database/') or '00_create_database' in path or '/05_validation/' in path:
                    continue
                old = subprocess.check_output(['git', 'show', revision + ':' + path], cwd=ROOT, text=True)
                sql(old,upgrade)
            sql("INSERT INTO `User`(UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash) VALUES(1,'preserve','Preserve','preserve',X'01','test'); INSERT INTO UserRole(UserID,RoleCode) VALUES(1,'Borrower'); INSERT INTO BorrowerProfile(UserID,MonthlyIncomeCipher,ExternalObligationsCipher) VALUES(1,X'01',X'01'); CALL sp_create_loan_request(1,'Preserved Draft','300',3);",upgrade)
            snapshot='SELECT * FROM `User`; SELECT * FROM LoanRequest; SELECT * FROM UserRole; SELECT * FROM AuditEvent; SELECT * FROM AuditChange;'
            before=sql(snapshot,upgrade).stdout
            for path in ['database/migrations/020_entitlements.sql','database/02_programmability/025_entitlements.sql','database/04_seed/015_permissions.sql','database/migrations/021_replace_early_routines.sql','database/02_programmability/030_procedures.sql','database/02_programmability/031_draft_cancellation.sql']:
                committed=subprocess.run(['git','show','189ed0f:'+path],cwd=ROOT,text=True,capture_output=True,check=True).stdout
                sql(committed,upgrade)
            for path in ['database/migrations/030_request_workflow.sql','database/02_programmability/025_entitlements.sql','database/02_programmability/026_request_workflow.sql','database/04_seed/016_request_workflow.sql','database/02_programmability/030_procedures.sql','database/02_programmability/031_draft_cancellation.sql']:
                sql((ROOT/path).read_text(),upgrade)
            assert sql(snapshot,upgrade).stdout==before
            assert sql("SELECT COUNT(*) FROM RequestWorkflowTransition;",upgrade).stdout.splitlines()[-1]=='4'
            sql("CALL sp_create_loan_request(1,'After table-driven upgrade','300',3);",upgrade)
            upgraded_id=sql("SELECT RequestID FROM LoanRequest WHERE Purpose='After table-driven upgrade';",upgrade).stdout.splitlines()[-1]
            sql("CALL sp_update_loan_request(1,"+upgraded_id+",0,'Upgraded edit','600',6);",upgrade)
            print('PASS upgrade preserves users, requests, memberships and audit history; upgraded commands work',flush=True)
            db='micro_lending_midterm_test'
            # Add independently authenticated administrator; fictional seed passwords cannot log in.
            sql("CALL sp_create_user(5,'second_admin','Second Admin','second_admin',X'01','fixture-not-a-login');",db)
            second=int(sql("SELECT UserID FROM `User` WHERE LoginName='second_admin';",db).stdout.splitlines()[-1])
            sql(f"CALL sp_set_role(5,{second},'Administrator',1);",db)
            from admin_console import literal
            password='fictional integration password'
            # Exercise the real private provisioning command; no passwords in argv.
            import runpy
            for user in (5,second):
                with patch.dict(os.environ,{'MYSQL_BIN':str(setup_wrapper),'ENTITLEMENTS_DATABASE':db}),patch('getpass.getpass',return_value=password),patch.object(sys,'argv',['provision_admin.py',str(user)]):
                    runpy.run_path(str(ROOT/'app/provision_admin.py'),run_name='__main__')
            assert sql("SELECT COUNT(*) FROM AuditEvent WHERE EventType='PasswordProvisioned';",db).stdout.splitlines()[-1]=='2'
            first_login=sql('SELECT LoginName FROM `User` WHERE UserID=5;',db).stdout.splitlines()[-1]
            sql((ROOT/'database/entitlements_console_grants.sql').read_text().replace('micro_lending_midterm_demo',db),db)
            runtime_commands=[client,'--no-defaults','--protocol=TCP','--host=127.0.0.1',f'--port={port}','--user=console_operator']
            for denied in ['UPDATE `User` SET AccountStatus=AccountStatus;','SELECT * FROM AuditEvent;','CALL sp_lock_policy();','UPDATE RequestWorkflowTransition SET IsEnabled=0;',
                           "CALL sp_require_request_transition(5,NULL,'EditDraft',101,0,@r,@s,@e);"]:
                result=subprocess.run(runtime_commands+[db],input=denied,text=True,capture_output=True)
                assert result.returncode, 'Runtime privilege bypass'
            print('PASS runtime cannot write base users, read raw audit or execute internal lock helper',flush=True)
            result = subprocess.run(runtime_commands + [db], text=True, capture_output=True,
                                    input="CALL sp_daily_ods_metrics(5, '2026-09-12', '2026-09-12 12:00:00');")
            assert result.returncode and result.stdout == '' and 'ERROR 1370 (42000)' in result.stderr, result.stderr
            print('PASS console runtime denied EXECUTE on the private dashboard routine (1370 / 42000)', flush=True)
            wrapper=directory/'mysql-wrapper'
            wrapper.write_text('#!'+sys.executable+'\nimport os,sys\nos.execv('+repr(client)+','+repr(runtime_commands)+"+[x for x in sys.argv[1:] if not x.startswith(('--login-path=','--socket=','--protocol='))])\n")
            # commands[:7] includes --batch; XML option overrides batch formatting.
            wrapper.chmod(0o700)
            key = secrets.token_hex(32)
            sql(f"INSERT INTO DelegationSigner VALUES ('console_operator@localhost',UNHEX('{key}'));",db)
            with patch.dict(os.environ, {'MYSQL_BIN': str(wrapper), 'ENTITLEMENTS_DATABASE': db,
                           'MYSQL_UNIX_SOCKET': str(mysql_socket), 'LENDING_MYSQL_USER': 'console_operator',
                           'LENDING_DELEGATION_KEY_HEX': key}):
                telemetry=Telemetry(directory/'telemetry')
                server=make_server(0,telemetry=telemetry)
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                url='http://127.0.0.1:'+str(server.server_port)
                def browser():return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
                def http(opener,path,payload=None,csrf=None):
                    headers={'Content-Type':'application/json'}
                    if csrf:headers['X-CSRF-Token']=csrf
                    request=urllib.request.Request(url+path,data=json.dumps(payload).encode() if payload is not None else None,headers=headers)
                    try:
                        response=opener.open(request,timeout=15);return response.status,json.loads(response.read())
                    except urllib.error.HTTPError as error:return error.code,json.loads(error.read())
                try:
                    a,b,unknown=browser(),browser(),browser()
                    assert http(unknown,'/matrix')[0]==401
                    assert http(unknown,'/login',dict(login=first_login,password='wrong'))[0]==401
                    code,session_a=http(a,'/login',dict(login=first_login,password=password));assert code==200
                    code,session_b=http(b,'/login',dict(login='second_admin',password=password));assert code==200
                    ca,cb=session_a['csrf'],session_b['csrf']
                    assert session_a['user_id']!=session_b['user_id']
                    assert http(a,'/matrix')[0]==200 and http(b,'/matrix')[0]==200
                    status,rules=http(a,'/workflow')
                    assert status==200 and {row['ActionCode'] for row in rules} == {
                        'CreateDraft', 'EditDraft', 'SubmitRequest', 'CancelDraft', 'AssessPass', 'AssessFail',
                        'ApproveRequest', 'RejectRequest', 'CommitFunding', 'ActivateFunding',
                        'CancelRequest', 'ExpireFunding'}
                    rule=next(x for x in rules if x['ActionCode']=='EditDraft')
                    v=int(rule['RowVersion'])
                    body=dict(action='EditDraft',state='Draft',enabled=False,version=v)
                    assert http(unknown,'/workflow')[0]==401
                    assert http(a,'/workflow',body)[0]==403
                    assert http(a,'/workflow',body,ca)[0]==200
                    assert http(b,'/workflow',body,cb)[0]==409
                    assert http(a,'/workflow',dict(body,enabled=True,version=v+1),ca)[0]==200
                    with ThreadPoolExecutor(2) as pool:
                        attempts=list(pool.map(lambda x:http(x[0],'/workflow',dict(body,version=v+2),x[1]),[(a,ca),(b,cb)]))
                    assert sorted(x[0] for x in attempts)==[200,409],attempts
                    assert http(a,'/workflow',dict(body,enabled=True,version=v+3),ca)[0]==200
                    assert http(a,'/role',dict(code='NoCSRF'))[0]==403
                    def create(opener,csrf,role):
                        return http(opener,'/role',dict(code=role,category='Borrower',description='Concurrent test',active=True,version=None),csrf)
                    with ThreadPoolExecutor(2) as pool:
                        results=list(pool.map(lambda x:create(*x),[(a,ca,'ParallelA'),(b,cb,'ParallelB')]))
                    assert [r[0] for r in results]==[200,200],results
                    assert create(a,ca,'Conflict')[0]==200
                    def grant(args):
                        opener,csrf,permission=args
                        return http(opener,'/permission',dict(role='Conflict',permission=permission,scope='OWN',version=0),csrf)
                    with ThreadPoolExecutor(2) as pool:
                        results=list(pool.map(grant,[(a,ca,'request.cancel'),(b,cb,'request.read')]))
                    assert sorted(r[0] for r in results)==[200,409],results
                    events=sql("SELECT COUNT(DISTINCT ActorUserID) FROM AuditEvent WHERE EventType='RoleConfigured' AND SubjectKey IN('ParallelA','ParallelB');",db)
                    assert events.stdout.splitlines()[-1]=='2'
                    # Revocation is effective for an already signed-in administrator.
                    version=int(sql("SELECT RowVersion FROM `Role` WHERE RoleCode='Administrator';",db).stdout.splitlines()[-1])
                    assert http(b,'/permission',dict(role='Administrator',permission='role.assign',scope=None,version=version),cb)[0]==200
                    status,denied=http(a,'/membership',dict(user=7,role='Borrower',grant=True),ca)
                    assert status==403,(status,denied)
                    context=denied['error']['attempt_context_id']
                    assert sql("SELECT COUNT(*) FROM AuditEvent WHERE ContextID=UNHEX('"+context+"') AND Outcome='Denied';",db).stdout.splitlines()[-1]=='1'
                    assert http(b,'/permission',dict(role='Administrator',permission='role.assign',scope='ALL',version=version+1),cb)[0]==200
                    # A real failed MySQL connection produces fallback evidence and a local alert.
                    bad=directory/'unavailable-mysql'
                    bad.write_text('#!'+sys.executable+'\nimport os,sys\nos.execv('+repr(client)+','+repr([client,'--no-defaults','--protocol=TCP','--host=127.0.0.1','--port=1','--user=console_operator'])+"+[x for x in sys.argv[1:] if not x.startswith(('--login-path=','--socket=','--protocol='))])\n")
                    bad.chmod(0o700)
                    with patch.dict(os.environ, {'MYSQL_BIN': str(bad),
                                                'MYSQL_UNIX_SOCKET': str(directory/'unavailable.sock')}):
                        status,failure=http(a,'/matrix')
                        assert status==503,(status,failure)
                    assert (directory/'telemetry/audit-fallback.jsonl').exists()
                    assert 'audit_database_unavailable' in telemetry.snapshot()['active_alerts']
                    assert create(a,ca,'Recovery')[0]==200
                    assert not telemetry.audit_broken
                    assert http(a,'/monitoring')[0]==200
                    print('PASS real connection failure, local fallback alert, recovery write and protected monitoring',flush=True)
                    # PDF deliverables: inspect real metrics and a correlated HTTP/database trace.
                    exported=a.open(url+'/metrics').read().decode()
                    assert '# TYPE db_operations_total counter' in exported
                    assert '# TYPE db_client_duration_seconds histogram' in exported
                    assert '# TYPE db_connection_slots_in_use gauge' in exported
                    records=[json.loads(line) for line in (directory/'telemetry/operations.jsonl').read_text().splitlines()]
                    root_span=next(r for r in records if r['kind']=='request' and r.get('action')=='/matrix' and r.get('outcome')=='success')
                    status,trace=http(a,'/trace?context='+root_span['trace_id'])
                    assert status==200
                    assert any(s.get('component')=='mysql' and s.get('parent_span_id')==root_span['span_id'] for s in trace)
                    assert http(unknown,'/metrics')[0]==401 and http(unknown,'/trace?context='+root_span['trace_id'])[0]==401
                    sys.path.insert(0,str(ROOT/'tests/observability'))
                    from diagnose import run as diagnose
                    evidence=diagnose(telemetry)
                    evidence['mysql_version']=sql('SELECT VERSION();').stdout.splitlines()[-1]
                    report_path=os.environ.get('OBSERVABILITY_REPORT')
                    if report_path:
                        report_path=Path(report_path);report_path.parent.mkdir(parents=True,exist_ok=True)
                        report_path.write_text(json.dumps(evidence,indent=2)+'\n')
                    print('PASS PDF metrics, trace links and measured remediation: p50 %.2f -> %.2f ms; p95 %.2f -> %.2f ms' %
                          (evidence['before']['p50_ms'],evidence['after']['p50_ms'],evidence['before']['p95_ms'],evidence['after']['p95_ms']),flush=True)
                    # Two attempts to remove each other cannot remove both administrators.
                    with ThreadPoolExecutor(2) as pool:
                        results=list(pool.map(lambda x:http(x[0],'/membership',dict(user=x[2],role='Administrator',grant=False),x[1]),[(a,ca,second),(b,cb,5)]))
                    assert sorted(r[0] for r in results)==[200,403],results
                    assert sql("SELECT COUNT(*) FROM UserRole WHERE RoleCode='Administrator' AND ActiveMarker=1;",db).stdout.splitlines()[-1]=='1'
                    # Logout is session-local even if another account's role was revoked.
                    assert http(a,'/logout',{},ca)[0]==200
                    assert http(a,'/session')[0]==401
                    assert http(b,'/session')[0]==200
                    # Simulate audit persistence outage at the gateway boundary.
                    with patch.object(Database,'failure',side_effect=ActionError('DB_ERROR',503)):
                        assert http(unknown,'/matrix')[0]==401
                    assert (directory/'telemetry/audit-fallback.jsonl').exists()
                    assert 'audit_database_unavailable' in telemetry.snapshot()['active_alerts']
                    records=''.join(p.read_text() for p in (directory/'telemetry').glob('*.jsonl'))
                    assert password not in records and ca not in records and cb not in records
                    print('PASS two HTTP sessions, independent audit actors, concurrent edits, revocation, last-admin race, logout, denial deduplication, audit fallback and redaction',flush=True)
                finally:
                    server.shutdown();server.server_close();thread.join(timeout=5)
            print('ALL EXPANDED INTEGRATION CHECKS PASSED',flush=True)
        finally:
            process.terminate();process.wait(timeout=15)

if __name__=='__main__':main()
