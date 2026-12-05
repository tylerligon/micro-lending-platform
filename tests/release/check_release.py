"""Exercise the evaluator using scratch Git refs and a socket-only disposable MySQL server."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/reporting"))
from live_quarterly import server

ODS = "micro_lending_midterm_demo"
REPORT = "micro_lending_reporting"
EVAL = "build/evaluate_release.sh"
VALID = "database/05_validation/010_object_validation.sql"
GRANTS = "database/quarterly_grants.sql"
QUARTERLY_SOURCE = "database/02_programmability/013_quarterly_source.sql"
SECRET_MARKER = "SECRET_RELEASE_TEST_MARKER"
ACCOUNTS = ("console_operator", "quarterly_extract", "quarterly_publish",
            "quarterly_admin", "quarterly_auditor")
OVERLAY = (EVAL, "build/release_build.py", "build/release_registry.sql",
           QUARTERLY_SOURCE,
           "database/quarterly_reporting.sql", GRANTS, "reporting/load_quarterly.py",
           "reporting/requirements.txt")
FIXTURE_TABLES = {
    "User": "UserID", "UserRole": "UserRoleID", "BorrowerProfile": "UserID",
    "LoanRequest": "RequestID", "RequestEvaluation": "EvaluationID", "FundingCommitment": "CommitmentID",
    "Loan": "LoanID", "Installment": "LoanID,InstallmentNumber", "Repayment": "LoanID,RepaymentNumber",
    "RepaymentAllocation": "LoanID,RepaymentNumber,InstallmentNumber", "OversightNote": "NoteID",
    "OperationReceipt": "OperationID", "AuditEvent": "AuditEventID", "AuditChange": "AuditEventID,FieldName",
}
WORKFLOW_SQL = "database/migrations/030_request_workflow.sql"
TRACK_BASE = "8fb8b54e7c7ae80ee922c5e77c63d0cc2a3b3f0b"
V1 = "189ed0f"
V2 = "b00bbe1"
TEST_ENV = {**os.environ, "GIT_AUTHOR_DATE": "2026-12-01T15:00:00Z",
            "GIT_COMMITTER_DATE": "2026-12-01T15:00:00Z",
            "GIT_AUTHOR_NAME": "Scratch release test", "GIT_COMMITTER_NAME": "Scratch release test",
            "GIT_AUTHOR_EMAIL": "release-test@example.invalid",
            "GIT_COMMITTER_EMAIL": "release-test@example.invalid"}


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          text=True, env=TEST_ENV, check=True).stdout.strip()


def scratch_repo(directory):
    scratch = directory / "repo"
    git(ROOT, "clone", "--quiet", "--no-local", "--no-checkout", str(ROOT), str(scratch))
    baseline = TRACK_BASE
    git(scratch, "checkout", "--quiet", "--detach", baseline)
    for name in OVERLAY:
        destination = scratch / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, destination)
    # Keep the track-local fixture runnable after integration extends the shared manifest.
    manifest = scratch / "database/manifest.txt"
    anchor = "database/02_programmability/012_daily_ods_metrics.sql\n"
    contents = manifest.read_text()
    assert contents.count(anchor) == 1
    manifest.write_text(contents.replace(anchor, anchor + QUARTERLY_SOURCE + "\n"))
    git(scratch, "add", "--", *OVERLAY, "database/manifest.txt")
    git(scratch, "commit", "--quiet", "-m", "Track D scratch release snapshot")
    release = git(scratch, "rev-parse", "HEAD")
    git(scratch, "tag", "-a", "scratch-release", "-m", "Exact tag build test")
    git(scratch, "branch", "branch-only")
    print("Scratch committed base", baseline, flush=True)
    print("Scratch overlay paths:", *OVERLAY, "database/manifest.txt (quarterly entry)", flush=True)
    print("Scratch evaluator tag scratch-release", release, flush=True)
    return scratch, release


def tag_mutation(repo, base, tag, name, mutation):
    git(repo, "checkout", "--quiet", "--detach", base)
    path = repo / name
    if mutation is None:
        path.unlink()
    else:
        path.write_text(mutation(path.read_text()))
    git(repo, "add", "-u", "--", name)
    git(repo, "commit", "--quiet", "-m", tag)
    git(repo, "tag", tag)
    git(repo, "checkout", "--quiet", "--detach", base)


def test_build(directory, repo, release, sock):
    client = Path(os.environ.get("MYSQL_CLIENT_BIN") or shutil.which("mysql")).resolve()
    editor = client.with_name("mysql_config_editor")
    login_file = directory / "scratch-login.cnf"
    env = {**os.environ, "MYSQL_UNIX_SOCKET": str(sock), "MYSQL_LOGIN_PATH": "scratch-release",
           "MYSQL_TEST_LOGIN_FILE": str(login_file), "MYSQL_BIN": str(client), "PYTHON_BIN": sys.executable}
    subprocess.run([str(editor), "set", "--login-path=scratch-release", "--user=root",
                    f"--socket={sock}"], check=True, env=env)

    def sql(query, database=None):
        args = [str(client), "--no-defaults", "--login-path=scratch-release", "--protocol=SOCKET",
                f"--socket={sock}", "--batch", "--raw", "--binary-as-hex", "--skip-column-names"]
        if database:
            args.append(database)
        result = subprocess.run(args, input=query, capture_output=True, text=True, check=True, env=env)
        return result.stdout.rstrip("\n")

    def existing():
        return sql("SELECT SCHEMA_NAME FROM information_schema.SCHEMATA "
                   f"WHERE SCHEMA_NAME IN ('{ODS}','{REPORT}','build_admin') ORDER BY 1").splitlines()

    def release_accounts():
        return sql("SELECT User FROM mysql.user WHERE Host='localhost' AND User IN ('"
                   + "','".join(ACCOUNTS) + "') ORDER BY 1").splitlines()

    def reset():
        # These targets and accounts belong to this test's socket-only server.
        sql("".join(f"DROP DATABASE IF EXISTS {name};" for name in (ODS, REPORT, "build_admin")))
        names = ",".join(f"'{name}'@'localhost'" for name in ACCOUNTS)
        sql(f"DROP USER IF EXISTS {names};")

    def run(label, tag="scratch-release", failure=None, extra_env=None, sha=None):
        output = directory / label
        command = ["bash", str(repo / EVAL), tag, str(output)]
        if sha:
            command.append(sha)
        result = subprocess.run(command, capture_output=True, text=True, cwd=directory,
                                env={**env, **(extra_env or {})}, timeout=150)
        log = (output / "build.log").read_text()
        assert SECRET_MARKER not in (log + result.stdout + result.stderr)
        if failure:
            assert result.returncode and failure in log, result.stdout + result.stderr
            assert "BUILD PASSED" not in log
            print(f"PASS {label}: {next(line for line in log.splitlines() if failure in line)}", flush=True)
        else:
            assert result.returncode == 0, result.stdout + result.stderr
            assert "BUILD PASSED" in log
        return output

    seed_marker = "# database/04_seed/020_midterm_sample_data.sql"
    manifest = repo / "database/manifest.txt"
    probe = "database/04_seed/017_release_fixture_probe.sql"
    (repo / probe).write_text(
        "CREATE TEMPORARY TABLE seeded_before_probe (present INT CHECK (present=7));\n"
        "INSERT INTO seeded_before_probe SELECT COUNT(*) FROM `User`;\n")
    manifest.write_text(manifest.read_text().replace(seed_marker + "\n", "").replace(
        VALID, seed_marker + "\n" + probe + "\n" + VALID))
    git(repo, "add", "--", probe, "database/manifest.txt")
    git(repo, "commit", "--quiet", "-m", "Scratch inline fixture marker")
    git(repo, "tag", "scratch-inline-marker")
    git(repo, "checkout", "--quiet", "--detach", release)

    tag_mutation(repo, release, "scratch-missing-file", GRANTS, None)
    tag_mutation(repo, release, "scratch-bad-order", "database/manifest.txt",
                 lambda text: text.replace("database/00_create_database.sql\n", "", 1))
    tag_mutation(repo, release, "scratch-failed-sql", "database/02_programmability/010_views.sql",
                 lambda text: text + f"\nSELECT '{SECRET_MARKER}';\nTHIS_IS_NOT_SQL '{SECRET_MARKER}';\n")
    tag_mutation(repo, release, "scratch-failed-validation", VALID,
                 lambda text: text + f"\nSELECT 'FAIL: {SECRET_MARKER}';\n")
    seed = "database/04_seed/020_midterm_sample_data.sql"
    tag_mutation(repo, release, "scratch-drifted-fixture", seed,
                 lambda text: text.replace("100.00, '2026-09-01 00:00:00'),", "100.00, '2026-10-01 00:00:00'),", 1))

    for label, tag in (("missing-tag", "does-not-exist"), ("branch-is-not-a-tag", "branch-only"),
                       ("commit-is-not-a-tag", release)):
        run(label, tag=tag, failure=f"Exact tag {tag} is missing")
    run("expected-sha-mismatch", sha="0" * 40, failure="Expected commit does not match")
    run("missing-tagged-file", tag="scratch-missing-file", failure=f"Missing regular tagged file {GRANTS}")
    run("invalid-manifest-order", tag="scratch-bad-order", failure="Manifest must begin")
    run("missing-config", extra_env={"MYSQL_LOGIN_PATH": ""}, failure="Set an absolute MYSQL_UNIX_SOCKET")
    run("missing-python", extra_env={"PYTHON_BIN": "no-cs437-python"}, failure="Missing Python")
    run("missing-client", extra_env={"MYSQL_BIN": str(directory / "no-mysql")}, failure="Missing mysql client")
    with socket.socket(socket.AF_UNIX) as dead:
        # A socket pathname exists, but its owner never listens for MySQL.
        unreachable = directory / "unreachable.sock"
        dead.bind(str(unreachable))
        run("connection-failure", extra_env={"MYSQL_UNIX_SOCKET": str(unreachable)},
            failure="MySQL ERROR 2002")
    assert existing() == [] and release_accounts() == []

    for schema in (ODS, REPORT, "build_admin"):
        sql(f"CREATE DATABASE {schema}; CREATE TABLE {schema}.KeepMe (id INT);"
            f"INSERT INTO {schema}.KeepMe VALUES (137);")
        run(f"occupied-{schema}", failure="Existing target schema detected")
        assert existing() == [schema] and not release_accounts()
        assert sql(f"SELECT id FROM {schema}.KeepMe") == "137"
        reset()
    sql("CREATE USER 'quarterly_extract'@'localhost';")
    run("occupied-service-account", failure="Existing release service account detected")
    assert existing() == [] and release_accounts() == ["quarterly_extract"]
    reset()

    occupied = directory / "occupied-output"
    occupied.mkdir()
    marker = occupied / "warehouse.duckdb"
    marker.write_text("preserve this warehouse")
    result = subprocess.run(["bash", str(repo / EVAL), "scratch-release", str(occupied)],
                            capture_output=True, text=True, env=env)
    assert result.returncode and marker.read_text() == "preserve this warehouse"
    assert "Output must be a new directory" in result.stderr and existing() == []
    print("PASS occupied warehouse output preserved", flush=True)

    # Dirty and untracked files in the launcher checkout cannot fill in or modify tagged source.
    (repo / "database/schema.sql").write_text("THIS DIRTY SCHEMA MUST BE IGNORED;")
    (repo / "reporting/load_quarterly.py").write_text("raise RuntimeError('dirty loader must be ignored')")
    (repo / "database/working-only.sql").write_text("SELECT 'untracked';")
    output = run("valid", sha=release)
    record = json.loads((output / "build-record.json").read_text())
    register = json.loads((output / "source-register.json").read_text())
    assert record["outcome"] == "passed" and record["commit"] == release
    assert sorted(existing()) == sorted((ODS, REPORT, "build_admin"))
    assert release_accounts() == sorted(ACCOUNTS)
    assert sql("SELECT RequestedTag,ResolvedCommit,Outcome FROM build_admin.BuildRun") == f"scratch-release\t{release}\tpassed"
    assert len(record["steps"]) == int(sql("SELECT COUNT(*) FROM build_admin.BuildStep"))
    assert sql("SELECT COUNT(*) FROM build_admin.StoreVersion WHERE ReleaseCommit='" + release + "'") == "3"
    assert "database/working-only.sql" not in register["files"]
    schema = register["files"]["database/schema.sql"]
    assert schema["git_blob"] == git(repo, "rev-parse", release + ":database/schema.sql")
    assert schema["sha256"] != hashlib.sha256((repo / "database/schema.sql").read_bytes()).hexdigest()
    assert (output / "warehouse.duckdb").is_file()
    assert (output / "private-service-credentials.json").stat().st_mode & 0o777 == 0o600
    secrets = json.loads((output / "private-service-credentials.json").read_text()).values()
    for evidence in ("build.log", "source-register.json", "build-record.json"):
        text = (output / evidence).read_text()
        assert not any(password in text for password in secrets)
    print("PASS exact annotated scratch tag, dirty overlays ignored, scoped grants, three store stamps and complete SQL step log", flush=True)
    print("Version evidence:", json.dumps(record["versions"], sort_keys=True), flush=True)
    print("Validation evidence:", json.dumps(record["validation"], sort_keys=True), flush=True)
    run("repeat-on-built-server", failure="Existing target schema detected")
    assert sql(f"SELECT COUNT(*) FROM {ODS}.`User`") == "7"
    assert sql("SELECT COUNT(*) FROM build_admin.BuildRun") == "1"
    reset()

    output = run("inline-marker", tag="scratch-inline-marker")
    install = json.loads((output / "source-register.json").read_text())["ods_install"]
    assert install.index(seed) + 1 == install.index(probe)
    print("PASS inline fixture marker: seven users existed before the following install step", flush=True)
    reset()

    output = run("ddl-failure", tag="scratch-failed-sql", failure="MySQL ERROR 1064")
    assert sql("SELECT Outcome FROM build_admin.BuildRun") == "failed"
    assert sql("SELECT Outcome FROM build_admin.BuildStep ORDER BY StepNumber DESC LIMIT 1") == "failed"
    assert sql(f"SELECT COUNT(*) FROM {ODS}.Role") == "0"
    assert not (output / "warehouse.duckdb").exists() and REPORT not in existing()
    reset()

    output = run("validation-failure", tag="scratch-failed-validation", failure="Tagged SQL validation reported a failure")
    assert not (output / "warehouse.duckdb").exists()
    assert sql("SELECT COUNT(*) FROM build_admin.StoreVersion") == "0"
    assert sql("SELECT Outcome FROM build_admin.BuildRun") == "failed"
    reset()

    output = run("analytic-drift", tag="scratch-drifted-fixture", failure="Warehouse totals differ")
    assert (output / "warehouse.duckdb").is_file()
    assert sql("SELECT COUNT(*) FROM build_admin.StoreVersion") == "0"
    assert sql("SELECT Outcome FROM build_admin.BuildRun") == "failed"
    reset()
    return sql, env, client


def test_migration(directory, repo, sock, sql, env, client):
    # The supported ODS upgrade starts at the entitlement increment. Each valid
    # executable and SQL file below comes from its historical tag in this scratch repo.
    git(repo, "restore", "--", "database/schema.sql", "reporting/load_quarterly.py")
    git(repo, "tag", "scratch-ods-v1", V1)
    git(repo, "tag", "scratch-ods-v2", V2)
    tag_mutation(repo, V2, "scratch-ods-v2-partial-ddl", WORKFLOW_SQL,
                 lambda text: text.replace("DEALLOCATE PREPARE workflow_migration;",
                                           "DEALLOCATE PREPARE workflow_migration;\nINTENTIONAL_SYNTAX_ERROR;",
                                           1))
    baseline, upgraded, broken = ("scratch-ods-v1", "scratch-ods-v2", "scratch-ods-v2-partial-ddl")

    def export(tag):
        target = directory / tag
        target.mkdir()
        commit = git(repo, "rev-parse", f"refs/tags/{tag}^{{commit}}")
        archive = subprocess.check_output(["git", "-C", str(repo), "archive", commit])
        subprocess.run(["tar", "-xf", "-", "-C", str(target)], input=archive, check=True)
        return target, commit

    v1, v1_commit = export(baseline)
    v2, v2_commit = export(upgraded)
    fault, fault_commit = export(broken)
    for line in (v1 / "database/manifest.txt").read_text().splitlines():
        if not line.startswith("database/"):
            continue
        script = (v1 / line).read_text()
        if line == "database/00_create_database.sql":
            sql(script.replace("CREATE DATABASE micro_lending_dev", f"CREATE DATABASE {ODS}", 1))
        else:
            sql(script, ODS)
    sql((v1 / "database/04_seed/020_midterm_sample_data.sql").read_text(), ODS)

    business_data = "\n".join(f"SELECT * FROM `{table}` ORDER BY {keys};"
                              for table, keys in FIXTURE_TABLES.items())

    def object_stamp(database):
        tables = sql("SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                     "AND TABLE_TYPE='BASE TABLE' AND TABLE_NAME LIKE 'RequestWorkflow%';", database)
        body = sql("SELECT ROUTINE_DEFINITION FROM information_schema.ROUTINES "
                   "WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_create_loan_request';", database)
        assert body
        return int(tables), hashlib.sha256(body.encode()).hexdigest()

    def checks(database):
        return int(sql("SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS WHERE "
                       "CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME='AuditEvent' AND CONSTRAINT_TYPE='CHECK'",
                       database))

    def migrate(path, target):
        return subprocess.run(["bash", "build/upgrade_request_workflow.sh"], cwd=path,
                              env={**env, "MYSQL_DATABASE": target}, capture_output=True, text=True)

    before = sql(business_data, ODS)
    counts = {table: int(sql(f"SELECT COUNT(*) FROM `{table}`", ODS)) for table in FIXTURE_TABLES}
    assert counts["User"] == 7 and counts["AuditEvent"] == 61
    prior_objects = object_stamp(ODS)
    previous_checks = checks(ODS)
    assert prior_objects[0] == 0

    dumper = client.with_name("mysqldump")
    dump = subprocess.run([str(dumper), "--no-defaults", "--login-path=scratch-release",
                           "--protocol=SOCKET", f"--socket={sock}", "--routines", "--triggers",
                           "--no-tablespaces", "--set-gtid-purged=OFF", "--hex-blob", ODS],
                          env=env, capture_output=True, text=True, check=True).stdout

    def restore(target):
        sql(f"CREATE DATABASE {target} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;")
        sql(dump, target)
        assert sql(business_data, target) == before
        assert object_stamp(target) == prior_objects and checks(target) == previous_checks

    fault_target = "scratch_upgrade_failed"
    restore(fault_target)
    result = migrate(fault, fault_target)
    assert result.returncode and "ERROR 1064 (42000)" in result.stderr
    assert checks(fault_target) == previous_checks - 1
    assert object_stamp(fault_target) == prior_objects and sql(business_data, fault_target) == before

    for target in (ODS, "scratch_upgrade_restored"):
        if target != ODS:
            restore(target)
        result = migrate(v2, target)
        assert result.returncode == 0, result.stderr
        assert sql(business_data, target) == before and checks(target) == previous_checks
        current_objects = object_stamp(target)
        assert current_objects[0] == 3 and current_objects[1] != prior_objects[1]
        assert sql("SELECT COUNT(*) FROM RequestWorkflowTransition", target) == "4"
        sql("CALL sp_create_loan_request(1,'Release migration smoke','300',3);", target)
        assert sql("SELECT COUNT(*) FROM LoanRequest WHERE Purpose='Release migration smoke' "
                   "AND RequestState='Draft'", target) == "1"

    print(f"PASS ODS migration {baseline} {v1_commit} -> {upgraded} {v2_commit}", flush=True)
    print("Preserved ordered business and audit snapshots. Fixture counts:", json.dumps(counts, sort_keys=True), flush=True)
    print("ODS version evidence:", json.dumps({"migration_sql_sha256": hashlib.sha256(
        (v2 / WORKFLOW_SQL).read_bytes()).hexdigest(), "workflow_tables": [prior_objects[0], current_objects[0]],
        "create_request_definition_sha256": [prior_objects[1], current_objects[1]]}, sort_keys=True), flush=True)
    print(f"PASS partial migration {fault_commit}: 1064 after one committed CHECK drop; "
          "original records preserved; backup restored into a fresh schema and approved migration reapplied",
          flush=True)


def test_current(directory):
    scratch = directory / 'repo'
    git(ROOT, 'clone', '--quiet', '--no-local', str(ROOT), str(scratch))
    areas = ('app/', 'build/', 'database/', 'reporting/')
    tracked = git(ROOT, 'ls-files', '--cached', '--others', '--exclude-standard', '-z').split('\0')
    paths = sorted({name for name in tracked if name.startswith(areas)})
    for name in paths:
        target = scratch / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / name).is_file():
            shutil.copy2(ROOT / name, target)
        elif target.is_file():
            target.unlink()
    git(scratch, 'add', '-A', '--', *areas)
    if git(scratch, 'status', '--porcelain'):
        git(scratch, 'commit', '--quiet', '-m', 'Snapshot current runtime for disposable release check')
    tag = 'scratch-assessment-adjacent'
    git(scratch, 'tag', '-a', tag, '-m', 'Disposable evaluator verification')
    commit, tree = (git(scratch, 'rev-parse', ref) for ref in ('HEAD', 'HEAD^{tree}'))
    print(f'Current runtime snapshot commit={commit} tree={tree}', flush=True)
    output = directory / 'runtime-build'
    client = Path(os.environ['MYSQL_CLIENT_BIN']).resolve()
    with server(directory) as (sock, _):
        env = {**os.environ, 'MYSQL_UNIX_SOCKET': str(sock), 'MYSQL_LOGIN_PATH': 'scratch-current',
               'MYSQL_TEST_LOGIN_FILE': str(directory / 'current-login.cnf'), 'MYSQL_BIN': str(client),
               'PYTHON_BIN': sys.executable}
        subprocess.run([str(client.with_name('mysql_config_editor')), 'set', '--login-path=scratch-current',
                        '--user=root', f'--socket={sock}'], check=True, env=env)
        subprocess.run(['bash', str(scratch / EVAL), tag, str(output), commit], check=True, env=env, timeout=150)
        record = json.loads((output / 'build-record.json').read_text())
        register = json.loads((output / 'source-register.json').read_text())
        credentials = json.loads((output / 'private-service-credentials.json').read_text())
        assert record['outcome'] == 'passed' and record['commit'] == commit and record['tree'] == tree
        assert register['manifest'] == [line for line in (scratch / 'database/manifest.txt').read_text().splitlines()
                                        if line and not line.startswith('#')]
        expected_grants = {
            'console_operator': ('sp_list_repayment_loans', 'sp_read_repayment_form', 'sp_append_note', 'sp_read_notes'),
            'repayment_form_admin': ('sp_set_repayment_amount_format',),
            'identity_gateway': ('sp_delegation_begin', 'sp_delegation_end',
                                 'sp_delegated_post_repayment', 'sp_delegated_role_assets'),
            'identity_pruner': ('sp_prune_delegations',),
            'lending_gateway': ('sp_review_request', 'sp_commit_funding', 'sp_rq01_fundable',
                                'sp_rq06_monthly', 'sp_rq07_review_queue', 'sp_rq07_review_inputs',
                                'sp_evaluate_delinquency', 'sp_rq04_worklist', 'sp_rq05_delinquency',
                                'sp_delinquency_loan'),
            'lending_expirer': ('sp_expire_request',),
            'delinquency_worker': ('sp_evaluate_due_delinquency',),
            'ta_admin': ('sp_temporal_changes', 'sp_temporal_as_of'),
            'ta_auditor': ('sp_temporal_changes', 'sp_temporal_as_of'),
        }
        for name, required in expected_grants.items():
            with pymysql.connect(unix_socket=str(sock), user=name, password=credentials[name],
                                 database=ODS, autocommit=True) as conn, conn.cursor() as cursor:
                cursor.execute('SHOW GRANTS')
                grants = '\n'.join(row[0] for row in cursor.fetchall())
                assert all(procedure in grants for procedure in required), name
                for query in ('SELECT * FROM LoanHistory LIMIT 1', 'UPDATE Loan SET LoanState=LoanState WHERE 1=0'):
                    try:
                        cursor.execute(query)
                    except pymysql.MySQLError as error:
                        assert error.args[0] == 1142, (name, error.args[0])
                    else:
                        raise AssertionError(f'{name} unexpectedly has a raw table privilege')
        for filename in ('lending_grants.sql', 'repayment_form_grants.sql', 'delegated_identity_grants.sql',
                         'oversight_notes_grants.sql', 'operational_report_grants.sql',
                         'delinquency_grants.sql', 'delinquency_schedule.sql'):
            assert f'database/{filename}' in register['files']
        with pymysql.connect(unix_socket=str(sock), user='root', database=ODS) as conn, conn.cursor() as cursor:
            cursor.execute("SELECT DEFINER, TIME_ZONE, STATUS FROM information_schema.EVENTS "
                           "WHERE EVENT_SCHEMA=DATABASE() AND EVENT_NAME='ev_daily_delinquency'")
            assert cursor.fetchone() == ('delinquency_worker@localhost', '+00:00', 'ENABLED')
        for name in ('build.log', 'source-register.json', 'build-record.json'):
            assert all(password not in (output / name).read_text() for password in credentials.values())
        print('Current ODS census:', record['validation']['ods_census'])
        print('PASS current exact scratch snapshot, three stores, scoped new grants and denied direct access')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--current', action='store_true', help='verify a disposable snapshot of the current runtime')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="rel-", dir="/tmp") as tmp:
        directory = Path(tmp).resolve()
        if args.current:
            test_current(directory)
            return
        repo, release = scratch_repo(directory)
        with server(directory) as (sock, _):
            sql, env, client = test_build(directory, repo, release, sock)
            test_migration(directory, repo, sock, sql, env, client)
    print("ALL RELEASE CHECKS PASSED", flush=True)


if __name__ == "__main__":
    main()
