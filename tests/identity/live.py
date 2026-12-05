"""AC-44 on a socket-only private MySQL instance. All credentials and proofs are ephemeral."""
import json
import os
import secrets
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'tests/reporting'), str(ROOT / 'app')]
from live_quarterly import connect, rows, server
from delegated_identity import DelegatedIdentity, _call, _signature, post_repayment, role_assets

DB = 'delegated_identity_test'
GATE = 'identity_gateway'
WORKER = 'identity_pruner'
SQL = 'database/02_programmability/060_delegated_identity.sql'
POST = 'CALL sp_delegated_post_repayment(%s,UNHEX(%s),UNHEX(%s),%s,%s,%s)'
READ = 'CALL sp_delegated_role_assets(%s,UNHEX(%s),UNHEX(%s),%s)'


def denied(call, number=1644, message=None):
    try:
        call()
    except pymysql.MySQLError as exc:
        if exc.args[0] != number or (message and message not in exc.args[1]):
            raise AssertionError(f'Unexpected database error {exc.args[0]}') from None
    else:
        raise AssertionError('Expected database denial')


def challenge(conn):
    return _call(conn, 'CALL sp_delegation_begin()')[0]['Challenge']


def prepare(conn, key, actor=71, fields=('4101','1.00','probe'), action='repayment.post'):
    ctx = secrets.token_hex(16).upper()
    proof = _signature(key, challenge(conn), actor, ctx, action, fields)
    return (actor, ctx, proof, *fields)


def setup(sock, script, root, tmp, key):
    rows(root, f'CREATE DATABASE {DB} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci')
    root.select_db(DB)
    # The integration session owns global census and manifest. Install the pilot
    # once, even after it lands there. Use the existing fictional activation seed.
    for path in (ROOT/'database/manifest.txt').read_text().splitlines():
        if path and not path.startswith('#') and path not in (SQL,'database/00_create_database.sql') and '/05_validation/' not in path:
            script(ROOT/path, DB)
    script(ROOT/'tests/repayments/seed.sql', DB)
    script(ROOT/SQL, DB)
    rows(root, """INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
                  VALUES(75,'fiction75','Fictional Admin','admin75',X'01','fixture-no-login')""")
    rows(root, "INSERT INTO UserRole(UserID,RoleCode) VALUES(75,'Administrator')")
    for name in (GATE, WORKER, 'identity_unbound'):
        rows(root, f"CREATE USER '{name}'@'localhost'")
    grants = tmp/'grants.sql'
    grants.write_text((ROOT/'database/delegated_identity_grants.sql').read_text().replace('micro_lending_dev.',DB+'.'))
    script(grants, DB)
    # Control login with procedure privilege but no signer binding.
    rows(root, f"GRANT EXECUTE ON PROCEDURE {DB}.sp_delegation_begin TO 'identity_unbound'@'localhost'")
    with closing(connect(sock,'identity_unbound',DB)) as unbound:
        denied(lambda: challenge(unbound),message='Permission denied')
    rows(root, "INSERT INTO DelegationSigner VALUES(%s,UNHEX(%s))", (GATE+'@localhost', key.hex()))
    return dict(DELEGATION_KEY_HEX=key.hex(), DELEGATION_DB_USER=GATE, DELEGATION_DB_PASSWORD='',
                MYSQL_UNIX_SOCKET=str(sock), ENTITLEMENTS_DATABASE=DB)


def checks(root, gate, other, worker, key, env):
    client = DelegatedIdentity(gate, key)
    tech = GATE+'@localhost'
    version, definer = rows(root, """SELECT VERSION(),DEFINER FROM information_schema.ROUTINES
               WHERE ROUTINE_SCHEMA=DATABASE() AND ROUTINE_NAME='sp_delegated_post_repayment'""")[0]
    assert rows(gate,'SELECT USER()') == ((tech,),) and definer != tech
    print(f'MySQL {version}, runtime {tech}, wrapper definer {definer}')
    for account in (gate, worker):
        print(*(v[0] for v in rows(account,'SHOW GRANTS')), sep='\n')
    for query, code in [("UPDATE Loan SET LoanState='Repaid' WHERE LoanID=4101",1142),
                        ("SELECT SigningKey FROM DelegationSigner",1142),
                        ("SELECT * FROM DelegationCheckout",1142),
                        ("UPDATE RepaymentHistory SET VerifiedUserID=75 WHERE HistoryID=0",1142),
                        ("CALL sp_post_repayment(71,'Borrower',4101,'1','unsafe')",1370),
                        ("CALL sp_delegation_verify(NULL,NULL,NULL,NULL)",1370),
                        ("CALL sp_prune_delegations()",1370)]:
        denied(lambda: rows(gate, query),code)
    denied(lambda: rows(worker,'CALL sp_delegation_begin()'),1370)

    # The runtime cannot turn browser fields or user-settable variables into proof.
    rows(gate,'SET @ml_actor=75,@ml_role="Administrator",@ml_context=UNHEX(REPEAT("DE",16))')
    for param, value in [(0,72),(1,'BE'*16),(2,None),(2,'00'*32),(3,'4102'),(4,'2.00'),(5,'changed')]:
        args = list(prepare(gate,key))
        args[param] = value
        denied(lambda: _call(gate, POST, args),message='Permission denied')
    args = prepare(gate, key)
    denied(lambda: _call(gate, READ, (*args[:3],'Borrower')),message='Permission denied')
    args = prepare(gate, key, 75, ('Borrower',), 'role.assets')
    denied(lambda: _call(gate, READ, (*args[:3],'Administrator')),message='Permission denied')

    args = prepare(gate,key)
    challenge(other)
    denied(lambda: _call(other, POST, args),message='Permission denied')
    challenge(gate)  # same physical connection, next checkout
    denied(lambda: _call(gate, POST, args),message='Permission denied')
    args = prepare(gate,key)
    _call(gate,'CALL sp_delegation_end()')
    denied(lambda: _call(gate,POST,args),message='Permission denied')
    print('PASS missing/invalid proof, actor, role filter, context, amount, operation, reference, target, other connection and pooled checkout')

    # Natural database clock is independent of the client timestamp/time zone.
    args = prepare(gate,key)
    ttl, = rows(root, 'SELECT TIMESTAMPDIFF(MICROSECOND,fn_temporal_utc(),ExpiresAt) FROM DelegationCheckout')[0]
    assert 0 < ttl <= 30_000_000
    time.sleep(ttl / 1_000_000 + 0.05)
    rows(gate, "SET SESSION timestamp=1000,time_zone='-10:00'")
    denied(lambda: _call(gate,POST,args),message='Permission denied')
    rows(gate, "SET SESSION timestamp=DEFAULT,time_zone=DEFAULT")
    # Revocation AFTER issuance is checked by the lending command.
    for revoke, restore in [
        ("DELETE FROM RolePermission WHERE RoleCode='Borrower' AND PermissionCode='repayment.post'",
         "INSERT INTO RolePermission VALUES('Borrower','repayment.post','OWN')"),
        ("UPDATE UserRole SET RevokedAt=UTC_TIMESTAMP(6),RevokedByUserID=75 WHERE UserID=71",
         "INSERT INTO UserRole(UserID,RoleCode) VALUES(71,'Borrower')"),
        ("UPDATE `User` SET AccountStatus='Inactive' WHERE UserID=71",
         "UPDATE `User` SET AccountStatus='Active' WHERE UserID=71")]:
        args = prepare(gate,key)
        rows(root,revoke)
        denied(lambda: _call(gate, POST, args),message='Permission denied')
        rows(root,restore)
    denied(lambda: client.post_repayment(72,4101,'1.00','wrongowner'))
    bad = rows(root, "SELECT DISTINCT ActorUserID,TechnicalAccount FROM AuditEvent WHERE ReasonCode='NOT_AUTHENTICATED'")
    assert bad == ((None,tech),)
    assert rows(root,'SELECT COUNT(*) FROM Repayment') == ((0,),)
    print('PASS expiry under altered client clock, current permission/membership/account state, owner scope; no payments')

    with patch.dict(os.environ, env):
        assets = role_assets(75,'Borrower')
        assert assets == [dict(RoleCode='Borrower',PermissionCode='repayment.post',Asset='Repayment',
                               Operation='post repayment',ScopeCode='OWN')]
        denied(lambda: role_assets(71,'Borrower'),message='Permission denied')
        denied(lambda: client.role_assets(71,'Administrator'),message='Permission denied')
        ctx = secrets.token_hex(16).upper()
        receipt = post_repayment(71,4101,'600.00','settle',context=ctx)
        status, payload = receipt.split('\n',1)
        assert status=='201' and json.loads(payload)['outstandingAfter']=='0.00'
    assert client.post_repayment(71,4101,'600.00','settle') == receipt
    audit = rows(root, """SELECT EventType,ActorUserID,InitiatingUserID,ServiceActor,TechnicalAccount FROM AuditEvent
                       WHERE ContextID=UNHEX(%s) ORDER BY EventType""", (ctx,))
    assert audit == (('LoanCompleted',None,71,'RepaymentCompletion',tech),('RepaymentPosted',71,None,None,tech)),audit
    hist = {}
    for table in ('LoanHistory','RepaymentHistory','RepaymentAllocationHistory'):
        hist[table] = rows(root, f'SELECT VerifiedUserID,TechnicalAccount FROM {table} WHERE CorrelationID=UNHEX(%s)',(ctx,))
    assert list(map(len,hist.values()))==[1,1,3] and all(row==(71,tech) for group in hist.values() for row in group)
    assert rows(gate,'SELECT HEX(@ml_context)') == (('DE'*16,),)
    assert client.role_assets(75,'Borrower') == assets
    assert rows(root, "SELECT DISTINCT ActorUserID,TechnicalAccount,RoleFilter FROM DelegationActivity WHERE Operation='role.assets'") == ((75,tech,'Borrower'),)
    print('PASS admin role-assets lookup lists repayment.post / Repayment / OWN; borrower denied')
    print('PASS $600.00 settlement, exact receipt replay; borrower 71 on RepaymentPosted, initiating user 71 on LoanCompleted; five history rows carry the runtime and verified person')

    args = prepare(gate,key,75,('Borrower',),'role.assets')
    rows(root,"UPDATE UserRole SET RevokedAt=UTC_TIMESTAMP(6),RevokedByUserID=75 WHERE UserID=75 AND ActiveMarker=1")
    denied(lambda: _call(gate,READ,args),message='Permission denied')
    rows(root,"INSERT INTO UserRole(UserID,RoleCode) VALUES(75,'Administrator')")
    print('PASS role-map read rechecked administrator membership after proof issuance')

    # A configured Borrower-class role can carry the grant independently.
    rows(root, "INSERT INTO `Role` (RoleCode,Description,RoleClass) VALUES ('CampusBorrower','Campus','Borrower')")
    rows(root, "INSERT INTO RolePermission VALUES ('CampusBorrower','repayment.post','OWN')")
    rows(root, "UPDATE UserRole SET RevokedAt=UTC_TIMESTAMP(6),RevokedByUserID=75 WHERE UserID=72 AND ActiveMarker=1")
    rows(root, "INSERT INTO UserRole(UserID,RoleCode) VALUES (72,'CampusBorrower')")
    client.post_repayment(72,4103,'1.00','custom-role')
    assert rows(root, "SELECT ActingRoleCode FROM AuditEvent WHERE ActorUserID=72 AND EventType='RepaymentPosted'")==(('CampusBorrower',),)
    print('PASS configured Borrower-class role for user 72 resolved by MySQL and retained in posting audit')

    # A successfully consumed read cannot be replayed even by its original caller.
    args=prepare(gate,key,75,('Borrower',),'role.assets')
    assert _call(gate,READ,args)==assets
    denied(lambda: _call(gate,READ,args),message='Permission denied')
    args=prepare(gate,key,75,('Borrower',),'role.assets')
    rows(root,"UPDATE DelegationSigner SET SigningKey=RANDOM_BYTES(32) WHERE TechnicalAccount=%s",(tech,))
    denied(lambda: _call(gate,READ,args),message='Permission denied')
    rows(root,"UPDATE DelegationSigner SET SigningKey=UNHEX(%s) WHERE TechnicalAccount=%s",(key.hex(),tech))
    assert rows(root,'SELECT COUNT(*) FROM DelegationCheckout')==((0,),)
    prepare(gate,key)
    rows(root,'UPDATE DelegationCheckout SET ExpiresAt=fn_temporal_utc()-INTERVAL 1 SECOND')
    worker.begin()
    denied(lambda: _call(worker,'CALL sp_prune_delegations()'),1568)
    worker.rollback()
    _call(worker,'CALL sp_prune_delegations()')
    worker.rollback()  # a completed run owns its audit commit
    assert rows(root,"SELECT TechnicalAccount,ActorUserID,ExpiredCheckouts FROM DelegationActivity WHERE Operation='delegation.prune'")==((WORKER+'@localhost',None,1),)
    print('PASS single use, cleanup after success/denial and technical-only job; pruned one checkout without a person actor')


def main():
    with tempfile.TemporaryDirectory(prefix='identity-',dir='/tmp') as name:
        tmp=Path(name)
        key=secrets.token_bytes(32)
        with server(tmp) as (sock,script), closing(connect(sock)) as root:
            env=setup(sock,script,root,tmp,key)
            with closing(connect(sock,GATE,DB)) as gate, closing(connect(sock,GATE,DB)) as other, closing(connect(sock,WORKER,DB)) as worker:
                checks(root,gate,other,worker,key,env)


if __name__=='__main__':
    main()
