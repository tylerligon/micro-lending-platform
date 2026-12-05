"""Load a verified ODS snapshot into DuckDB and publish its quarterly totals."""
import argparse
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import sys
from typing import Optional
from urllib.parse import urlsplit
from uuid import uuid4

import pymysql


SCHEMA = """
CREATE TABLE IF NOT EXISTS activations (
    loan_id UBIGINT PRIMARY KEY, event_at TIMESTAMP NOT NULL,
    principal_cents DECIMAL(18,0) NOT NULL
);
CREATE TABLE IF NOT EXISTS repayments (
    loan_id UBIGINT NOT NULL, repayment_number UINTEGER NOT NULL,
    event_at TIMESTAMP NOT NULL, principal_cents DECIMAL(18,0) NOT NULL,
    PRIMARY KEY (loan_id, repayment_number)
);
CREATE TABLE IF NOT EXISTS batches (
    batch_seq BIGINT PRIMARY KEY, batch_id VARCHAR UNIQUE NOT NULL, parent_id VARCHAR,
    source_uuid VARCHAR NOT NULL, source_schema VARCHAR NOT NULL,
    source_cutoff TIMESTAMP NOT NULL, quarters VARCHAR NOT NULL,
    published BOOLEAN NOT NULL, change_count BIGINT NOT NULL, activation_count BIGINT NOT NULL,
    repayment_count BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS seen_changes (change_id UBIGINT PRIMARY KEY, batch_seq BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS batch_quarters (
    batch_seq BIGINT NOT NULL, quarter VARCHAR NOT NULL, activated_count BIGINT NOT NULL,
    funded_principal_cents DECIMAL(38,0) NOT NULL, repaid_principal_cents DECIMAL(38,0) NOT NULL,
    activated_delta BIGINT NOT NULL, funded_delta DECIMAL(38,0) NOT NULL,
    repaid_delta DECIMAL(38,0) NOT NULL, PRIMARY KEY (batch_seq, quarter)
);
CREATE TABLE IF NOT EXISTS attempts (
    attempted_at TIMESTAMP DEFAULT timezone('UTC', current_timestamp), batch_id VARCHAR NOT NULL,
    stage VARCHAR NOT NULL, outcome VARCHAR NOT NULL, detail VARCHAR NOT NULL
);
"""
MEASURES = "activated_count, funded_principal_cents, repaid_principal_cents"
BATCH_COLUMNS = "batch_seq, batch_id, parent_id, source_uuid, source_schema, source_cutoff, quarters, published"


@dataclass
class Batch:
    seq: int
    id: str
    parent_id: Optional[str]
    source_uuid: str
    source_schema: str
    cutoff: datetime
    quarters: str
    published: bool


@dataclass(frozen=True)
class Fact:
    target: str
    keys: str

    @property
    def columns(self):
        return self.keys + ", event_at, principal_cents"


ACTIVATION = Fact("activations", "loan_id")
REPAYMENT = Fact("repayments", "loan_id, repayment_number")


def connect(database, service):
    return pymysql.connect(
        unix_socket=os.environ.get("MYSQL_UNIX_SOCKET") or "/tmp/mysql.sock",
        user=os.environ[service + "_USER"], password=os.environ.get(service + "_PASSWORD", ""),
        database=database, charset="utf8mb4", autocommit=False,
    )


def log_attempt(wh, batch_id, stage, outcome, detail):
    wh.execute("INSERT INTO attempts(batch_id, stage, outcome, detail) VALUES (?, ?, ?, ?)",
               [batch_id, stage, outcome, f"uid={os.geteuid()} {detail}"])


def latest_batch(wh):
    row = wh.execute(f"SELECT {BATCH_COLUMNS} FROM batches ORDER BY batch_seq DESC LIMIT 1").fetchone()
    return Batch(*row) if row else None


def journal_delta(journal, wh):
    visible = {change_id: (loan, number) for change_id, loan, number in journal}
    seen = {row[0] for row in wh.execute("SELECT change_id FROM seen_changes").fetchall()}
    if not seen.issubset(visible):
        raise ValueError("Previously recorded journal IDs are missing from this ODS")
    return {change_id: key for change_id, key in visible.items() if change_id not in seen}


def copy_facts(source, wh, fact, keys):
    columns = fact.columns
    insert = f"INSERT INTO {fact.target} ({columns}) VALUES ({', '.join('?' for _ in columns.split(','))})"
    if keys is None:
        if source:
            wh.executemany(insert, source)
        return

    # An invalidated key can have a replacement row or have disappeared.
    key_fields = fact.keys.split(", ")
    target_where = " AND ".join(f"{key}=?" for key in key_fields)
    by_key = {row[:len(key_fields)]: row for row in source}
    for key in sorted(keys):
        wh.execute(f"DELETE FROM {fact.target} WHERE {target_where}", key)
        if key in by_key:
            wh.execute(insert, by_key[key])


def require_equal(label, actual, expected):
    if actual == expected:
        return
    for index, (found, wanted) in enumerate(zip(actual, expected)):
        if found != wanted:
            raise ValueError(f"{label} differs at row {index + 1}: expected {wanted}, found {found}")
    raise ValueError(f"{label} row count differs: expected {len(expected)}, found {len(actual)}")


def reconcile_facts(source, wh, fact):
    loaded = wh.execute(f"SELECT {fact.columns} FROM {fact.target} ORDER BY {fact.keys}").fetchall()
    require_equal(fact.target, loaded, source)
    return len(loaded)


def selected_rows(quarters, rows):
    by_quarter = {quarter: (int(count), int(funded), int(repaid))
                  for quarter, count, funded, repaid in rows}
    return [(q, *by_quarter.get(q, (0, 0, 0))) for q in quarters]


def fetch_source_snapshot(ods_url, token):
    origin = urlsplit(ods_url)
    if (origin.scheme != 'http' or origin.hostname not in ('127.0.0.1', 'localhost')
            or origin.path not in ('', '/') or origin.username or origin.query or origin.fragment):
        raise ValueError('ODS API must be a local HTTP origin')
    connection = HTTPConnection(origin.hostname, origin.port, timeout=30)
    try:
        connection.request('GET', '/internal/v1/reporting-snapshot',
                           headers={'Authorization': f'Bearer {token}'})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f'Lending extract API returned HTTP {response.status}')
        return json.loads(response.read())
    except (OSError, HTTPException) as error:
        raise ValueError('Lending extract API is unavailable') from error
    finally:
        connection.close()


def verified_quarters(source, wh, quarters):
    # Separate engines compute the same three measures. Avoid joining the two fact grains.
    source = selected_rows(quarters, source)
    loaded = wh.execute("""
        WITH events AS (
            SELECT event_at, 1 AS activated, principal_cents AS funded, 0 AS repaid FROM activations
            UNION ALL
            SELECT event_at, 0, 0, principal_cents FROM repayments
        )
        SELECT printf('%04d-Q%d', year(event_at), quarter(event_at)),
               sum(activated), sum(funded), sum(repaid)
        FROM events GROUP BY 1
    """).fetchall()
    rows = selected_rows(quarters, loaded)
    require_equal("ODS / warehouse quarters", rows, source)
    return rows


def batch_rows(wh, seq):
    return wh.execute(f"""
        SELECT quarter, {MEASURES} FROM batch_quarters WHERE batch_seq=? ORDER BY quarter
    """, [seq]).fetchall()


def extract(wh, previous, quarters, candidate_id, source_database, get_snapshot):
    source = get_snapshot()
    cutoff = datetime.fromisoformat(source["cutoff"])
    server_uuid, schema = source["server_uuid"], source["schema"]
    if schema != source_database or (previous and previous.source_uuid != server_uuid):
        raise ValueError("ODS server UUID or database differs from the configured warehouse source")

    changes = journal_delta(source["journal"], wh)
    invalidations = set(changes.values())
    counts = []
    for fact in (ACTIVATION, REPAYMENT):
        facts = [(*row[:-2], datetime.fromisoformat(row[-2]), row[-1])
                 for row in source[fact.target]]
        keys = None
        if previous:
            keys = ({(loan,) for loan, n in invalidations if n == 0} if fact == ACTIVATION
                    else {(loan, n) for loan, n in invalidations if n})
        copy_facts(facts, wh, fact, keys)
        counts.append(reconcile_facts(facts, wh, fact))
    activation_count, repayment_count = counts
    rows = verified_quarters(source["quarters"], wh, quarters)
    previous_rows = batch_rows(wh, previous.seq) if previous else []
    selection = ",".join(quarters)
    if previous and not changes and previous.quarters == selection:
        require_equal("Replay / verified batch", rows, previous_rows)
        log_attempt(wh, previous.id, "warehouse", "replay",
                    "0 new change IDs; all selected quarters changed by 0 activations and 0 funded/repaid cents")
        return previous

    batch = Batch(previous.seq + 1 if previous else 1, candidate_id,
                  previous.id if previous else None, server_uuid, schema, cutoff, selection, False)
    wh.execute("INSERT INTO batches VALUES (?, ?, ?, ?, ?, ?, ?, false, ?, ?, ?)",
               [batch.seq, batch.id, batch.parent_id, server_uuid, schema, cutoff, selection,
                len(changes), activation_count, repayment_count])
    if changes:
        wh.executemany("INSERT INTO seen_changes VALUES (?, ?)", [(i, batch.seq) for i in changes])
    old = {q: measures for q, *measures in previous_rows}
    for q, *measures in rows:
        delta = [value - int(before) for value, before in zip(measures, old.get(q, (0, 0, 0)))]
        wh.execute("INSERT INTO batch_quarters VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   [batch.seq, q, *measures, *delta])
    require_equal("Stored batch / verified quarters", batch_rows(wh, batch.seq), rows)
    log_attempt(wh, batch.id, "warehouse", "verified", f"{len(changes)} new change IDs")
    return batch

def publish(wh, batch):
    expected = batch_rows(wh, batch.seq)
    with connect("micro_lending_reporting", "REPORT") as connection, connection.cursor() as report:
        report.execute("SELECT @@server_uuid")
        if report.fetchone()[0] != batch.source_uuid:
            raise ValueError("Reporting server differs from the warehouse's registered MySQL instance")
        # Serialize all publishers, including operators using a different warehouse file.
        report.execute("SELECT batch_id, source_cutoff FROM QuarterlyPublication WHERE singleton=1 FOR UPDATE")
        state = report.fetchone()
        if state is None:
            raise ValueError("Reporting publication control row is missing")
        current, cutoff = state
        if current == batch.id:
            if cutoff != batch.cutoff:
                raise ValueError("Published cutoff differs from verified batch cutoff")
        else:
            if batch.published or current != batch.parent_id:
                raise ValueError("Reporting publication has a different predecessor from this warehouse")
            report.execute("SET @ml_publication_batch=%s", (batch.id,))
            report.execute("DELETE FROM QuarterlyTotals")
            report.executemany(f"INSERT INTO QuarterlyTotals(quarter,{MEASURES}) VALUES (%s,%s,%s,%s)", expected)
            report.execute("UPDATE QuarterlyPublication SET batch_id=%s, source_cutoff=%s WHERE singleton=1",
                           (batch.id, batch.cutoff))
        report.execute(f"SELECT quarter, {MEASURES} FROM QuarterlyTotals ORDER BY quarter")
        require_equal("Reporting / verified warehouse", list(report.fetchall()), expected)
        report.execute("SELECT batch_id, source_cutoff FROM QuarterlyPublication WHERE singleton=1")
        if report.fetchone() != (batch.id, batch.cutoff):
            raise ValueError("Reporting metadata did not match the verified batch")
        connection.commit()


def load(path, quarters, *, get_snapshot=None):
    import duckdb

    source_database = os.environ.get("ENTITLEMENTS_DATABASE", "micro_lending_midterm_demo")
    if get_snapshot is None:
        # The isolated evaluator uses the same ODS adapter without HTTP.
        # Its isolated Python process does not include the tagged root on sys.path.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from app.ods_snapshot import read_source_snapshot
        get_snapshot = lambda: read_source_snapshot(source_database)
    # Holding a writable DuckDB connection also holds its interprocess writer lock.
    with duckdb.connect(str(path)) as wh:
        wh.execute(SCHEMA)
        batch = latest_batch(wh)
        if batch and source_database != batch.source_schema:
            raise ValueError("Configured ODS database differs from the initialized warehouse")
        if batch is None or batch.published:
            candidate = str(uuid4())
            wh.execute("BEGIN")
            try:
                batch = extract(wh, batch, quarters, candidate, source_database, get_snapshot)
                wh.execute("COMMIT")
            except Exception as error:
                wh.execute("ROLLBACK")
                log_attempt(wh, candidate, "warehouse", "failed", type(error).__name__)
                raise
        elif batch.quarters != ",".join(quarters):
            raise ValueError(f"Pending batch {batch.id} requires --quarters {batch.quarters.replace(',', ' ')}")
        else:
            print(f"Resuming verified warehouse batch {batch.id}")
        try:
            publish(wh, batch)
        except Exception as error:
            log_attempt(wh, batch.id, "publication", "failed", type(error).__name__)
            raise

        # If interrupted here, the next run verifies the already committed report by batch ID.
        wh.execute("BEGIN")
        wh.execute("UPDATE batches SET published=true WHERE batch_seq=?", [batch.seq])
        log_attempt(wh, batch.id, "publication", "verified", "All published rows and cutoff matched")
        wh.execute("COMMIT")
        print(f"Verified publication batch={batch.id} source_cutoff={batch.cutoff.isoformat()}Z")
        print("quarter activated_count funded_principal_cents repaid_principal_cents")
        for row in batch_rows(wh, batch.seq):
            print(*row)


def main():
    import duckdb

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--warehouse", required=True, type=Path, help="Persistent local DuckDB file")
    parser.add_argument("--quarters", required=True, nargs="+", metavar="YYYY-QN")
    parser.add_argument("--ods-url", help="Lending API origin. Omit for offline SQL evaluation.")
    args = parser.parse_args()
    if str(args.warehouse) == ":memory:":
        parser.error("--warehouse must name a persistent file")
    if any(not re.fullmatch(r"[1-9][0-9]{3}-Q[1-4]", q) for q in args.quarters):
        parser.error("Each quarter must have the form YYYY-Q1 through YYYY-Q4")
    if len(set(args.quarters)) != len(args.quarters):
        parser.error("Each quarter must appear once")
    try:
        get_snapshot = None
        if args.ods_url:
            token = os.environ["REPORTING_EXTRACT_TOKEN"]
            get_snapshot = lambda: fetch_source_snapshot(args.ods_url, token)
        load(args.warehouse, sorted(args.quarters), get_snapshot=get_snapshot)
    except (OSError, KeyError, ValueError, duckdb.Error, pymysql.MySQLError) as error:
        parser.exit(1, f"Quarterly load failed: {error}\n")


if __name__ == "__main__":
    main()
