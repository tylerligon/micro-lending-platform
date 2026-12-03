"""Read the lending-owned projections used by quarterly reporting."""
import os

import pymysql


def read_source_snapshot(database):
    """Read approved facts, journal and independent SQL totals at one ODS snapshot."""
    with pymysql.connect(
        unix_socket=os.environ.get("MYSQL_UNIX_SOCKET") or "/tmp/mysql.sock",
        user=os.environ["ODS_USER"], password=os.environ.get("ODS_PASSWORD", ""),
        database=database, charset="utf8mb4",
    ) as connection, connection.cursor() as src:
        src.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        src.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        src.execute("SELECT UTC_TIMESTAMP(6), @@server_uuid, DATABASE()")
        cutoff, server_uuid, schema = src.fetchone()
        snapshot = {"cutoff": cutoff.isoformat(), "server_uuid": server_uuid, "schema": schema}
        src.execute("SELECT change_id, loan_id, repayment_number FROM QuarterlyChange ORDER BY change_id")
        snapshot["journal"] = src.fetchall()
        for target, view, keys in (
            ("activations", "QuarterlyActivation", "loan_id"),
            ("repayments", "QuarterlyRepayment", "loan_id, repayment_number"),
        ):
            src.execute(f"SELECT {keys}, event_at, principal_cents FROM {view} ORDER BY {keys}")
            snapshot[target] = [
                (*row[:-2], row[-2].isoformat(), int(row[-1])) for row in src.fetchall()
            ]
        src.execute("""
            SELECT CONCAT(y, '-Q', q), SUM(n), SUM(funded), SUM(repaid)
            FROM (
                SELECT YEAR(event_at) y, QUARTER(event_at) q, COUNT(*) n,
                       SUM(principal_cents) funded, 0 repaid
                FROM QuarterlyActivation GROUP BY y, q
                UNION ALL
                SELECT YEAR(event_at), QUARTER(event_at), 0, 0, SUM(principal_cents)
                FROM QuarterlyRepayment GROUP BY YEAR(event_at), QUARTER(event_at)
            ) groups_by_fact GROUP BY y, q
        """)
        snapshot["quarters"] = [[q, int(n), int(funded), int(repaid)]
                                for q, n, funded, repaid in src.fetchall()]
        return snapshot
