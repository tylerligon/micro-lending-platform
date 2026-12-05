"""Verify stored-domain migration on a seeded MySQL ODS and test publication under concurrent reads."""
from contextlib import closing
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/reporting'))
from live_quarterly import connect, rows, server

DB = 'micro_lending_midterm_test'
PREDECESSOR = 'd376817a04dee11aaa06def15f4791ad4ccff7d7'
USER_INSERT = """INSERT INTO `User`(LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash,AccountStatus)
                 VALUES (%s,'Domain test',%s,X'01','test',%s)"""
AUDIT_INSERT = """INSERT INTO AuditEvent(EventType,Outcome,TechnicalAccount,SubjectType,SubjectKey,ContextID,ReasonCode)
                  VALUES ('AttemptRejected',%s,USER(),'Attempt','test',UUID_TO_BIN(UUID()),%s)"""


def rejected(conn, query, params=(), *, number=1644, contains=''):
    try:
        rows(conn, query, params)
    except pymysql.MySQLError as exc:
        assert exc.args[0] == number and contains in exc.args[1], (query, exc.args)
    else:
        raise AssertionError(f'Accepted unexpected write: {query}')


def verify(conn, sock):
    assert rows(conn, """SELECT COUNT(*) FROM IndicatorValue
                          WHERE IndicatorCode IN ('AccountStatus','AuditOutcome')""") == ((7,),)
    assert rows(conn, """SELECT COUNT(*) FROM information_schema.CHECK_CONSTRAINTS
                          WHERE CONSTRAINT_SCHEMA=DATABASE() AND CONSTRAINT_NAME='chk_audit_failure_reason'""") == ((1,),)
    for value in ('', 'ThirteenChars'):
        rejected(conn, "INSERT INTO IndicatorValue VALUES ('AuditOutcome',%s,'Invalid width',95,1)", (value,), number=3819)
    for bad in ('active', 'Active ', 'Missing'):
        rejected(conn, USER_INSERT, (bad, bad, bad))
    for bad in ('denied', 'Denied ', 'Missing'):
        rejected(conn, AUDIT_INSERT, (bad, 'INVALID_INPUT'))

    rows(conn, "INSERT INTO IndicatorValue VALUES ('AccountStatus','ACTIVE','Example status',100,1)")
    rows(conn, USER_INSERT, ('extra-domain', 'extra-domain', 'ACTIVE'))
    who = rows(conn, "SELECT UserID FROM `User` WHERE LoginName='extra-domain'")[0][0]
    rows(conn, "INSERT INTO UserRole (UserID,RoleCode,GrantedByUserID) VALUES (%s,'Borrower',5)", (who,))
    rejected(conn, "CALL sp_require_role(%s,'Borrower',TRUE)", (who,))
    rejected(conn, "CALL sp_require_permission(%s,NULL,'profile.edit',NULL,@selected)", (who,))
    rejected(conn, "CALL sp_set_role(5,%s,'Lender',TRUE)", (who,), contains='eligible for a role grant')
    rejected(conn, "UPDATE `User` SET AccountStatus='ACTIVE' WHERE UserID=7", contains='transition')
    rejected(conn, "CALL sp_set_account_status(5,7,4,'ACTIVE','Example')", contains='transition')
    rows(conn, "UPDATE IndicatorValue SET IsActive=0 WHERE IndicatorCode='AccountStatus' AND ValueCode='Active'")
    rows(conn, "UPDATE `User` SET DisplayName='Retained user' WHERE UserID=1")
    rejected(conn, USER_INSERT, ('new-default', 'new-default', 'Active'))
    rows(conn, "CALL sp_set_account_status(5,7,4,'Restricted','Domain test')")
    successes = rows(conn, "SELECT COUNT(*) FROM AuditEvent WHERE EventType='AccountStatusChanged' AND Outcome='Success'")
    rejected(conn, "CALL sp_set_account_status(5,7,5,'Active','Retired option')", contains='option unavailable')
    assert rows(conn, "SELECT AccountStatus,RowVersion FROM `User` WHERE UserID=7") == (('Restricted',5),)
    assert rows(conn, "SELECT COUNT(*) FROM AuditEvent WHERE EventType='AccountStatusChanged' AND Outcome='Success'") == successes
    rejected(conn, "UPDATE `User` SET AccountStatus='Active' WHERE UserID=7", contains='unavailable')
    rows(conn, "UPDATE `User` SET AccountStatus='Inactive' WHERE UserID=7")
    rejected(conn, "UPDATE `User` SET AccountStatus='Restricted' WHERE UserID=7", contains='transition')
    rows(conn, "INSERT INTO IndicatorValue VALUES ('AuditOutcome','Deferred','Deferred',50,1)")
    rejected(conn, AUDIT_INSERT, ('Deferred', None), number=3819)
    rows(conn, AUDIT_INSERT, ('Deferred', 'INVALID_INPUT'))
    rows(conn, "UPDATE IndicatorValue SET IsActive=0 WHERE IndicatorCode='AuditOutcome' AND ValueCode='Deferred'")
    rows(conn, "UPDATE AuditEvent SET SubjectKey=SubjectKey WHERE Outcome='Deferred'")
    rejected(conn, AUDIT_INSERT, ('Deferred', 'INVALID_INPUT'))
    rejected(conn, "UPDATE AuditEvent SET Outcome='Deferred' WHERE AuditEventID=801")
    rejected(conn, "DELETE FROM IndicatorValue WHERE IndicatorCode='AuditOutcome' AND ValueCode='Deferred'")
    rejected(conn, "UPDATE IndicatorValue SET ValueCode='Hold' WHERE IndicatorCode='AuditOutcome' AND ValueCode='Deferred'")

    # A writer with an older consistent snapshot must observe a committed retirement.
    with closing(connect(sock, db=DB)) as writer:
        rows(writer, "SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        rows(writer, "START TRANSACTION WITH CONSISTENT SNAPSHOT")
        assert rows(writer, "SELECT IsActive FROM IndicatorValue WHERE IndicatorCode='AuditOutcome' AND ValueCode='Failed'") == ((1,),)
        rows(conn, "UPDATE IndicatorValue SET IsActive=0 WHERE IndicatorCode='AuditOutcome' AND ValueCode='Failed'")
        rejected(writer, AUDIT_INSERT, ('Failed', 'DB_ERROR'))
        writer.rollback()
    print('PASS exact membership, retirement, stored history, failure reasons, future codes, denied access and stale snapshots')


def main():
    with tempfile.TemporaryDirectory(prefix='stored-domains-', dir='/tmp') as tmp:
        prior = Path(tmp) / 'prior'
        prior.mkdir()
        archive = Path(tmp) / 'source.tar'
        subprocess.run(['git','archive',f'--output={archive}',PREDECESSOR,'database'], cwd=ROOT, check=True)
        subprocess.run(['tar','-xf',str(archive),'-C',str(prior)], check=True)
        with server(Path(tmp)) as (sock, script), closing(connect(sock)) as conn:
            rows(conn, f'CREATE DATABASE {DB} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci')
            conn.select_db(DB)
            for path in (prior / 'database/manifest.txt').read_text().splitlines():
                if path == '# database/04_seed/020_midterm_sample_data.sql':
                    path = path[2:]
                if path.startswith('database/') and path != 'database/00_create_database.sql':
                    script(prior / path, DB)
            original = {table: rows(conn, f'SELECT * FROM `{table}` ORDER BY 1') for table in ('User','AuditEvent','AuditChange')}
            rows(conn, "CREATE USER 'console_operator'@'localhost'")
            rows(conn, f"GRANT EXECUTE ON PROCEDURE {DB}.sp_require_permission TO 'console_operator'@'localhost'")
            grant = rows(conn, "SHOW GRANTS FOR 'console_operator'@'localhost'")
            env = dict(os.environ, MYSQL_BIN=os.environ['MYSQL_CLIENT_BIN'], MYSQL_DATABASE=DB, MYSQL_ADMIN_USER='root',
                       MYSQL_UNIX_SOCKET=str(sock), MYSQL_TEST_LOGIN_FILE=str(Path(tmp) / 'empty-login.cnf'))
            command = ['bash','build/upgrade_stored_domains.sh']
            subprocess.run(command, cwd=ROOT, env=env, check=True)
            again = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
            assert again.returncode != 0 and 'Expected the lending-forms release' in again.stderr
            assert rows(conn, "SHOW GRANTS FOR 'console_operator'@'localhost'") == grant
            assert all(rows(conn, f'SELECT * FROM `{table}` ORDER BY 1') == data for table, data in original.items())
            assert rows(conn, """SELECT COUNT(*) FROM ControlChange WHERE SourceTable='IndicatorValue'
                                 AND Operation='INSERT' AND JSON_UNQUOTE(JSON_EXTRACT(AfterConfig,'$.IndicatorCode'))
                                 IN ('AccountStatus','AuditOutcome')""") == ((7,),)
            print('PASS populated cutover, account grant, captured catalogue rows and rejected rerun')
            verify(conn,sock)


if __name__ == '__main__':
    main()
