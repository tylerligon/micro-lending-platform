"""Capture or compare the executable ERD against a disposable installed release."""
import argparse
from collections import defaultdict
from difflib import unified_diff
from itertools import islice
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from executable_model import ANALYTICS, PAGES, notes_for, page_tables, references
from export_svg import export

DIAGRAMS = Path(__file__).resolve().parents[1]
REPO = DIAGRAMS.parents[1]
CATALOGUE = DIAGRAMS / "executable-model.json"
GUIDE = DIAGRAMS.parent / "Executable_Data_Model.md"
DRAWIO = "Micro_Lending_ERD.drawio"
sys.path.insert(0, str(REPO))


def query(source, sql, params=None):
    result = source.execute(sql, params) if params else source.execute(sql)
    return (source if isinstance(result, int) else result).fetchall()


def add_key(table, kind, cols, foreign=None):
    if kind == "PRIMARY KEY":
        table["primary_key"] = cols
    elif kind == "UNIQUE":
        table["unique_keys"].append(cols)
    else:
        table["foreign_keys"].append(dict(columns=cols, **foreign))


def catalogue_entry(kind):
    return dict(kind=kind, columns=[], primary_key=[], unique_keys=[], foreign_keys=[], reads=[])


def sorted_keys(tables):
    for table in tables.values():
        table["unique_keys"].sort()
        table["foreign_keys"].sort(key=lambda fk: (fk["columns"], fk["store"], fk["table"], fk["references"]))
        table["reads"].sort()
    return dict(sorted(tables.items(), key=lambda item: item[0].casefold()))


def mysql_catalogue(cursor, schema, aliases, store):
    canonical = {object_id.split(".")[1].casefold(): object_id.split(".")[1]
                 for object_id in ANALYTICS if object_id.startswith(store + ".")}

    def name_for(name):
        return canonical.get(name.casefold(), name)

    tables = {}
    for name, kind in query(cursor, """
        SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES
        WHERE TABLE_SCHEMA=%s AND TABLE_TYPE IN ('BASE TABLE', 'VIEW')
    """, (schema,)):
        tables[name_for(name)] = catalogue_entry("table" if kind == "BASE TABLE" else "view")

    for name, column, data_type, nullable, generated in query(cursor, """
        SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, GENERATION_EXPRESSION
        FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s ORDER BY ORDINAL_POSITION
    """, (schema,)):
        tables[name_for(name)]["columns"].append(dict(
            name=column, type=data_type, nullable=nullable == "YES", generated=bool(generated)))

    keys = defaultdict(list)
    for name, constraint, kind, column, parent_schema, parent, parent_column, delete, update in query(cursor, """
        SELECT k.TABLE_NAME, k.CONSTRAINT_NAME, t.CONSTRAINT_TYPE, k.COLUMN_NAME,
               k.REFERENCED_TABLE_SCHEMA, k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME,
               r.DELETE_RULE, r.UPDATE_RULE
        FROM information_schema.KEY_COLUMN_USAGE k
        JOIN information_schema.TABLE_CONSTRAINTS t
          ON t.CONSTRAINT_SCHEMA=k.CONSTRAINT_SCHEMA AND t.TABLE_NAME=k.TABLE_NAME
         AND t.CONSTRAINT_NAME=k.CONSTRAINT_NAME
        LEFT JOIN information_schema.REFERENTIAL_CONSTRAINTS r
          ON r.CONSTRAINT_SCHEMA=k.CONSTRAINT_SCHEMA AND r.TABLE_NAME=k.TABLE_NAME
         AND r.CONSTRAINT_NAME=k.CONSTRAINT_NAME
        WHERE k.TABLE_SCHEMA=%s AND t.CONSTRAINT_TYPE IN ('PRIMARY KEY','UNIQUE','FOREIGN KEY')
        ORDER BY k.ORDINAL_POSITION
    """, (schema,)):
        keys[name_for(name), constraint, kind, parent_schema, parent, delete, update].append((column, parent_column))

    for (name, _, kind, parent_schema, parent, delete, update), pairs in keys.items():
        cols, parent_cols = map(list, zip(*pairs))
        add_key(tables[name], kind, cols, dict(
            store=aliases.get(parent_schema, parent_schema), table=parent,
            references=parent_cols, delete=delete, update=update))

    # MySQL can lowercase names in view definitions on case-insensitive installations.
    # Catalog usage identifies dependencies without comparing platform-specific SQL text.
    for view, referenced_schema, table in query(cursor, """
        SELECT VIEW_NAME, TABLE_SCHEMA, TABLE_NAME
        FROM information_schema.VIEW_TABLE_USAGE WHERE VIEW_SCHEMA=%s
    """, (schema,)):
        prefix = aliases.get(referenced_schema, referenced_schema)
        tables[name_for(view)]["reads"].append(f"{prefix}.{table.casefold()}")
    return sorted_keys(tables)


def duckdb_catalogue(connection):
    tables = {}
    for name, kind in query(connection, """
        SELECT table_name, table_type FROM information_schema.tables
        WHERE table_catalog=current_database() AND table_schema=current_schema()
    """):
        tables[name] = catalogue_entry("table" if kind == "BASE TABLE" else "view")
    for name, column, data_type, nullable, generated in query(connection, """
        SELECT table_name, column_name, data_type, is_nullable, is_generated FROM information_schema.columns
        WHERE table_catalog=current_database() AND table_schema=current_schema() ORDER BY ordinal_position
    """):
        tables[name]["columns"].append(dict(
            name=column, type=data_type, nullable=nullable == "YES", generated=generated == "ALWAYS"))
    for name, kind, cols, parent, parent_cols in query(connection, """
        SELECT table_name, constraint_type, constraint_column_names, referenced_table, referenced_column_names
        FROM duckdb_constraints()
        WHERE database_name=current_database() AND schema_name=current_schema()
          AND constraint_type IN ('PRIMARY KEY','UNIQUE','FOREIGN KEY')
    """):
        add_key(tables[name], kind, cols, dict(
            store="warehouse", table=parent, references=parent_cols, delete="NO ACTION", update="NO ACTION"))
    return sorted_keys(tables)


def contract(catalogue, cursor, aliases):
    from reporting.load_quarterly import ACTIVATION, MEASURES, REPAYMENT

    for qualified, (expected, _, _) in ANALYTICS.items():
        store, name = qualified.split(".")
        table = catalogue[store][name]
        columns = [column["name"] for column in table["columns"]]
        if table["kind"] == "table":
            if list(expected) != table["primary_key"]:
                raise ValueError(f"{qualified} grain changed: expected {expected}, installed {table['primary_key']}")
            continue
        if tuple(columns[:len(expected)]) != expected:
            raise ValueError(f"{qualified} grain projection changed: {columns}")
        schema = next(schema for schema, alias in aliases.items() if alias == store)
        key_sql = ", ".join(quote(key) for key in expected)
        null_sql = " OR ".join(f"{quote(key)} IS NULL" for key in expected)
        source = f"{quote(schema)}.{quote(name)}"
        if query(cursor, f"SELECT 1 FROM {source} GROUP BY {key_sql} HAVING COUNT(*)>1 OR {null_sql} LIMIT 1"):
            raise ValueError(f"{qualified} contains a duplicate or NULL grain key")

    for fact, view, lineage in (
        (ACTIVATION, "QuarterlyActivation", ["ods.loan", "ods.loanrequest"]),
        (REPAYMENT, "QuarterlyRepayment", ["ods.repayment"]),
    ):
        expected = fact.columns.split(", ")
        for table in (catalogue["ods"][view], catalogue["warehouse"][fact.target]):
            if [column["name"] for column in table["columns"]] != expected:
                raise ValueError(f"{fact.target} loader projection differs from its model")
            if table["columns"][-1]["type"].replace(" ", "").casefold() != "decimal(18,0)":
                raise ValueError(f"{fact.target} no longer stores exact 18-digit cents")
        if catalogue["ods"][view]["reads"] != lineage:
            raise ValueError(f"{view} lineage changed; review the documented source and grain")

    pub = catalogue["publication"]["PublishedQuarterly"]
    if pub["reads"] != ["publication.quarterlypublication", "publication.quarterlytotals"]:
        raise ValueError("PublishedQuarterly lineage changed")
    expected = ["quarter", *MEASURES.split(", ")]
    if [c["name"] for c in pub["columns"]] != [*expected, "batch_id", "source_cutoff"]:
        raise ValueError("PublishedQuarterly no longer exposes the loader measures and publication metadata")
    reporting = next(schema for schema, alias in aliases.items() if alias == "publication")
    checks = query(cursor, """
        SELECT cc.CHECK_CLAUSE
        FROM information_schema.TABLE_CONSTRAINTS tc
        JOIN information_schema.CHECK_CONSTRAINTS cc USING (CONSTRAINT_SCHEMA, CONSTRAINT_NAME)
        WHERE tc.TABLE_SCHEMA=%s AND tc.TABLE_NAME='QuarterlyPublication'
          AND tc.CONSTRAINT_TYPE='CHECK' AND tc.ENFORCED='YES'
    """, (reporting,))
    enforced = {re.sub(r"[`\s()]", "", clause).casefold() for clause, in checks}
    if not {"singleton=1", "batch_idisnull=source_cutoffisnull"} <= enforced:
        raise ValueError("QuarterlyPublication no longer enforces the singleton and paired metadata")
    if query(cursor, f"SELECT singleton FROM {quote(reporting)}.QuarterlyPublication") != ((1,),):
        raise ValueError("QuarterlyPublication must have its seeded singleton row")

    if catalogue["warehouse"]["batches"]["unique_keys"] != [["batch_id"]]:
        raise ValueError("Batch ID is no longer the warehouse's alternate key")


def quote(identifier):
    return "`" + identifier.replace("`", "``") + "`"


def markdown(catalogue):
    baseline = json.loads((DIAGRAMS / "model.json").read_text())
    out = [
        "# Executable data model", "",
        "The [editable draw.io model](diagrams/Micro_Lending_ERD.drawio) includes the original lending design and",
        "the physical sheets below. The [schema catalogue](diagrams/executable-model.json) records ordered",
        "columns, installed types, nullability, generated flags, primary and unique keys, foreign keys, and",
        "MySQL view dependencies. FK counts below describe what the database enforces. Grain and lineage notes",
        "also describe links handled by procedures, capture triggers, and the quarterly loader.", "",
        "| Store | Tables | Table columns | FKs | Views |", "| --- | ---: | ---: | ---: | ---: |",
    ]
    for store, label in (("ods", "Lending MySQL ODS"), ("warehouse", "Reporting DuckDB"), ("publication", "Reporting MySQL publication")):
        entries = catalogue[store].values()
        base = [entry for entry in entries if entry["kind"] == "table"]
        columns = sum(len(entry["columns"]) for entry in base)
        fks = sum(len(entry["foreign_keys"]) for entry in base)
        out.append(f"| {label} | {len(base)} | {columns} | {fks} | {len(entries) - len(base)} |")

    out.extend([
        "", "The evaluator's separate build registry has its own lifecycle. Its source is",
        "[build/release_registry.sql](../build/release_registry.sql). This inventory covers the three application stores.",
        "", "## Row grains across stores", "",
        "Lending reads the two approval-limited quarterly views and the change journal at one consistent ODS",
        "cutoff. Reporting loads the two independent fact grains and aggregates them by UTC event quarter",
        "using a union of measures to avoid multiplying amounts. The publication transaction installs the verified",
        "quarter rows and advances their common cutoff together.",
        "[Lending extract](../app/ods_snapshot.py) · [Warehouse and publisher](../reporting/load_quarterly.py)",
        "", "| Object | Row grain and data flow |", "| --- | --- |",
    ])
    for qualified, (keys, grain, relationships) in ANALYTICS.items():
        key_text = f" Grain columns `({', '.join(keys)})`." if keys else ""
        out.append(f"| `{qualified}` | {grain}{key_text} {' '.join(relationships)} |")
    out.extend([
        "",
        "The quarterly facts use exact integer cents. ODS IDs, loader batch references, and the publication token",
        "cross store boundaries through the extract or publisher contract. The FK inventory below lists the",
        "constraints the stores enforce.", "",
    ])

    for page_id, title, svg, store in PAGES:
        out.extend([f"## {title}", "", f"[Open the SVG sheet](diagrams/{svg})", "",
                    "| Object | Primary key | Additional unique keys |", "| --- | --- | --- |"])
        tables = page_tables(catalogue, baseline, page_id, store)
        for name, table in tables.items():
            pk = "(" + ", ".join(table["primary_key"]) + ")" if table["primary_key"] else "—"
            unique = " · ".join("(" + ", ".join(key) + ")" for key in table["unique_keys"]) or "—"
            label = f"`{name}` (view)" if table["kind"] == "view" else f"`{name}`"
            out.append(f"| {label} | {pk} | {unique} |")
        out.append("")
        fks = [(name, relation, counts) for name, table in tables.items() for relation, counts in references(table, store)]
        if fks:
            out.extend(["| Child | Enforced reference | Cardinality and actions |", "| --- | --- | --- |"])
            out.extend(f"| `{name}` | {relation} | {counts} |" for name, relation, counts in fks)
            out.append("")
        reads = [(name, table["reads"]) for name, table in tables.items() if table["reads"]]
        if reads:
            out.extend(["| View | Direct dependencies |", "| --- | --- |"])
            out.extend(f"| `{name}` | {', '.join(f'`{dep}`' for dep in dependencies)} |" for name, dependencies in reads)
            out.append("")
        for name, table in tables.items():
            if store == "ods" and not name.endswith("History") and f"ods.{name}" not in ANALYTICS:
                notes = notes_for(store, name, table)
                if notes:
                    out.append(f"- **{name}** {' '.join(notes)}")
        if page_id == "ods-history":
            out.extend([
                "History rows have independent `HistoryID` keys and typed business fields. The unique",
                "`OpenMarker` key permits one open version per business key. The capture code records validity",
                "periods, previous version IDs, correlation, and attribution. Historical business and actor IDs",
                "can outlive live rows. The render lists declared FKs wherever they exist.",
                "[Temporal history contract](evidence/temporal-history.md)", "",
            ])
        if out[-1]:
            out.append("")
    out.extend(["## Verification", "", "See the [build and refresh commands](ERD.md#verify-the-executable-model).", ""])
    return "\n".join(out)


def match(path, expected):
    actual = path.read_bytes() if path.exists() else b""
    if actual != expected:
        differences = unified_diff(actual.decode().splitlines(), expected.decode().splitlines(), n=2,
                                   fromfile=str(path.name), tofile="installed or regenerated")
        raise ValueError(f"{path.name} is missing or stale\n" + "\n".join(islice(differences, 60)))


def main():
    import duckdb
    import pymysql
    from reporting.load_quarterly import SCHEMA

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True, help="Unix socket of the disposable MySQL server")
    parser.add_argument("--user", default="root", help="MySQL account with full schema metadata visibility")
    parser.add_argument("--ods", default="micro_lending_dev", help="Installed ODS schema")
    parser.add_argument("--publication", default="micro_lending_reporting", help="Installed publication schema")
    parser.add_argument("--warehouse", type=Path, help="Read an evaluator-built DuckDB file; default runs loader DDL in memory")
    parser.add_argument("--refresh", action="store_true", help="Rewrite catalogue, Markdown, draw.io and SVG artifacts")
    args = parser.parse_args()
    if args.ods == args.publication:
        parser.error("ODS and publication must name separate schemas")
    aliases = {args.ods: "ods", args.publication: "publication"}
    with pymysql.connect(unix_socket=args.socket, user=args.user,
                         password=os.environ.get("SCHEMA_MODEL_MYSQL_PASSWORD", ""),
                         charset="utf8mb4") as mysql, mysql.cursor() as cursor:
        with duckdb.connect(str(args.warehouse) if args.warehouse is not None else ":memory:",
                            read_only=args.warehouse is not None) as warehouse:
            if args.warehouse is None:
                warehouse.execute(SCHEMA)
            catalogue = {store: mysql_catalogue(cursor, schema, aliases, store) for schema, store in aliases.items()}
            catalogue["warehouse"] = duckdb_catalogue(warehouse)
        contract(catalogue, cursor, aliases)

    data = (json.dumps(catalogue, indent=2, ensure_ascii=False) + "\n").encode()
    guide = markdown(catalogue).encode()
    if args.refresh:
        CATALOGUE.write_bytes(data)
        GUIDE.write_bytes(guide)
    else:
        match(CATALOGUE, data)
        match(GUIDE, guide)

    with TemporaryDirectory() as temp:
        work = Path(temp)
        (work / "model.json").write_bytes((DIAGRAMS / "model.json").read_bytes())
        subprocess.run([sys.executable, str(DIAGRAMS / "tools/build_erd.py"), "--output-dir", temp], check=True)
        for path in [work / DRAWIO, *export(work / DRAWIO)]:
            target = DIAGRAMS / path.name
            if args.refresh:
                target.write_bytes(path.read_bytes())
            else:
                match(target, path.read_bytes())
    for store, tables in catalogue.items():
        base = [t for t in tables.values() if t["kind"] == "table"]
        cols = sum(len(t["columns"]) for t in base)
        fks = sum(len(t["foreign_keys"]) for t in base)
        print(f"{store}: {len(base)} tables, {cols} table columns, {fks} FKs, {len(tables) - len(base)} views")
    print("Verified analytical keys, fact projections, MySQL view grain and lineage, catalogue, Markdown, draw.io and SVGs.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error)) from error
