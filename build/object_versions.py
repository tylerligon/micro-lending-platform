"""Capture individual installed database object definitions without reading business rows."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import duckdb

ODS = "micro_lending_midterm_demo"
REPORT = "micro_lending_reporting"
FORMAT = "create-definition-v1"
ROOT = Path(__file__).resolve().parent
FIELDS = {
    "TABLE": "Create Table", "VIEW": "Create View", "PROCEDURE": "Create Procedure",
    "FUNCTION": "Create Function", "TRIGGER": "SQL Original Statement", "EVENT": "Create Event",
}


class VersionError(Exception):
    """A diagnostic suitable for the sanitized build log."""


def mysql(script, *, xml=False):
    args = [os.environ.get("MYSQL_BIN", "mysql"), "--no-defaults",
            "--login-path=" + os.environ["MYSQL_LOGIN_PATH"], "--protocol=SOCKET",
            "--socket=" + os.environ["MYSQL_UNIX_SOCKET"], "--connect-timeout=5",
            "--default-character-set=utf8mb4", "--local-infile=0", "--binary-mode"]
    args += ["--xml"] if xml else ["--batch", "--raw", "--skip-column-names"]
    result = subprocess.run(args, input=script, capture_output=True, text=True,
                            encoding="utf-8", timeout=40)
    if result.returncode:
        match = re.search(r"^ERROR (\d+) \(([A-Z0-9]{5})\)", result.stderr, re.MULTILINE)
        detail = f" MySQL error {match[1]} ({match[2]})." if match else ""
        raise VersionError("Object registry MySQL command failed." + detail)
    return result.stdout


def ident(value):
    return "`" + value.replace("`", "``") + "`"


def literal(value):
    return "CONVERT(0x" + value.encode("utf-8").hex() + " USING utf8mb4)" if value else "''"


def digest(parts):
    encoded = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def stable_table_ddl(ddl):
    # SHOW CREATE emits the current next AUTO_INCREMENT value as a table option.
    # Remove only that server-emitted option, keeping column attributes and comments.
    body, separator, options = ddl.rpartition("\n)")
    if separator:
        options = re.sub(r"^( ENGINE=\S+) AUTO_INCREMENT=\d+(?= |\n|$)", r"\1", options)
    return body + separator + options


def capture_mysql():
    schemas = ",".join(map(literal, (ODS, REPORT)))
    listing = mysql(f"""
        SELECT JSON_ARRAY(TABLE_SCHEMA, IF(TABLE_TYPE='VIEW','VIEW','TABLE'),TABLE_NAME,NULL)
            FROM information_schema.TABLES WHERE TABLE_SCHEMA IN ({schemas})
        UNION ALL SELECT JSON_ARRAY(ROUTINE_SCHEMA,ROUTINE_TYPE,ROUTINE_NAME,NULL)
            FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA IN ({schemas})
        UNION ALL SELECT JSON_ARRAY(TRIGGER_SCHEMA,'TRIGGER',TRIGGER_NAME,ACTION_ORDER)
            FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA IN ({schemas})
        UNION ALL SELECT JSON_ARRAY(EVENT_SCHEMA,'EVENT',EVENT_NAME,NULL)
            FROM information_schema.EVENTS WHERE EVENT_SCHEMA IN ({schemas});
    """)
    items = sorted(tuple(json.loads(line)) for line in listing.splitlines())
    keys = [item[:3] for item in items]
    if {schema for schema, _, _ in keys} != {ODS, REPORT} or len(set(keys)) != len(keys):
        raise VersionError("Expected unique object definitions in both MySQL schemas.")
    script = "SET SESSION sql_quote_show_create=1;\n"
    script += "".join(f"SHOW CREATE {kind} {ident(schema)}.{ident(name)};\n"
                      for schema, kind, name in keys)
    output = re.sub(r"<\?xml[^>]*\?>", "", mysql(script, xml=True))
    try:
        results = ET.fromstring("<results>" + output + "</results>").findall("resultset")
    except ET.ParseError as exc:
        raise VersionError("MySQL returned unreadable object-definition output.") from exc
    if len(results) != len(keys):
        raise VersionError("MySQL returned an incomplete definition inventory.")
    fingerprints = {}
    for item, result in zip(items, results, strict=True):
        schema, kind, name, action_order = item
        fields = {field.get("name"): field.text for field in result.findall("row/field")}
        definition = FIELDS[kind]
        if not fields.get(definition):
            raise VersionError("A MySQL object definition is missing or unreadable.")
        fields.pop("Created", None)
        if kind == "TRIGGER":
            fields["Action Order"] = action_order
        if kind == "TABLE":
            fields[definition] = stable_table_ddl(fields[definition])
        fingerprints[(schema, schema, kind, name)] = digest(fields)
    return fingerprints


def capture_warehouse(path):
    statements = {
        "TABLE": "duckdb_tables()", "VIEW": "duckdb_views()",
        "INDEX": "duckdb_indexes()", "SEQUENCE": "duckdb_sequences()",
    }
    fingerprints = {}
    with duckdb.connect(str(path), read_only=True) as con:
        for kind, function in statements.items():
            name_col = f"{kind.lower()}_name"
            query = f"SELECT schema_name, {name_col}, sql FROM {function} WHERE database_name=current_database()"
            for schema, name, definition in con.execute(query).fetchall():
                if not definition:
                    raise VersionError("A DuckDB object definition is missing or unreadable.")
                fingerprints[("warehouse.duckdb", schema, kind, name)] = digest(definition)
    if not fingerprints:
        raise VersionError("The DuckDB warehouse object inventory is empty.")
    return fingerprints


def snapshot(path):
    return capture_mysql() | capture_warehouse(path)


def serialize(commit, objects):
    return {"format": FORMAT, "commit": commit, "objects": [
        {"store": store, "schema": schema, "kind": kind, "name": name, "sha256": value}
        for (store, schema, kind, name), value in sorted(objects.items())
    ]}


def deserialize(path, commit):
    evidence = json.loads(path.read_text())
    if evidence["format"] != FORMAT or evidence["commit"] != commit:
        raise VersionError("The reference snapshot format or commit differs from the selected release.")
    records = evidence["objects"]
    objects = {
        tuple(item[key] for key in ("store", "schema", "kind", "name")): item["sha256"]
        for item in records
    }
    if not objects or len(objects) != len(records) or not all(
        re.fullmatch(r"[a-f0-9]{64}", value) for value in objects.values()
    ):
        raise VersionError("The object reference snapshot contains invalid definitions.")
    return objects


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def install_registry():
    mysql((ROOT / "object_version_registry.sql").read_text())


def record_sql(run, before, after):
    if not re.fullmatch(r"[a-f0-9]{32}", run):
        raise VersionError("Object versions require a valid build run ID.")
    def hash_sql(value):
        return "0x" + value if value else "NULL"
    values = ",\n".join(
        f"(0x{run},{','.join(map(literal, key))},{hash_sql(before.get(key))},"
        f"{hash_sql(after.get(key))},UTC_TIMESTAMP(6))"
        for key in sorted(before.keys() | after.keys())
    )
    return "INSERT INTO build_admin.BuildObjectVersion VALUES\n" + values + ";\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument("commit")
    parser.add_argument("warehouse", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        objects = snapshot(args.warehouse)
        write_json(args.output, serialize(args.commit, objects))
        install_registry()
        mysql(record_sql(args.run, {}, objects))
    except (VersionError, OSError, ValueError, KeyError, ET.ParseError,
            subprocess.TimeoutExpired, duckdb.Error):
        print("Unable to capture and register installed object definitions.", file=sys.stderr)
        return 1
    print(f"Recorded {len(objects)} installed object definitions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
