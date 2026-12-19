"""Private initial password setup; never exposed by the HTTP server.

Use a build-administrator MySQL login path, not a service login. Passwords
are prompted without echo and never accepted in arguments or saved to files.
"""
import argparse
import getpass
import os
import warnings

from admin_console import ActionError, Database, literal
from security import hash_password


DEMO_ACCOUNTS = (
    (1, 'demo1', 'Borrower'),
    (2, 'demo2', 'Lender'),
    (5, 'demo5', 'Administrator'),
    (6, 'demo6', 'Auditor'),
)
ROLES = ('Administrator', 'Auditor', 'Borrower', 'Lender')


def account(db, user_id, role, *, allow_provisioned=False):
    eligibility = ("u.AccountStatus='Active' AND EXISTS(SELECT 1 FROM UserRole ur "
                   'JOIN `Role` r USING(RoleCode) WHERE ur.UserID=u.UserID '
                   'AND ur.ActiveMarker=1 AND r.IsActive=1 AND r.RoleClass=' + literal(role) + ')')
    if allow_provisioned:
        # A later restriction/revocation must not prevent restarting the demo.
        # Existing credentials are only inspected/skipped, never rewritten.
        eligibility = "BINARY LEFT(u.PasswordHash,7)=BINARY 'scrypt$' OR (" + eligibility + ')'
    rows = db.query(
        'SELECT u.UserID,u.LoginName,u.PasswordHash FROM `User` u '
        'WHERE u.UserID=' + literal(user_id) + ' AND (' + eligibility + ');')
    if not rows:
        raise ValueError(f'User {user_id}: existing active {role} required')
    return rows[0]


def prompt_hash(login, role):
    # getpass otherwise falls back to echoed stdin when no private terminal exists.
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        first = getpass.getpass(f'New password for {login} ({role}, 12–256 characters): ')
        if not first or first != getpass.getpass('Confirm password: '):
            raise ValueError('Passwords are empty or differ; this account was not changed')
    return hash_password(first)


def provision(db, user_id, role, previous_hash, encoded):
    # Compare the original hash under the policy lock. Concurrent setup cannot
    # replace a password that another invocation has already provisioned.
    query = ('START TRANSACTION; CALL sp_lock_policy(); UPDATE `User` u SET PasswordHash='
        + literal(encoded) + ',RowVersion=RowVersion+1 WHERE UserID=' + literal(user_id)
        + ' AND PasswordHash=' + literal(previous_hash) + " AND AccountStatus='Active' "
        + "AND EXISTS(SELECT 1 FROM UserRole ur JOIN `Role` r USING(RoleCode) WHERE ur.UserID=u.UserID AND ur.ActiveMarker=1 AND r.IsActive=1 AND r.RoleClass=" + literal(role) + '); '
        + "SET @changed=ROW_COUNT(); INSERT INTO AuditEvent(EventType,Outcome,ServiceActor,TechnicalAccount,SubjectType,SubjectKey,ContextID) "
        + "SELECT 'PasswordProvisioned','Success','Bootstrap',SESSION_USER(),'User'," + literal(str(user_id))
        + ',@ml_context FROM DUAL WHERE @changed=1; SET @event=LAST_INSERT_ID(); '
        + "INSERT INTO AuditChange(AuditEventID,FieldName) SELECT @event,'PasswordHash' FROM DUAL WHERE @changed=1; "
        + 'SELECT @changed AS changed; COMMIT;')
    result = db.query(query)
    if not result or result[0]['changed'] != '1':
        raise ValueError(f'User {user_id}: account changed; no password was provisioned. Rerun setup.')


def setup_demo(db, prompt=prompt_hash, report=print):
    # Check all target identities and pending eligibility before changing any account. Never assume a
    # numeric ID in an unrelated database names our fictional demo user.
    pending = []
    for user_id, login, role in DEMO_ACCOUNTS:
        row = account(db, user_id, role, allow_provisioned=True)
        if row['LoginName'] != login:
            raise ValueError(f'User {user_id}: expected seeded account {login}; no setup performed')
        if row['PasswordHash'].startswith('scrypt$'):
            report(f'{login} ({role}): already provisioned; kept existing password')
        elif row['PasswordHash'] == 'fixture-not-a-login':
            pending.append((user_id, login, role, row['PasswordHash']))
        else:
            raise ValueError(f'{login}: unknown credential format; demo setup will not replace it')
    for user_id, login, role, previous in pending:
        encoded = prompt(login, role)
        provision(db, user_id, role, previous, encoded)
        report(f'{login} ({role}): initial password provisioned with redacted audit')
    report('Demo password setup complete. Reruns keep existing passwords; use a separate runtime login to start services.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('user_id', nargs='?', type=int, help='Existing fictional application account')
    target.add_argument('--demo', action='store_true', help='Set missing passwords for demo1, demo2, demo5 and demo6')
    parser.add_argument('--role', choices=ROLES, default='Administrator',
                        help='Active membership required for single-account setup')
    parser.add_argument('--login-path', help='Private installer mysql_config_editor login path')
    args = parser.parse_args(argv)
    if args.user_id is not None and args.user_id <= 0:
        parser.error('user_id must be positive')
    if args.login_path:
        os.environ['MYSQL_LOGIN_PATH'] = args.login_path
    # The shared CLI adapter normally honors the Lending runtime user override.
    # This operator-only command must instead use the selected installer login.
    os.environ.pop('LENDING_MYSQL_USER', None)
    try:
        db = Database()
        if args.demo:
            setup_demo(db)
        else:
            row = account(db, args.user_id, args.role)
            if row['PasswordHash'].startswith('scrypt$'):
                raise ValueError('Credentials already provisioned; this setup command does not rotate passwords')
            provision(db, args.user_id, args.role, row['PasswordHash'],
                      prompt_hash(row['LoginName'], args.role))
            print('Initial application password provisioned with redacted audit. Start with a separate runtime login path.')
    except (ValueError, EOFError, getpass.GetPassWarning) as error:
        parser.exit(1, f'Setup stopped: {error}\nCompleted accounts are retained; rerun --demo to finish missing accounts.\n')
    except KeyboardInterrupt:
        parser.exit(130, '\nSetup interrupted. Completed accounts are retained; rerun --demo to continue.\n')
    except ActionError as error:
        parser.exit(1, f'Database setup failed ({error.code}). Check the installer login, socket and schema; rerun to inspect persisted state.\n')


if __name__ == '__main__':
    main()
