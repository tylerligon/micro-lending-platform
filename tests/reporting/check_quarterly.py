"""Compare normalized quarterly publication snapshots with hand-calculated results."""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROW_KEYS = {
    "activations": ("loan_id",),
    "repayments": ("loan_id", "repayment_number"),
    "quarters": ("quarter",),
}
MEASURES = ("activated_count", "funded_principal_cents", "repaid_principal_cents")
ROW_FIELDS = {
    "activations": (*ROW_KEYS["activations"], "event_at", "principal_cents"),
    "repayments": (*ROW_KEYS["repayments"], "event_at", "principal_cents"),
    "quarters": (*ROW_KEYS["quarters"], *MEASURES),
}
SNAPSHOT_FIELDS = {"source_cutoff", *ROW_FIELDS}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def utc(timestamp):
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone(timezone.utc)


def aggregate(selected_quarters, activations, repayments):
    quarters = {
        quarter: dict.fromkeys(MEASURES, 0) for quarter in selected_quarters
    }
    for facts, principal_measure in (
        (activations, "funded_principal_cents"),
        (repayments, "repaid_principal_cents"),
    ):
        for fact in facts:
            timestamp = utc(fact["event_at"])
            quarter = f"{timestamp.year}-Q{(timestamp.month - 1) // 3 + 1}"
            if quarter in quarters:
                quarters[quarter][principal_measure] += fact["principal_cents"]
                if principal_measure == "funded_principal_cents":
                    quarters[quarter]["activated_count"] += 1
    return [{"quarter": quarter, **values} for quarter, values in quarters.items()]


def model_snapshots(fixture):
    request_principal = {row["request_id"]: row["principal_cents"] for row in fixture["requests"]}
    sources = {
        "activations": [
            {
                "loan_id": loan["loan_id"],
                "principal_cents": request_principal[loan["request_id"]],
                "event_at": loan["activated_at"],
                "committed_at": loan["committed_at"],
            }
            for loan in fixture["loans"]
        ],
        "repayments": [
            {
                "loan_id": payment["loan_id"],
                "repayment_number": payment["repayment_number"],
                "principal_cents": payment["principal_cents"],
                "event_at": payment["posted_at"],
                "committed_at": payment["committed_at"],
            }
            for payment in fixture["repayments"]
        ],
    }
    snapshots = {}
    loaded = {name: {} for name in sources}
    for run in fixture["runs"]:
        cutoff = utc(run["source_cutoff"])
        after = utc(run["after"]) if run["after"] else None
        for name, rows in sources.items():
            for row in rows:
                committed_at = utc(row["committed_at"])
                if committed_at <= cutoff and (after is None or after < committed_at):
                    key = tuple(row[field] for field in ROW_KEYS[name])
                    loaded[name][key] = {field: value for field, value in row.items() if field != "committed_at"}
        activations = list(loaded["activations"].values())
        repayments = list(loaded["repayments"].values())
        snapshots[run["name"]] = {
            "source_cutoff": run["source_cutoff"],
            "activations": activations,
            "repayments": repayments,
            "quarters": aggregate(fixture["selected_quarters"], activations, repayments),
        }
    return snapshots


def index_rows(rows, name, label):
    indexed = {}
    approved = set(ROW_FIELDS[name])
    for row in rows:
        if row.keys() != approved:
            raise ValueError(f"{label} fields differ from the approved projection")
        key = tuple(row[field] for field in ROW_KEYS[name])
        if key in indexed:
            raise ValueError(f"{label} duplicate key {key}")
        indexed[key] = row
    return indexed


def verify_snapshots(actual, expected):
    if actual.keys() != expected.keys():
        raise ValueError(f"expected runs {list(expected)}, got {list(actual)}")
    for run, snapshot in expected.items():
        observed = actual[run]
        if observed.keys() != SNAPSHOT_FIELDS or snapshot.keys() != SNAPSHOT_FIELDS:
            raise ValueError(f"{run} snapshot fields differ from the approved projection")
        if observed["source_cutoff"] != snapshot["source_cutoff"]:
            raise ValueError(f"{run} source_cutoff expected {snapshot['source_cutoff']}, got {observed['source_cutoff']}")
        for name in ROW_KEYS:
            label = f"{run} {name}"
            wanted = index_rows(snapshot[name], name, label)
            found = index_rows(observed[name], name, label)
            if found.keys() != wanted.keys():
                raise ValueError(f"{label} expected keys {list(wanted)}, got {list(found)}")
            for key, row in wanted.items():
                for field, value in row.items():
                    reported = found[key][field]
                    if type(reported) is not type(value) or reported != value:
                        raise ValueError(f"{label} {key} {field} expected {value!r}, got {reported!r}")


def verify_corruptions(snapshots, expected):
    wrong_total = deepcopy(snapshots)
    wrong_total["incremental"]["quarters"][1]["repaid_principal_cents"] += 1

    duplicate_fact = deepcopy(snapshots)
    repayments = duplicate_fact["replay"]["repayments"]
    repayments.append(repayments[-1])

    duplicate_quarter = deepcopy(snapshots)
    quarters = duplicate_quarter["initial"]["quarters"]
    quarters.append(quarters[-1])

    extra_activation = deepcopy(snapshots)
    extra_activation["initial"]["activations"][0]["borrower_email"] = "fixture@example.invalid"

    missing_repayment = deepcopy(snapshots)
    del missing_repayment["initial"]["repayments"][0]["event_at"]

    extra_quarter = deepcopy(snapshots)
    extra_quarter["initial"]["quarters"][0]["borrower_id"] = 100

    extra_snapshot = deepcopy(snapshots)
    extra_snapshot["initial"]["private_notes"] = ["fixture note"]

    wrong_type = deepcopy(snapshots)
    wrong_type["initial"]["quarters"][0]["activated_count"] = True

    for corrupted, reason in (
        (extra_activation, "initial activations fields differ from the approved projection"),
        (missing_repayment, "initial repayments fields differ from the approved projection"),
        (extra_quarter, "initial quarters fields differ from the approved projection"),
        (extra_snapshot, "initial snapshot fields differ from the approved projection"),
        (wrong_type, "activated_count expected 1, got True"),
        (wrong_total, "expected 4113, got 4114"),
        (duplicate_fact, "replay repayments duplicate key (401, 2)"),
        (duplicate_quarter, "initial quarters duplicate key ('2026-Q3',)"),
    ):
        try:
            verify_snapshots(corrupted, expected)
        except ValueError as error:
            if reason not in str(error):
                raise
            print(f"PASS rejected {error}")
        else:
            raise ValueError(f"checker accepted corruption that should report {reason}")


def print_deltas(snapshots):
    for before, after in (("initial", "incremental"), ("incremental", "replay")):
        previous = {row["quarter"]: row for row in snapshots[before]["quarters"]}
        for row in sorted(snapshots[after]["quarters"], key=lambda entry: entry["quarter"]):
            quarter = row["quarter"]
            deltas = (row[field] - previous[quarter][field] for field in MEASURES)
            print(f"{before} -> {after} {quarter}", *(f"{delta:+d}" for delta in deltas))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("actual", nargs="?", type=Path, help="JSON export in the shape of expected.json")
    args = parser.parse_args()
    try:
        expected = read_json(HERE / "expected.json")
        if args.actual is None:
            snapshots = model_snapshots(read_json(HERE / "fixture.json"))
        else:
            snapshots = read_json(args.actual)
        verify_snapshots(snapshots, expected)
        print("PASS initial, incremental, and replay snapshots (exact cents, distinct fact keys, one row per quarter)")
        print("Deltas in order of activated count, funded cents, and repaid cents")
        print_deltas(snapshots)
        if args.actual is None:
            verify_corruptions(snapshots, expected)
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f"FAIL {error}\n")


if __name__ == "__main__":
    main()
