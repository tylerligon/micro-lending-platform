"""Server-side FR-47 pilot. The actor comes from an authenticated application session."""
import hashlib
import hmac
import os
import secrets


def _field(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest().upper()


def _signature(key, challenge, actor, context, action, fields):
    message = "|".join((challenge, str(actor), context, action, *(_field(v) for v in fields)))
    return hmac.digest(key, message.encode("ascii"), "sha256").hex()


def _call(connection, sql, args=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, args)
        names = [c[0] for c in cursor.description] if cursor.description else []
        result = [dict(zip(names, row)) for row in cursor.fetchall()] if names else []
        while cursor.nextset():
            pass
        return result


class DelegatedIdentity:
    """One exclusively checked-out, autocommit PyMySQL connection with tuple cursors."""

    def __init__(self, connection, key):
        if not isinstance(key, bytes) or len(key) != 32:
            raise ValueError("Delegation requires a 32-byte key")
        self.connection = connection
        self.key = key

    def _execute(self, actor, context, action, fields, sql):
        if type(actor) is not int or not 0 < actor < 2**64:
            raise ValueError("Invalid authenticated user")
        if context is None:
            context = secrets.token_hex(16)
        if not isinstance(context, str) or len(context) != 32 or not all(c in '0123456789abcdefABCDEF' for c in context):
            raise ValueError("Invalid action context")
        context = context.upper()
        try:
            challenge = _call(self.connection, "CALL sp_delegation_begin()")[0]["Challenge"]
        except Exception:
            if self.connection.open:
                self.connection.close()
            raise
        try:
            proof = _signature(self.key, challenge, actor, context, action, fields)
            return _call(self.connection, sql, (actor, context, proof, *fields))
        finally:
            if self.connection.open:
                try:
                    _call(self.connection, "CALL sp_delegation_end()")
                except Exception:
                    if self.connection.open:
                        self.connection.close()
                    raise

    def post_repayment(self, actor, loan_id, amount, reference, *, context=None):
        if type(loan_id) is not int or not 0 < loan_id < 2**64:
            raise ValueError("Invalid loan ID")
        if not isinstance(amount, str) or not isinstance(reference, str):
            raise ValueError("Amount and reference must be strings")
        rows = self._execute(actor, context, "repayment.post", (str(loan_id), amount, reference),
                             "CALL sp_delegated_post_repayment(%s,UNHEX(%s),UNHEX(%s),%s,%s,%s)")
        snapshot = rows[0]["ReceiptSnapshot"]
        return snapshot.decode("utf-8") if isinstance(snapshot, bytes) else snapshot

    def role_assets(self, actor, role, *, context=None):
        if not isinstance(role, str) or not 0 < len(role) <= 16:
            raise ValueError("Invalid role code")
        return self._execute(actor, context, "role.assets", (role,),
                             "CALL sp_delegated_role_assets(%s,UNHEX(%s),UNHEX(%s),%s)")


def _configured_call(method, *args, context=None):
    # Local socket only. No substitution of the legacy console account on misconfiguration.
    import pymysql
    try:
        key = bytes.fromhex(os.environ["DELEGATION_KEY_HEX"])
        socket = os.environ["MYSQL_UNIX_SOCKET"]
        user = os.environ["DELEGATION_DB_USER"]
        password = os.environ["DELEGATION_DB_PASSWORD"]
        database = os.environ["ENTITLEMENTS_DATABASE"]
        if len(key) != 32 or not os.path.isabs(socket) or not user or not database:
            raise ValueError
    except (ValueError, KeyError):
        raise pymysql.OperationalError(2003, "Delegation configuration unavailable") from None
    conn = pymysql.connect(unix_socket=socket, user=user, password=password, database=database,
                           charset="utf8mb4", autocommit=True, connect_timeout=3,
                           read_timeout=15, write_timeout=10)
    try:
        return method(DelegatedIdentity(conn, key), *args, context=context)
    finally:
        if conn.open:
            conn.close()


def post_repayment(actor, loan_id, amount, reference, *, context=None):
    return _configured_call(DelegatedIdentity.post_repayment, actor, loan_id, amount, reference, context=context)


def role_assets(actor, role, *, context=None):
    return _configured_call(DelegatedIdentity.role_assets, actor, role, context=context)
