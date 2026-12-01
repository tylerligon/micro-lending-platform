# Quarterly reporting fixture

This fictional fixture checks the data assertions for FR-41, FR-42, AC-38 and AC-39 against [FRD §10.2](../../docs/Functional_Requirements_Document.md#102-quarterly-reporting-database). It uses Python 3.9+ and the standard library. From the repository root, run:

```sh
python3 tests/reporting/check_quarterly.py
```

[fixture.json](fixture.json) records the source rows, selected quarters, and three run windows. The local model uses the simulated commit times to choose visible facts and uses the business-event times to place them into UTC quarters. [expected.json](expected.json) contains the independently calculated snapshots. The amounts below are simulated principal in exact integer cents.

| Selected UTC quarter | Activated loans, all runs | Funded cents, all runs | Repaid cents, initial | Repaid cents, incremental | Repaid cents, replay |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2026-Q1 | 1 | 12,549 | 0 | 0 | 0 |
| 2026-Q2 | 0 | 0 | 2,345 | 4,113 | 4,113 |
| 2026-Q3 | 0 | 0 | 0 | 0 | 0 |

- Lenders 301 and 302 apply 5,001 and 7,548 cents to request 201. Loan 401 activates on March 31 at 23:59:59.999999 UTC and contributes the request's 12,549 cents once to Q1. The activation commits just after midnight on April 1, so grouping on commit time would move it to the wrong quarter.
- Repayment `(401, 1)` posts at April 1 00:00:00 UTC, exactly at the start of Q2. Repayment `(401, 2)` commits between the 12:00 and 13:00 UTC cutoffs that same day. Q2 increases by 1,768 cents to 4,113. Replaying the second window adds zero facts and zero cents.
- The checker requires exact field sets on the snapshot, activation facts, repayment facts, and quarter rows. Its negative cases cover extra fields at each published level tested, a missing repayment event time, a Boolean count, an inflated total, a duplicate repayment key on replay, and a duplicate quarter. It compares timestamps and cents at the fact grain along with the published cutoff and quarterly rows.

## Using pipeline results

Run the same checker with a JSON export shaped like `expected.json`:

```sh
python3 tests/reporting/check_quarterly.py /path/to/actual.json
```

Use the fixture run names and capture the activation and repayment facts from the warehouse plus quarter rows from the published reporting query. Preserve rows as returned, including any duplicates, and normalize UTC timestamps and integer cents to the fixture's representation. Capture the ODS facts independently at each common cutoff and use them in place of the warehouse facts in a second comparison. The checker accepts rows in any order and exits with status 1 on a mismatch.

## Run the three-store acceptance test

Set `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` to the MySQL 8 server and client executables, or put both on PATH. From the repository root run the following with Python 3.12.

```sh
python3.12 -m venv /tmp/quarterly-venv
/tmp/quarterly-venv/bin/python -m pip install -r reporting/requirements.txt
/tmp/quarterly-venv/bin/python -u tests/reporting/live_quarterly.py
```

The harness initializes a private, socket-only MySQL server, creates the dashboard ODS and reporting database, and starts a fresh loader process for each run against one persistent DuckDB file. Only the disposable instance receives the fictional accounts, test session clocks and induced failures. It closes and removes its stores on exit. The final line is `PASS disposable three-store quarterly pipeline`.

The coordinator reads the ODS **base tables** and visible journal IDs at a stable commit boundary. The loader independently reads the scoped projections inside its own consistent snapshot. The harness compares complete ordered facts in DuckDB, quarters from real reporting readers, and both normalized result sets with `expected.json`. Connections have a controlled clock for the two fixture cutoffs. The log also records actual UTC load times and the post-commit observation. For manual use and rerun semantics see the [operator commands](../../README.md#quarterly-reporting) and [executed evidence](../../docs/evidence/quarterly-pipeline.md).

## Repayment on the integrated ODS

Run `python3 tests/reporting/repayment_flow.py` with the same MySQL binaries and
reporting environment. The command posts the remaining $102.04 on loan 401 through
its gateway, checks the receipt and three allocations, follows the correlated
history and Auditor detail, and verifies two same-day loads and a replay.
Add `--upgrade dashboard` or `--upgrade quarterly` to exercise the populated
requests-only predecessor, with or without the existing journal. The quarterly
variant also preserves the existing warehouse checkpoint and reporting publication.

The owner-correction regression above uses the pre-cutover schema, where fixture
owners could edit posted facts. The integrated run uses the immutable final schema.
