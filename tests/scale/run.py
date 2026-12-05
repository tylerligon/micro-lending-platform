"""Run AC-28/47 on a new, local socket-only MySQL instance."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import tempfile
from threading import Barrier
from time import perf_counter, sleep

import pymysql

import expected as reference
from fixture import AS_OF, COLUMNS, LENDER, generate, load

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DB = "micro_lending_dev"
READERS = 4
ITERATIONS = 10
WRITE_BATCH = 1000
WRITE_PAIRS = 3
SEED = 437
FUNDING = dict(as_of=AS_OF, actor=LENDER, minimum=250, maximum=1750)
CASES = {
    "funding_first": ("funding", dict(FUNDING, term=3, after_time=AS_OF, after_id=0)),
    "funding_seek": ("funding", dict(FUNDING, term=6, after_time=AS_OF + timedelta(days=5),
                                     after_id=20_000)),
    "overdue_30d": ("overdue", dict(as_of=AS_OF.date(), min_days=30)),
    "overdue_90d": ("overdue", dict(as_of=AS_OF.date(), min_days=90)),
    "monthly_narrow": ("monthly", dict(first=date(2026, 8, 1), last=date(2026, 11, 1), as_of=AS_OF)),
    "monthly_wide": ("monthly", dict(first=date(2025, 8, 1), last=date(2026, 11, 1), as_of=AS_OF)),
}
STATUSES = ("Innodb_buffer_pool_read_requests", "Innodb_buffer_pool_reads",
            "Innodb_buffer_pool_pages_data", "Innodb_os_log_written")
VARIABLES = ("version", "version_comment", "version_compile_os", "version_compile_machine",
             "innodb_buffer_pool_size", "innodb_redo_log_capacity", "innodb_page_size",
             "innodb_flush_log_at_trx_commit", "innodb_file_per_table", "log_bin",
             "transaction_isolation", "time_zone", "optimizer_switch")


def query(conn, sql, params=None):
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def connect(sock, db=DB):
    return pymysql.connect(unix_socket=str(sock), user="root", database=db, autocommit=True,
                           init_command="SET SESSION time_zone = '+00:00', SESSION information_schema_stats_expiry = 0",
                           read_timeout=120, write_timeout=120)


@contextmanager
def server(directory):
    binary = os.environ.get("MYSQLD_BIN") or shutil.which("mysqld")
    client = os.environ.get("MYSQL_CLIENT_BIN") or shutil.which("mysql")
    if not binary or not client:
        raise ValueError("Set MYSQLD_BIN and MYSQL_CLIENT_BIN to local MySQL 8 binaries.")
    sock = directory / "s"
    log = directory / "mysql.log"
    options = [
        binary, "--no-defaults", f"--basedir={Path(binary).resolve().parents[1]}",
        f"--datadir={directory / 'data'}", f"--log-error={log}", "--skip-networking",
        "--mysqlx=0", f"--socket={sock}", "--innodb-buffer-pool-size=128M",
        "--innodb-redo-log-capacity=100M", "--skip-log-bin", "--event-scheduler=OFF",
    ]
    try:
        subprocess.run(options + ["--initialize-insecure"], check=True, timeout=60)
    except subprocess.SubprocessError as exc:
        raise RuntimeError(log.read_text() if log.exists() else "MySQL initialization failed") from exc
    process = subprocess.Popen(options)
    try:
        for _ in range(200):
            try:
                with connect(sock, None):
                    break
            except pymysql.OperationalError:
                if process.poll() is not None:
                    raise RuntimeError(log.read_text())
                sleep(0.1)
        else:
            raise RuntimeError(log.read_text())

        def script(path, db=DB):
            args = [client, "--no-defaults", "--protocol=SOCKET", f"--socket={sock}", "--user=root"]
            with path.open("rb") as source:
                subprocess.run(args + ([db] if db else []), stdin=source,
                               stdout=subprocess.DEVNULL, check=True, timeout=180)

        yield sock, script
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=60)


def install(sock, script, fixture):
    manifest = ROOT / "database/manifest.txt"
    for line in manifest.read_text().splitlines():
        path = ROOT / line.strip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if path.name == "00_create_database.sql":
            script(path, None)
        else:
            script(path)
        if path.name == "schema.sql":
            with connect(sock) as conn:
                load(conn, fixture)


def counts(conn):
    tables = query(conn, "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
                         "AND TABLE_TYPE = 'BASE TABLE' ORDER BY TABLE_NAME")
    return {table: query(conn, f"SELECT COUNT(*) FROM `{table}`")[0][0] for (table,) in tables}


def status(conn):
    return dict((name, int(value)) for name, value in
                query(conn, "SHOW GLOBAL STATUS WHERE Variable_name IN %s", (STATUSES,)))


def difference(after, before):
    return {name: value - before[name] for name, value in after.items()}


def round_ms(number):
    return round(number * 1000, 3)


def summarize(samples):
    ordered = sorted(samples)
    return {"n": len(ordered), "min_ms": round_ms(ordered[0]),
            "p50_ms": round_ms(statistics.median(ordered)),
            "p95_ms": round_ms(ordered[math.ceil(len(ordered) * .95) - 1]),
            "max_ms": round_ms(ordered[-1])}


def storage(conn):
    data_length, index_length = query(conn, "SELECT DATA_LENGTH, INDEX_LENGTH FROM information_schema.TABLES "
                                          "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'LoanRequest'")[0]
    pages = dict(query(conn, "SELECT index_name, stat_value FROM mysql.innodb_index_stats "
                             "WHERE database_name = DATABASE() AND LOWER(table_name) = 'loanrequest' "
                             "AND stat_name = 'size' ORDER BY index_name"))
    file_size, allocated = query(conn, "SELECT FILE_SIZE, ALLOCATED_SIZE FROM information_schema.INNODB_TABLESPACES "
                                      "WHERE NAME = CONCAT(DATABASE(), '/LoanRequest')")[0]
    return dict(clustered_bytes=data_length, secondary_bytes=index_length, pages_by_index=pages,
                tablespace_file_bytes=file_size, tablespace_allocated_bytes=allocated)


def verify(name, actual, expected):
    if actual != expected:
        raise AssertionError(f"{name}: exact ordered result differs (actual {len(actual)}, expected {len(expected)} rows)")


def read_block(sock, statements, expected):
    connect_barrier = Barrier(READERS, timeout=60)
    start_barrier = Barrier(READERS, timeout=180)

    def worker(worker_id):
        order = list(statements)
        rotate = worker_id % len(order)
        order = order[rotate:] + order[:rotate]
        samples = defaultdict(list)
        with connect(sock) as conn:
            connect_barrier.wait()
            for name in order:
                verify(name, query(conn, *statements[name]), expected[name])
            start_barrier.wait()
            start = perf_counter()
            for _ in range(ITERATIONS):
                for name in order:
                    before = perf_counter()
                    actual = query(conn, *statements[name])
                    samples[name].append(perf_counter() - before)
                    verify(name, actual, expected[name])
            elapsed = perf_counter() - start
        return samples, elapsed

    with ThreadPoolExecutor(max_workers=READERS) as pool:
        blocks = list(pool.map(worker, range(READERS)))
    return {name: [sample for block, _ in blocks for sample in block[name]] for name in statements}, max(
        elapsed for _, elapsed in blocks)


def write_block(conn):
    # Committed deadline changes over identical IDs. Each pair restores logical values.
    sql = """UPDATE LoanRequest FORCE INDEX (PRIMARY)
             SET FundingDeadlineAt = TIMESTAMPADD(MINUTE, %s, FundingDeadlineAt)
             WHERE RequestID BETWEEN 16001 AND %s"""
    elapsed = []
    before = status(conn)
    for _ in range(WRITE_PAIRS):
        for minutes in (15, -15):
            start = perf_counter()
            with conn.cursor() as cursor:
                cursor.execute("START TRANSACTION")
                affected = cursor.execute(sql, (minutes, 16_000 + WRITE_BATCH))
                if affected != WRITE_BATCH:
                    raise AssertionError(f"Expected {WRITE_BATCH} updated rows, got {affected}")
            conn.commit()
            elapsed.append(perf_counter() - start)
    return elapsed, difference(status(conn), before)


def benchmark(sock, script, fixture, output, seed):
    statements = {name: ((HERE / f"{file}.sql").read_text(), params)
                  for name, (file, params) in CASES.items()}
    combined = {arm: {"read": defaultdict(list), "write": []} for arm in ("A", "B")}
    blocks = []
    with connect(sock) as conn:
        volumes = counts(conn)
        for table in COLUMNS:
            if volumes[table] != len(fixture[table]):
                raise AssertionError(f"{table}: unexpected fixture count")
        total = sum(volumes[table] for table in COLUMNS)
        if total < 100_000:
            raise AssertionError(f"Only {total} scale fixture rows")
        settings = dict(query(conn, "SHOW GLOBAL VARIABLES WHERE Variable_name IN %s", (VARIABLES,)))
        expected = reference.results(fixture, CASES)
        for name, rows in expected.items():
            if not rows:
                raise AssertionError(f"{name}: unexpectedly empty")
            verify(name, query(conn, *statements[name]), rows)
        print(f"PASS upstream ODS manifest and {len(CASES)} independent Python result checks", flush=True)
        result_signatures = {
            name: {"rows": len(rows), "sha256": hashlib.sha256(
                json.dumps(rows, default=str, separators=(",", ":")).encode()).hexdigest()}
            for name, rows in expected.items()
        }
        deadline_sql = ("SELECT RequestID, FundingDeadlineAt FROM LoanRequest "
                        "WHERE RequestID BETWEEN 16001 AND %s ORDER BY RequestID")
        deadline_params = (16_000 + WRITE_BATCH,)
        original_deadlines = query(conn, deadline_sql, deadline_params)
        current = "A"
        funding_default_checks = 0
        for num, arm in enumerate(("A", "B", "B", "A"), 1):
            ddl_ms = None
            if arm != current:
                start = perf_counter()
                script(HERE / ("add_index.sql" if arm == "B" else "drop_index.sql"))
                ddl_ms = round_ms(perf_counter() - start)
                current = arm
            analyzed = query(conn, "ANALYZE TABLE `User`, LoanRequest, RequestEvaluation, FundingCommitment, "
                                   "Loan, Installment, Repayment, RepaymentAllocation")
            if any(level in ("error", "warning") for _, _, level, _ in analyzed):
                raise AssertionError(f"Unable to refresh optimizer statistics: {analyzed}")
            snapshot = storage(conn)
            if ("ix_scale_funding_deadline" in snapshot["pages_by_index"]) != (arm == "B"):
                raise AssertionError(f"Index presence differs from arm {arm}: {snapshot}")
            measured = {
                name: (sql.replace("/* access_path */", "FORCE INDEX (ix_scale_funding_deadline)")
                       if arm == "B" else sql, params)
                for name, (sql, params) in statements.items()
            }
            counters_before = status(conn)
            samples, wall = read_block(sock, measured, expected)
            read_status = difference(status(conn), counters_before)
            for name, timings in samples.items():
                combined[arm]["read"][name].extend(timings)
            if num in (1, 2):
                with (output / f"plans-{arm}.txt").open("w") as plans:
                    for name, (sql, params) in measured.items():
                        tree = query(conn, "EXPLAIN ANALYZE " + sql, params)[0][0]
                        if name.startswith("funding"):
                            actual_index = "on q using ix_scale_funding_deadline" in tree
                            if actual_index != (arm == "B"):
                                raise AssertionError(f"{name}: unexpected index use in arm {arm}\n{tree}")
                        plans.write(f"=== {name} ===\n{tree}\n")
                        if arm == "B" and name.startswith("funding"):
                            natural_sql, _ = statements[name]
                            natural = query(conn, "EXPLAIN ANALYZE " + natural_sql, params)[0][0]
                            plans.write(f"=== {name} (index present, default optimizer) ===\n{natural}\n")
                            verify(name, query(conn, natural_sql, params), expected[name])
                            funding_default_checks += 1
            write, write_status = write_block(conn)
            verify("restored deadlines", query(conn, deadline_sql, deadline_params), original_deadlines)
            for name, statement in statements.items():
                verify(name, query(conn, *statement), expected[name])
            combined[arm]["write"].extend(write)
            blocks.append(dict(arm=arm, index_ddl_ms=ddl_ms, storage=snapshot, read_wall_ms=round_ms(wall),
                               read={name: summarize(timings) for name, timings in samples.items()},
                               read_status_delta=read_status, write=summarize(write),
                               write_status_delta=write_status))
            print(f"PASS block {num} ({arm}): exact ordered rows for {sum(map(len, samples.values()))} reads; "
                  f"{len(write)} committed writes of {WRITE_BATCH} rows", flush=True)
    evidence = dict(seed=seed, fixture_rows=total, fixture_tables=list(COLUMNS), all_table_rows=volumes,
                    server_settings=settings, host=platform.platform(), cpu_count=os.cpu_count(),
                    python=platform.python_version(), pymysql=importlib.metadata.version("PyMySQL"),
                    readers=READERS, iterations_per_reader_per_block=ITERATIONS,
                    write_transactions_per_block=2 * WRITE_PAIRS, rows_per_write=WRITE_BATCH,
                    parameters={name: params for name, (_, params) in CASES.items()},
                    exact_full_result_checks=READERS * (ITERATIONS + 1) * len(CASES) * len(blocks)
                    + len(CASES) * (len(blocks) + 1) + funding_default_checks,
                    result_signatures=result_signatures, blocks=blocks,
                    summary={arm: {"read": {name: summarize(samples) for name, samples in data["read"].items()},
                                   "write": summarize(data["write"])} for arm, data in combined.items()})
    (output / "results.json").write_text(json.dumps(evidence, default=str, indent=2) + "\n")
    print(f"PASS {total:,} fixture rows; full results matched across A/B/B/A; all Python reference results matched.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="A new directory for result files")
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    args.output.mkdir()
    fixture = generate(args.seed)
    with tempfile.TemporaryDirectory(prefix="cs437-scale-db-", dir="/tmp") as directory:
        with server(Path(directory)) as (sock, script):
            install(sock, script, fixture)
            benchmark(sock, script, fixture, args.output, args.seed)


if __name__ == "__main__":
    main()
