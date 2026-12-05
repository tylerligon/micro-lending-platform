"""Live MySQL 8 temporal acceptance checks. Always creates its own socket-only server."""
import argparse
import os
from pathlib import Path
import secrets
import select
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

sys.dont_write_bytecode = True
from generate import DB, ROOT, KEYS, FIELDS, outputs

UPGRADE = "micro_lending_midterm_test"
CLEAN = "micro_lending_midterm_demo"
FIXTURE = DB / "04_seed/020_midterm_sample_data.sql"
FRAGMENTS = [DB / "02_programmability" / f for f in (
    "050_temporal_capture.sql", "051_temporal_attributes.sql", "052_temporal_reads.sql")]
BASELINE = DB / "migrations/050_temporal_baseline.sql"
MANIFEST = DB / "manifest.txt"


def equal(actual, expected):
    if actual != expected:
        raise AssertionError(f"Expected {expected!r}, got {actual!r}")


class Server:
    def __init__(self, home, path, port):
        self.home, self.path = home, path
        self.socket = str(path / "db.sock")
        self.args = [str(home / "bin/mysqld"), "--no-defaults", f"--basedir={home}",
                     f"--datadir={path}/data", f"--log-error={path}/mysql.log"]
        self.flags = [f"--socket={self.socket}", "--skip-networking", f"--port={port}",
                      "--mysqlx=OFF", f"--pid-file={path}/mysql.pid"]
        self.users = {}
        self.process = None

    def start(self):
        self.process = subprocess.Popen(self.args + self.flags)
        for _ in range(200):
            if self.process.poll() is not None:
                raise RuntimeError((self.path / "mysql.log").read_text()[-2400:])
            if Path(self.socket).exists():
                result = self.client("SELECT 1", database=None)
                if result.returncode == 0:
                    return
            time.sleep(.05)
        raise RuntimeError("Private MySQL startup timed out")

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(30)

    def connection(self, user="root", database=UPGRADE):
        args = [str(self.home/"bin/mysql"), "--no-defaults", "--protocol=SOCKET",
                f"--socket={self.socket}", f"--user={user}", "--batch",
                "--skip-column-names", "--default-character-set=utf8mb4", "--binary-as-hex"]
        if database:
            args.append(database)
        env = {k: v for k, v in os.environ.items() if not k.startswith("MYSQL")}
        if user in self.users:
            env["MYSQL_PWD"] = self.users[user]
        return args, env

    def client(self, sql, user="root", database=UPGRADE):
        args, env = self.connection(user, database)
        return subprocess.run(args, input=sql, capture_output=True, text=True, env=env, timeout=90)

    def sql(self, sql, user="root", database=UPGRADE, error=None):
        result = self.client(sql, user, database)
        if error:
            if result.returncode == 0 or error not in result.stderr:
                raise AssertionError(f"Expected {error}, got {result.returncode}: {result.stderr}")
            return
        if result.returncode:
            raise RuntimeError(result.stderr)
        return result.stdout.rstrip("\n")

    def install(self, database, upgrade):
        self.sql(f"CREATE DATABASE {database} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci", database=None)
        # Place the populated seed before the immutable guards, then stop at cutover
        # so the test can inject schema drift before installing the baseline.
        for line in MANIFEST.read_text().splitlines():
            path = ROOT / line.strip()
            if path == FRAGMENTS[0]:
                break
            if line == f"# {FIXTURE.relative_to(ROOT)}" and upgrade:
                self.sql(FIXTURE.read_text(), database=database)
            elif line.startswith("database/") and path.name != "00_create_database.sql":
                self.sql(path.read_text(), database=database)
        return [self.sql(f"SELECT * FROM {t} ORDER BY 1,2", database=database)
                for t in ["AuditEvent","AuditChange",*KEYS]] if upgrade else []

    def login(self, name):
        self.users[name] = secrets.token_hex(24)
        self.sql(f"CREATE USER '{name}'@'localhost' IDENTIFIED BY '{self.users[name]}'")

    def grant_test_caller(self, name, actor):
        if actor:
            self.sql(f"INSERT INTO TemporalReaderBinding VALUES ('{name}@localhost',{actor})")
        for proc in ("sp_temporal_as_of", "sp_temporal_changes"):
            self.sql(f"GRANT EXECUTE ON PROCEDURE {UPGRADE}.{proc} TO '{name}'@'localhost'")


def migration(s):
    for upgrade, database in [(True, UPGRADE), (False, CLEAN)]:
        before = s.install(database, upgrade)
        def q(sql, **kwargs):
            return s.sql(sql, database=database, **kwargs)
        for fragment in FRAGMENTS:
            q(fragment.read_text())
        if upgrade:
            q("UPDATE BorrowerProfile SET RowVersion=RowVersion+1 WHERE UserID=1", error="baseline required")
            q("ALTER TABLE BorrowerProfile ADD COLUMN TestNewField TEXT NULL")
            q(BASELINE.read_text(), error="Source and temporal mirror columns differ")
            equal(q("SELECT COUNT(*) FROM TemporalCoverage"), "0")
            q("ALTER TABLE BorrowerProfile DROP COLUMN TestNewField")
            print("PASS schema drift: added unreviewed source column refuses cutover and leaves coverage empty.")
        q(BASELINE.read_text())
        q(BASELINE.read_text(), error="Duplicate entry")
        if upgrade:
            after = [q(f"SELECT * FROM {t} ORDER BY 1,2") for t in ["AuditEvent","AuditChange",*KEYS]]
            equal(after, before)
        else:
            q(FIXTURE.read_text())
        entries = MANIFEST.read_text().splitlines()
        for line in entries[entries.index(str(BASELINE.relative_to(ROOT))) + 1:]:
            if line.startswith("database/"):
                q((ROOT / line).read_text())
        counts = []
        for table, key in KEYS.items():
            history = table+"History"
            mismatch = q(f"""SELECT COUNT(*) FROM information_schema.columns c
                 LEFT JOIN information_schema.columns h ON h.table_schema=c.table_schema
                    AND h.table_name='{history}' AND h.column_name=c.column_name
                 WHERE c.table_schema=DATABASE() AND c.table_name='{table}'
                   AND (h.column_name IS NULL OR c.column_type<>h.column_type
                     OR c.is_nullable<>h.is_nullable OR NOT(c.collation_name<=>h.collation_name)
                     OR c.generation_expression<>h.generation_expression)""")
            equal(mismatch, "0")
            cols = FIELDS[table].split()
            equal(q(f"SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name='{table}'"),
                  str(len(cols)))
            equal(q(f"SELECT COUNT(*) FROM {history}"), q(f"SELECT COUNT(*) FROM {table}"))
            predicates = " AND ".join(f"BINARY s.{n}<=>BINARY h.{n}" for n in cols)
            joined = q(f"SELECT COUNT(*) FROM {table} s JOIN {history} h USING ({','.join(key.split())}) WHERE {predicates}")
            equal(joined, q(f"SELECT COUNT(*) FROM {table}"))
            op = "BASELINE" if upgrade else "INSERT"
            equal(q(f"SELECT COUNT(*) FROM {history} WHERE HistoryOp<>'{op}' OR PriorHistoryID IS NOT NULL OR ValidTo IS NOT NULL"), "0")
            if upgrade:
                equal(q(f"SELECT COUNT(*) FROM {history} WHERE ValidFrom<>(SELECT CoverageStart FROM TemporalCoverage)"), "0")
            counts.append(joined)
        print(f"PASS {'populated upgrade' if upgrade else 'empty install then fixture'}: {'/'.join(counts)} typed "
              f"{op} rows, all {sum(len(v.split()) for v in FIELDS.values())} columns and generated values match; repeat cutover refused.")


def reads(s):
    for name, actor in [("ta_admin",5),("ta_auditor",6),("ta_borrower",1),("ta_unbound",None)]:
        s.login(name)
        if name in ("ta_borrower","ta_unbound"):
            s.grant_test_caller(name, actor)
    s.sql((DB / "temporal_reader_grants.sql").read_text())
    changes = "CALL sp_temporal_changes(105,'LoanRequest','105',NULL,NULL,NULL,NULL)"
    asof = "CALL sp_temporal_as_of(105,'LoanRequest','105',fn_temporal_utc())"
    # Readers have no helper grants, so supply a UTC literal as an ordinary caller would.
    now = s.sql("SELECT UTC_TIMESTAMP(6)")
    asof = asof.replace("fn_temporal_utc()",f"'{now}'")
    for name, mask in [("ta_admin",False),("ta_auditor",True)]:
        for call in (asof, changes):
            rows = s.sql(call,user=name).splitlines()
            row = next(r.split("\t") for r in rows if "\tTerminalReason\t" in r)
            equal(row[-1], "NULL" if mask else "Fictional draft no longer needed.")
        for statement in ["SELECT * FROM v_temporal_changes","SELECT * FROM v_temporal_fields",
                          "SELECT * FROM TemporalReaderBinding","SELECT * FROM AuditEvent",
                          "SELECT * FROM AuditChange","SELECT * FROM LoanRequestHistory",
                          "UPDATE LoanRequestHistory SET ValidTo=NULL WHERE ValidTo IS NOT NULL",
                          "DELETE FROM LoanRequestHistory","UPDATE TemporalReaderBinding SET UserID=5",
                          "UPDATE LoanRequest SET Purpose='denied'", "CALL sp_temporal_baseline()"]:
            s.sql(statement, user=name,error="denied")
    for name in ("ta_borrower","ta_unbound"):
        s.sql("SET @ml_context=UUID_TO_BIN(UUID()), @actor=5;"+changes, user=name,error="permission denied")
        s.sql(asof, user=name,error="permission denied")
    s.sql("DELETE FROM RolePermission WHERE RoleCode='Auditor' AND PermissionCode='loan.read'")
    s.sql(changes,user="ta_auditor",error="permission denied")
    s.sql("INSERT INTO RolePermission VALUES ('Auditor','loan.read','ALL')")
    s.sql("UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=6")
    s.sql(asof, user="ta_auditor", error="permission denied")
    s.sql("UPDATE `User` SET AccountStatus='Active' WHERE UserID=6")
    s.sql("CALL sp_temporal_as_of(105,NULL,NULL,'2001-01-01')",user="ta_admin",error="coverage")
    root = s.sql(f"CALL sp_temporal_as_of(101,NULL,NULL,'{now}')", user="ta_auditor")
    equal({line.split("\t")[1] for line in root.splitlines()}, set(KEYS))
    equal({line.split("\t")[0] for line in root.splitlines()}, {"101"})
    for row in root.splitlines():
        if row.split("\t")[-2].endswith("Cipher"):
            equal(row.split("\t")[-1],"NULL")
    profiles = s.sql(f"CALL sp_temporal_as_of(NULL,'BorrowerProfile','1','{now}')",user="ta_admin")
    equal(len(profiles.splitlines()),5)
    equal({r.split("\t")[0] for r in profiles.splitlines()},{"NULL"})
    profile_changes=s.sql("CALL sp_temporal_changes(NULL,'BorrowerProfile','1',NULL,NULL,NULL,NULL)",user="ta_admin")
    equal(len(profile_changes.splitlines()),5)
    print("PASS scoped reads: all eight tables under request 101; Administrator/Auditor projections, pre-coverage error, raw read/write, helper, revoked, borrower and unbound denials.")


def uncommitted(s):
    # Keep a real transaction open while a second connection reads its target.
    args, env = s.connection()
    writer = subprocess.Popen(args + ["--unbuffered"], env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        writer.stdin.write("START TRANSACTION; UPDATE FundingCommitment SET CommitmentState='Released', "
                           "ReleasedAt=UTC_TIMESTAMP(6) "
                           "WHERE CommitmentID=205; SELECT CONNECTION_ID();\n")
        writer.stdin.flush()
        if not select.select([writer.stdout], [], [], 10)[0]:
            raise TimeoutError("Private writer did not acquire the fixture row")
        session_line = writer.stdout.readline()
        if not session_line:
            raise RuntimeError(f"Private writer stopped before its barrier: {writer.stderr.read()}")
        session = int(session_line)
        now = s.sql("SELECT UTC_TIMESTAMP(6)")
        visible = s.sql(f"CALL sp_temporal_as_of(103,'FundingCommitment','205','{now}')",user="ta_auditor")
        equal(next(r.split("\t")[-1] for r in visible.splitlines() if "\tCommitmentState\t" in r), "Pending")
        s.sql(f"KILL CONNECTION {session}")
    finally:
        writer.stdin.close()
        writer.wait(10)
    equal(s.sql("SELECT COUNT(*),MAX(CommitmentState) FROM FundingCommitmentHistory WHERE CommitmentID=205"), "1\tPending")
    equal(s.sql("SELECT CommitmentState,ReleasedAt FROM FundingCommitment WHERE CommitmentID=205"), "Pending\tNULL")
    s.sql("UPDATE FundingCommitment SET CommitmentID=8205 WHERE CommitmentID=205", error="Immutable commitment")
    # Privileged fixture correction of an allowed source key.
    s.sql("""INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
             VALUES (8,'fixture8','Fixture 8','fixture8',X'01','fixture'),
                    (9,'fixture9','Fixture 9','fixture9',X'01','fixture');
             INSERT INTO UserRole(UserID,RoleCode) VALUES (8,'Borrower'),(9,'Borrower');
             INSERT INTO BorrowerProfile(UserID,MonthlyIncomeCipher,ExternalObligationsCipher) VALUES(8,X'01',X'02');
             UPDATE BorrowerProfile SET UserID=9 WHERE UserID=8;""")
    equal(s.sql("""SELECT COUNT(*) FROM BorrowerProfileHistory d JOIN BorrowerProfileHistory i
                ON i.ValidFrom=d.ValidFrom AND i.CorrelationID=d.CorrelationID WHERE d.UserID=8
                AND d.HistoryOp='DELETE' AND i.UserID=9 AND i.HistoryOp='INSERT'"""),"1")
    print("PASS open writer invisible to separate Auditor; killed connection restores both tables; permitted key move closes and opens at one instant.")


def changes_and_attempts(s):
    ctx = uuid4().hex
    s.sql(f"SET @ml_context=UNHEX('{ctx}'); CALL sp_save_profile(1,0,'900','200',X'0311',X'01')")
    equal(s.sql("SELECT COUNT(*) FROM BorrowerProfileHistory h JOIN AuditEvent a ON h.CorrelationID=a.ContextID "
                f"WHERE h.CorrelationID=UNHEX('{ctx}') AND a.EventType='ProfileSaved' AND h.TechnicalAccount=USER() AND h.VerifiedUserID IS NULL"), "1")
    rows=s.sql("CALL sp_temporal_changes(101,'BorrowerProfile','1',NULL,NULL,NULL,NULL)",user="ta_auditor")
    equal([r.split("\t")[-3:] for r in rows.splitlines() if "\tUPDATE\t" in r and "Cipher" in r],
          [["MonthlyIncomeCipher","NULL","NULL"]])
    s.sql("CALL sp_create_loan_request(4,'Audit case','300',3)")
    key=int(s.sql("SELECT MAX(RequestID) FROM LoanRequest"))
    s.sql(f"CALL sp_update_loan_request(4,{key},0,'AUDIT CASE','300',3)")
    rows=s.sql(f"CALL sp_temporal_changes({key},NULL,NULL,NULL,NULL,NULL,NULL)",user="ta_admin")
    assert any(r.endswith("Purpose\tAudit case\tAUDIT CASE") for r in rows.splitlines())
    s.sql(f"CALL sp_prepare_submission(4,{key},1); CALL sp_submit_request(4,{key},@ml_submit_context,'900','200',X'01',X'02',X'03')")
    equal(s.sql(f"""SELECT COUNT(*) FROM RequestEvaluationHistory e JOIN LoanRequestHistory r
          ON r.CorrelationID=e.ContextID AND e.CorrelationID=e.ContextID
          JOIN AuditEvent a ON a.ContextID=r.CorrelationID WHERE r.RequestID={key}
          AND a.EventType='RequestSubmitted' AND e.HistoryOp='INSERT'"""),"1")

    ctx=uuid4().hex
    s.sql(f"""SET @ml_context=UNHEX('{ctx}'); START TRANSACTION;
              UPDATE LoanRequest SET TerminalReason='reviewed' WHERE RequestID=101;
              UPDATE LoanRequest SET TerminalReason=NULL WHERE RequestID=101; COMMIT""")
    boundaries=s.sql(f"SELECT ValidFrom FROM LoanRequestHistory WHERE CorrelationID=UNHEX('{ctx}') ORDER BY HistoryID").splitlines()
    a,b=boundaries
    assert a<b
    def detail(t):
        rows=s.sql(f"CALL sp_temporal_as_of(101,'LoanRequest','101','{t}')",user="ta_admin")
        return next(r.split("\t")[-1] for r in rows.splitlines() if "\tTerminalReason\t" in r)
    equal(detail(a),"reviewed")
    equal(detail(b),"NULL")
    def window(start,end,actor):
        return s.sql(f"CALL sp_temporal_changes(101,'LoanRequest','101','{start}',{end},'{actor}',NULL)",user="ta_admin")
    equal(window(a,f"'{b}'","root@localhost").split("\t")[-3:],["TerminalReason","NULL","reviewed"])
    equal(window(b,"NULL","root@localhost").split("\t")[-3:],["TerminalReason","reviewed","NULL"])
    equal(window(b,"NULL","nobody@localhost"),"")
    print("PASS live profile/draft/submit: ciphertext-only diff masked, case-only purpose retained, request+evaluation+event share correlation; NULL -> reviewed -> NULL across exact half-open windows.")

    s.sql("UPDATE LoanRequestHistory SET ValidTo=NULL WHERE RequestID=101 AND ValidTo IS NOT NULL",
          user="ta_admin", error="denied")
    equal(s.sql("SET time_zone='-05:00', timestamp=3600; SELECT YEAR(fn_temporal_utc())>2020, @@session.time_zone"),
          "1\t-05:00")
    # Force the capture clock behind the real predecessor in the disposable schema. Two writes
    # must clamp to the same boundary, keep their order, and return the last as-of.
    original_clock = FRAGMENTS[0].read_text().split("DELIMITER //", 1)[1].split("END //", 1)[0] + "END //"
    s.sql("DROP FUNCTION fn_temporal_utc; CREATE FUNCTION fn_temporal_utc() RETURNS DATETIME(6) "
          "DETERMINISTIC RETURN CAST('2000-01-01' AS DATETIME(6))")
    s.sql("START TRANSACTION; UPDATE LoanRequest SET TerminalReason='one' WHERE RequestID=101;"
          "UPDATE LoanRequest SET TerminalReason='two' WHERE RequestID=101; COMMIT")
    equal(detail(b),"two")
    equal(s.sql(f"SELECT COUNT(*) FROM LoanRequestHistory WHERE RequestID=101 AND ValidFrom=ValidTo AND ValidFrom='{b}'"),"2")
    equal([row.split("\t")[-1] for row in window(b,"NULL","root@localhost").splitlines()],["NULL","one","two"])
    s.sql("DROP FUNCTION fn_temporal_utc;\nDELIMITER //\n" + original_clock + "\nDELIMITER ;")
    print("PASS induced clock tie: zero-width intermediate versions retained; latest version wins at shared boundary.")

    # Deleting and reusing a permitted profile key must not compare a new insert
    # to the last deleted payload. Test-only DML, no application mutation grants.
    s.sql("DELETE FROM BorrowerProfile WHERE UserID=7")
    at=s.sql("SELECT MAX(ValidFrom) FROM BorrowerProfileHistory WHERE UserID=7")
    equal(s.sql(f"CALL sp_temporal_as_of(NULL,'BorrowerProfile','7','{at}')",user="ta_admin"),"")
    s.sql("CALL sp_save_profile(7,NULL,'500','100',X'AB',X'CD')")
    equal(s.sql("SELECT GROUP_CONCAT(HistoryOp ORDER BY HistoryID) FROM BorrowerProfileHistory WHERE UserID=7"),"BASELINE,DELETE,INSERT")

    before=s.sql("SELECT COUNT(*) FROM BorrowerProfileHistory")
    ctx=uuid4().hex
    s.sql(f"SET @ml_context=UNHEX('{ctx}'); START TRANSACTION; UPDATE BorrowerProfile SET RowVersion=99 WHERE UserID=1; ROLLBACK")
    equal(s.sql("SELECT COUNT(*) FROM BorrowerProfileHistory"),before)
    equal(s.sql("SELECT RowVersion FROM BorrowerProfile WHERE UserID=1"),"1")
    # Fail the physical history insert after the previous version has been closed.
    s.sql("CREATE TRIGGER test_temporal_failure BEFORE INSERT ON BorrowerProfileHistory FOR EACH ROW "
          "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Injected audit capture failure'")
    s.sql(f"SET @ml_context=UNHEX('{ctx}'); CALL sp_save_profile(1,1,'900','200',X'09',X'01')",error="Injected audit capture failure")
    s.sql("DROP TRIGGER test_temporal_failure")
    equal(s.sql("SELECT COUNT(*) FROM BorrowerProfileHistory"),before)
    equal(s.sql("SELECT RowVersion FROM BorrowerProfileHistory WHERE UserID=1 AND OpenMarker=1"),"1")
    equal(s.sql("SELECT RowVersion FROM BorrowerProfile WHERE UserID=1"),"1")
    equal(s.sql(f"SELECT COUNT(*) FROM BorrowerProfileHistory WHERE CorrelationID=UNHEX('{ctx}')"),"0")
    denied=uuid4().hex
    s.sql(f"SET @ml_context=UNHEX('{denied}'); CALL sp_update_loan_request(1,{key},2,'no','300',3)",error="Permission denied")
    s.stop()
    s.start()
    for token, outcome in [(ctx,"Failed"),(denied,"Denied")]:
        equal(s.sql(f"SELECT Outcome FROM AuditEvent WHERE ContextID=UNHEX('{token}')"),outcome)
        equal(s.sql(f"SELECT COUNT(*) FROM LoanRequestHistory WHERE CorrelationID=UNHEX('{token}')"),"0")
    print("PASS delete/reinsert, explicit rollback and required-capture failure: source/open predecessor preserved; separate Failed and Denied attempts survive actual mysqld restart.")


def repayment_check(s):
    # No caller context. The posting command must propagate its generated ID.
    s.sql("CALL sp_post_repayment(1,'Borrower',502,'200','temporal-final')")
    ctx=s.sql("""SELECT HEX(a.ContextID) FROM AuditEvent a JOIN OperationReceipt o USING(OperationID)
                 WHERE o.OperationReference='temporal-final' AND a.EventType='RepaymentPosted'""")
    def counts():
        return [s.sql(f"SELECT COUNT(*) FROM {name} WHERE {col}=UNHEX('{ctx}')")
                for name,col in [("RepaymentHistory","CorrelationID"),("RepaymentAllocationHistory","CorrelationID"),
                                 ("LoanHistory","CorrelationID"),("AuditEvent","ContextID")]]
    equal(counts(),["1","1","1","2"])
    equal(s.sql(f"SELECT LoanState FROM LoanHistory WHERE CorrelationID=UNHEX('{ctx}')"),"Repaid")
    s.sql("CALL sp_post_repayment(1,'Borrower',502,'200','temporal-final')")
    equal(counts(),["1","1","1","2"])
    equal(s.sql("SELECT COUNT(*) FROM QuarterlyChange WHERE loan_id=502 AND repayment_number=3"),"1")
    print("PASS actual sp_post_repayment for $200 final settlement: 1 payment, 1 allocation and 1 Repaid history; 1 completion + 1 posting audit + 1 quarterly journal insert; exact replay unchanged.")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mysql-home",required=True,type=Path)
    parser.add_argument("--port",type=int,default=23437)
    parser.add_argument("--with-repayment",action="store_true")
    args=parser.parse_args()
    if not __debug__:
        raise RuntimeError("Run without Python -O so assertions execute")
    for path, expected in outputs().items():
        equal(path.read_text(),expected)
    with tempfile.TemporaryDirectory(prefix="cs437-temporal-",dir="/tmp") as private:
        s=Server(args.mysql_home,Path(private),args.port)
        try:
            subprocess.run(s.args+["--initialize-insecure"], check=True)
            s.start()
            print("Private socket-only MySQL",s.sql("SELECT VERSION()",database=None),flush=True)
            migration(s)
            reads(s)
            uncommitted(s)
            changes_and_attempts(s)
            if args.with_repayment:
                repayment_check(s)
        finally:
            s.stop()


if __name__ == "__main__":
    main()
