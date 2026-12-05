"""Verify and record the populated evaluator upgrade from the December 5 handback."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from uuid import uuid4

import duckdb

from object_versions import (
    FORMAT, ODS, REPORT, VersionError, deserialize, install_registry, literal, mysql,
    record_sql, serialize, snapshot, write_json,
)

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = "c966c71c7216553e0d2cf028de0af9ee140c5454"
MIGRATION = "build/upgrade_reference_domains.sh"


def checked_command(command, *, timeout=20):
    return subprocess.run(command, cwd=ROOT, timeout=timeout, check=True,
                          capture_output=True, text=True).stdout.strip()


def check_release_args(tag, sha):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", tag):
        raise VersionError("Use an exact local release tag.")
    git = ["git", "--no-replace-objects"]
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha) or any(
        checked_command([*git, "rev-parse", "--verify", ref]) != sha
        for ref in ("HEAD", f"refs/tags/{tag}^{{commit}}")
    ) or sha == PREDECESSOR:
        raise VersionError("The tag, expected commit and checkout must identify the same successor.")
    if checked_command([*git, "status", "--porcelain=v1"]):
        raise VersionError("The upgrade requires a clean release checkout.")


def file_hash(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def verify_source(warehouse):
    source = mysql("SELECT @@server_uuid").strip()
    with duckdb.connect(str(warehouse), read_only=True) as con:
        lineage = con.execute("SELECT DISTINCT source_uuid, source_schema FROM batches").fetchall()
    if lineage != [(source, ODS)]:
        raise VersionError("The supplied warehouse does not belong to this populated evaluator.")
    return source


def start_sql(run, tag, commit, source):
    # Serialize candidates on the passed predecessor row. A failed or abandoned
    # upgrade may have autocommitted DDL, so require recovery before another attempt.
    return f"""
        START TRANSACTION;
        SET @prior=NULL;
        SELECT b.BuildRunID INTO @prior FROM build_admin.BuildRun b
          WHERE b.TargetSchema={literal(ODS)} AND b.ResolvedCommit={literal(PREDECESSOR)}
            AND b.Outcome='passed' AND JSON_UNQUOTE(JSON_EXTRACT(
                b.EnvironmentManifest,'$.server_uuid'))={literal(source)}
            AND (SELECT COUNT(*) FROM build_admin.StoreVersion s
                 WHERE s.BuildRunID=b.BuildRunID AND s.ReleaseCommit=b.ResolvedCommit)=3
          ORDER BY b.FinishedAt DESC LIMIT 1 FOR UPDATE;
        INSERT INTO build_admin.BuildRun
        SELECT 0x{run},{literal(tag)},{literal(commit)},{literal(ODS)},UTC_TIMESTAMP(6),NULL,'running',
               JSON_OBJECT('installer_account',USER(),'server_uuid',@@server_uuid,'upgrade',TRUE,
                           'previous_commit',{literal(PREDECESSOR)},'object_hash_format',{literal(FORMAT)})
        FROM DUAL WHERE @prior IS NOT NULL AND NOT EXISTS (
          SELECT 1 FROM build_admin.BuildRun
          WHERE TargetSchema={literal(ODS)}
            AND JSON_UNQUOTE(JSON_EXTRACT(EnvironmentManifest,'$.upgrade')) IN ('true','1')
        );
        SELECT ROW_COUNT();
        COMMIT;
    """


def outcome_sql(run, passed, error=None, warehouse_version=None, object_sql=""):
    outcome = "passed" if passed else "failed"
    digest = file_hash(ROOT / MIGRATION)
    safe_error = literal(error) if error else "NULL"
    store_sql = ""
    if passed:
        store_sql = """INSERT INTO build_admin.StoreVersion
            SELECT BuildRunID, v.store, v.engine, ResolvedCommit, UTC_TIMESTAMP(6)
            FROM build_admin.BuildRun JOIN (SELECT """ +             f"{literal(ODS)} store, VERSION() engine UNION ALL SELECT {literal(REPORT)}, VERSION() " +             f"UNION ALL SELECT 'warehouse.duckdb',{literal(warehouse_version)}) v WHERE BuildRunID=0x{run};"
    return f"""
        START TRANSACTION;
        INSERT INTO build_admin.BuildStep
        SELECT BuildRunID, 1,{literal(MIGRATION)},0x{digest},StartedAt,UTC_TIMESTAMP(6),'{outcome}',{safe_error}
        FROM build_admin.BuildRun WHERE BuildRunID=0x{run};
        {object_sql}
        {store_sql}
        UPDATE build_admin.BuildRun SET Outcome='{outcome}', FinishedAt=UTC_TIMESTAMP(6)
          WHERE BuildRunID=0x{run} AND Outcome='running';
        COMMIT;
    """


def run_migration():
    # Pin the same evaluator schema, installer login and least-privilege principal
    # used by the object reader. Drop a separately supplied command user override.
    env = {**os.environ, "MYSQL_DATABASE": ODS, "LENDING_MYSQL_USER": "console_operator"}
    env.pop("MYSQL_ADMIN_USER", None)
    with subprocess.Popen(["bash", MIGRATION], cwd=ROOT, env=env, start_new_session=True,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            if process.wait(timeout=120):
                raise VersionError("The migration stopped. Check the migration and recover from backup before retry.")
        except (KeyboardInterrupt, subprocess.TimeoutExpired):
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            raise


def execute(args, run):
    started = False
    phase = "preflight"
    try:
        check_release_args(args.tag, args.commit)
        expected = deserialize(args.reference, args.commit)
        source = verify_source(args.warehouse)
        old_warehouse = file_hash(args.warehouse)
        if mysql(start_sql(run, args.tag, args.commit, source)).strip() != "1":
            raise VersionError("Expected the passed predecessor and no prior versioned upgrade attempt.")
        started = True
        phase = "capture-prior"
        before = snapshot(args.warehouse)
        write_json(args.output / "objects-before.json", serialize(PREDECESSOR, before))
        phase = "apply"
        run_migration()
        phase = "verify"
        after = snapshot(args.warehouse)
        write_json(args.output / "objects-after.json", serialize(args.commit, after))
        drift = sorted(key for key in after.keys() | expected.keys() if after.get(key) != expected.get(key))
        if drift:
            write_json(args.output / "object-differences.json", [dict(
                store=key[0], schema=key[1], kind=key[2], name=key[3],
                expected=expected.get(key), observed=after.get(key)) for key in drift])
            raise VersionError("Installed definitions differ from the verified clean successor.")
        if file_hash(args.warehouse) != old_warehouse:
            raise VersionError("The warehouse changed during the offline ODS upgrade.")
        with duckdb.connect(str(args.warehouse), read_only=True) as warehouse:
            version = warehouse.execute("SELECT version()").fetchone()[0]
        phase = "register"
        install_registry()
        mysql(outcome_sql(run, True, warehouse_version=version, object_sql=record_sql(run, before, after)))
        return "passed", phase, None
    except (VersionError, OSError, ValueError, KeyError, TypeError, duckdb.Error, KeyboardInterrupt,
            subprocess.SubprocessError) as exc:
        detail = str(exc) + " " if isinstance(exc, VersionError) else ""
        error = ("Upgrade stopped during " + phase + ". " + detail +
                 ("Inspect prior and current state before retry. MySQL DDL may have committed."
                  if started else "Verify the exact release, warehouse and passed predecessor before retry."))
        if started:
            try:
                mysql(outcome_sql(run, False, error=error))
            except (VersionError, OSError, ValueError, subprocess.SubprocessError):
                error += " The run could not be finalized in MySQL."
        return "failed", phase, error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("commit")
    parser.add_argument("warehouse", type=Path)
    parser.add_argument("reference", type=Path, help="object-versions.json from a verified clean successor build")
    parser.add_argument("output", type=Path, help="new private output directory outside the checkout")
    args = parser.parse_args()
    args.output = args.output.resolve()
    if args.output.is_relative_to(ROOT):
        parser.error("Place output outside the checked-out source.")
    os.umask(0o077)
    args.output.mkdir(mode=0o700, exist_ok=False)
    run = uuid4().hex
    evidence = {"run": run, "predecessor": PREDECESSOR}
    write_json(args.output / "upgrade-started.json", evidence)
    outcome, phase, error = execute(args, run)
    write_json(args.output / "upgrade-record.json", {
        **evidence, "outcome": outcome, "stage": phase, "error": error,
    })
    if error:
        print(error, file=sys.stderr)
    else:
        print(f"Verified populated upgrade and recorded individual object versions ({run}).")
    return int(outcome != "passed")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    sys.exit(main())
