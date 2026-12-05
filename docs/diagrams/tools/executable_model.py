"""Page layout and reviewed row grains for the executable ERD sheets."""
from textwrap import wrap

PAGES = (
    ("ods-accounts", "ODS · Accounts and funding", "08-ods-accounts.svg", "ods"),
    ("ods-loans", "ODS · Loans and oversight", "09-ods-loans.svg", "ods"),
    ("ods-support", "ODS · Configuration and technical tables", "10-ods-support.svg", "ods"),
    ("ods-history", "ODS · Typed history", "11-ods-history.svg", "ods"),
    ("warehouse", "DuckDB · Quarterly warehouse", "12-duckdb-warehouse.svg", "warehouse"),
    ("publication", "MySQL · Quarterly publication", "13-mysql-publication.svg", "publication"),
)

# The physical key or view projection is checked live. The semantic grain and
# relationships below describe the behavior implemented by the extract/loader.
# Qualified names use stable store aliases, independently of installed schema names.
ANALYTICS = {
    "ods.QuarterlyActivation": (
        ("loan_id",), "One activation per loan.",
        ("Loan.LoanID identifies the activation. Loan.RequestID joins LoanRequest for principal.",
         "ActivatedAt supplies event_at. Principal × 100 supplies principal_cents."),
    ),
    "ods.QuarterlyRepayment": (
        ("loan_id", "repayment_number"), "One posted repayment per loan and repayment number.",
        ("Repayment supplies LoanID, RepaymentNumber and PostedAt.",
         "Amount × 100 supplies principal_cents. Allocation rows do not enter the fact."),
    ),
    "ods.QuarterlyChange": (
        ("change_id",), "One invalidation journal entry per change ID.",
        ("A zero repayment_number identifies an activation. Positive numbers identify repayments.",
         "Repeated keys and tombstones are retained. There is no FK to a live fact."),
    ),
    "warehouse.activations": (
        ("loan_id",), "One activation per loan.",
        ("Loaded from ods.QuarterlyActivation by loan_id at the Lending snapshot cutoff.",),
    ),
    "warehouse.repayments": (
        ("loan_id", "repayment_number"), "One posted repayment per loan and repayment number.",
        ("Loaded from ods.QuarterlyRepayment by (loan_id, repayment_number) at the same cutoff.",),
    ),
    "warehouse.batches": (
        ("batch_seq",), "One verified warehouse batch per batch sequence.",
        ("batch_id is the unique publication token. parent_id references the prior batch_id in loader logic.",
         "source_uuid, source_schema and source_cutoff identify the ODS snapshot."),
    ),
    "warehouse.seen_changes": (
        ("change_id",), "One processed ODS journal entry per change ID.",
        ("change_id copies ods.QuarterlyChange.change_id.",
         "batch_seq associates it with the first processing batch in batches."),
    ),
    "warehouse.batch_quarters": (
        ("batch_seq", "quarter"), "One selected UTC calendar quarter per verified batch.",
        ("batch_seq associates the row with batches. The loader independently aggregates the two fact grains.",
         "Counts and integer cents are stored with deltas against the preceding batch.",
         "A selected quarter without events has zero measures."),
    ),
    "warehouse.attempts": (
        (), "One append per loader outcome or stage observation.",
        ("There is no unique attempt identifier. batch_id may be a candidate that never reaches batches.",),
    ),
    "publication.QuarterlyPublication": (
        ("singleton",), "One publication control row, singleton = 1.",
        ("batch_id and source_cutoff identify the current warehouse batch and cutoff.",
         "Both are NULL until the first publication."),
    ),
    "publication.PublicationChange": (
        ("change_id",), "One committed publication mutation per change ID.",
        ("batch_id links the technical publisher, UTC time and changed quarter or control row.",),
    ),
    "publication.QuarterlyTotals": (
        ("quarter",), "One row per selected UTC quarter in the current published batch.",
        ("The publisher replaces this set from batch_quarters and updates QuarterlyPublication in one transaction.",
         "QuarterlyTotals carries no batch ID. The singleton supplies the shared publication metadata."),
    ),
    "publication.PublishedQuarterly": (
        ("quarter",), "One exposed row per selected quarter after publication.",
        ("Cross joins QuarterlyTotals with QuarterlyPublication where singleton = 1 and batch_id is present.",
         "Readers see common batch metadata on each visible row. Before publication the view is empty."),
    ),
}

ODS_NOTES = {
    "ControlChange": ("One entry per captured control-table mutation, with the row key, safe change images, technical account, correlation and UTC time.",),
    "BorrowerFormField": ("One form field per (FormCode, FieldCode). IndicatorCode selects a coded domain in application logic.",),
    "IndicatorValue": ("One configured choice per (IndicatorCode, ValueCode). Active codes gate new installment selections.",),
    "DashboardFinancialDay": ("One UTC day with activation and repayment revision counters.",),
    "DashboardSubmissionDay": ("One UTC day with a submission-page revision counter.",),
    "TemporalCoverage": ("Singleton baseline timestamp. History capture requires this prerequisite.",),
    "TemporalReaderBinding": ("Maps a dedicated MySQL reader account to its authorized application User.",),
}


def page_tables(catalogue, baseline, page_id, store):
    tables = catalogue[store]
    if store != "ods":
        return tables
    accounts, loans = (set(page["entities"]) for page in baseline["pages"][1:])
    history = {name for name in tables if name.endswith("History")}
    groups = {
        "ods-accounts": accounts,
        "ods-loans": loans,
        "ods-history": history,
        "ods-support": tables.keys() - accounts - loans - history,
    }
    return {name: tables[name] for name in tables if name in groups[page_id]}


def notes_for(store, name, table):
    analytic = ANALYTICS.get(f"{store}.{name}")
    if analytic:
        key, grain, notes = analytic
        if table["kind"] == "view":
            grain += f" Grain columns ({', '.join(key)})."
        return (grain, *notes)
    if store == "ods" and name.endswith("History") and table["primary_key"] == ["HistoryID"]:
        columns = {column["name"] for column in table["columns"]}
        if not {"PriorHistoryID", "ValidFrom", "ValidTo", "OpenMarker"} <= columns:
            return ()
        base = name.removesuffix("History")
        return (
            f"One typed {base} version or tombstone per HistoryID.",
            "PriorHistoryID links to the prior version in capture logic. Copied keys and actor IDs are retained.",
            "ValidFrom / ValidTo delimit coverage. The unique OpenMarker key allows one open version per business key.",
        )
    return ODS_NOTES.get(name, ())


def references(table, store):
    nullable = {c["name"] for c in table["columns"] if c["nullable"]}
    keys = [table["primary_key"], *table["unique_keys"]]
    for fk in table["foreign_keys"]:
        columns = fk["columns"]
        parent = fk["table"]
        if store != fk["store"]:
            parent = f"{fk['store']}.{parent}"
        child_to_parent = "0..1" if nullable.intersection(columns) else "1"
        parent_to_child = "0..1" if any(key and set(key) <= set(columns) for key in keys) else "0..N"
        yield (
            f"({', '.join(columns)}) → {parent} ({', '.join(fk['references'])})",
            f"EACH CHILD → PARENT {child_to_parent}   ·   EACH PARENT → CHILD {parent_to_child}"
            f"   ·   DELETE {fk['delete']}   ·   UPDATE {fk['update']}",
        )


def draw_pages(catalogue, baseline, page, banner, node, txt):
    """Append editable table cards using the same mxGraph layout helpers as the baseline."""
    width, card_width, row_height = 2520, 790, 26
    for page_id, title, _, store in PAGES:
        root = page(page_id, title, width, 1000)
        banner(root, page_id, title,
               "PK primary key · U unique group · FK enforced foreign key · G generated · ? nullable. "
               "Relationship notes describe capture, extraction and publication behavior.", width)
        heights = [150, 150, 150]
        for name, table in page_tables(catalogue, baseline, page_id, store).items():
            column = min(range(3), key=heights.__getitem__)
            x, y = 40 + column * 825, heights[column]
            base = f"{page_id}.{name}"
            primary = table["primary_key"]
            unique = table["unique_keys"]
            foreign = [fk["columns"] for fk in table["foreign_keys"]]
            details = ["PK  (" + ", ".join(primary) + ")" if primary else "No declared primary key"]
            details.extend(f"U{n}  ({', '.join(key)})" for n, key in enumerate(unique, 1))
            for n, (relation, counts) in enumerate(references(table, store), 1):
                details.extend((f"FK{n}  {relation}", counts))
            details.extend(notes_for(store, name, table))
            if table["reads"]:
                details.append("Reads " + ", ".join(table["reads"]))
            lines = [line for detail in details for line in wrap(detail, 91)]
            # Long MySQL enum signatures wrap while the complete type stays visible.
            types = [wrap(c["type"], 51, break_on_hyphens=False) for c in table["columns"]]
            rows_height = sum(row_height * len(parts) for parts in types)
            card_height = 82 + rows_height + len(lines) * 21 + 18
            node(root, base, "", x, y, card_width, card_height)
            node(root, base + ".header", "", 0, 0, card_width, 47, fill="#eef5f9", parent=base)
            txt(root, base + ".name", name, 14, 0, 665, 47, 22, True, parent=base)
            txt(root, base + ".kind", table["kind"].upper(), 671, 0, 105, 47, 14, True,
                align="right", parent=base)
            for label, left, size in (("Column", 14, 256), ("Installed type", 278, 411), ("Flags", 695, 81)):
                txt(root, base + ".label." + label, label, left, 49, size, 30, 14, True, parent=base)
            offset = 82
            for index, (col, parts) in enumerate(zip(table["columns"], types)):
                col_name = col["name"]
                col_id = base + ".column." + col_name
                height = row_height * len(parts)
                flags = ["PK"] if col_name in primary else []
                flags += [f"U{n}" for n, key in enumerate(unique, 1) if col_name in key]
                flags += [f"FK{n}" for n, key in enumerate(foreign, 1) if col_name in key]
                flags += [flag for field, flag in (("nullable", "?"), ("generated", "G")) if col[field]]
                node(root, col_id, "", 0, offset, card_width, height, stroke="none",
                     fill="#f5f8fb" if index % 2 == 0 else "white", parent=base)
                txt(root, col_id + ".name", col_name, 14, 0, 256, height, 14, parent=col_id)
                txt(root, col_id + ".type", "\n".join(parts), 278, 0, 411, height, 14, parent=col_id)
                txt(root, col_id + ".flags", "\n".join(wrap(" ".join(flags), 12)), 695, 0, 81, height,
                    10, parent=col_id)
                offset += height
            txt(root, base + ".details", "\n".join(lines), 14, offset + 5, 762, len(lines) * 21,
                14, parent=base)
            heights[column] = y + card_height + 32
        yield max(heights) + 8
