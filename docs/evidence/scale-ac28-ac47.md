# AC-28 and AC-47 scale benchmark

This run used the ODS manifest from `4280c8d4615005ed6e693dcf0427f1cd82d92f6e` on disposable Oracle MySQL 8.0.46, arm64 macOS 15.6.1, with 10 logical CPUs, Python 3.12.11 and PyMySQL 1.1.2. The fixture used seed **437** and a fixed as-of instant of **2026-11-01 00:00:00 UTC**. The runner seeded the upstream tables with foreign keys enabled before installing workflow triggers and creating baseline history. It then finished the upstream manifest, including the object census. It used 420,443 business rows across ten populated tables to reach the scale target. [Machine-readable results and full ODS census](scale-ac28-ac47/results.json)

| Fixture table | Rows | Fixture table | Rows |
| --- | ---: | --- | ---: |
| User | 24,002 | BorrowerProfile | 24,000 |
| LoanRequest | 30,000 | RequestEvaluation | 75,000 |
| FundingCommitment | 19,000 | OperationReceipt | 66,195 |
| Loan | 16,000 | Installment | 71,856 |
| Repayment | 47,195 | RepaymentAllocation | 47,195 |

The fixture mixes funded, open, expired, withdrawn, rejected, in-review and draft requests. It has partially funded requests, restricted borrowers, three- and six-installment loans, and full, partial and stopped repayment histories. Eight populated history tables contain another 330,246 initial versions. The fixture uses inert placeholders for private fields and contains no usable accounts. The earlier live browser evidence follows one $600 loan and its three payments through the lending, dashboard and reporting services. [Small live browser run](borrower-repayment.md)

## Run it

From the repository root, install PyMySQL 1.1.2 into a Python environment and set the two binary paths to an installed MySQL 8 server and client. The test creates and removes its own socket-only server in a unique `/tmp` directory. Give it a new output directory whose parent already exists.

```sh
MYSQLD_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysqld \
MYSQL_CLIENT_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysql \
/private/tmp/cs437-quarterly-env/bin/python tests/scale/run.py \
  --output /private/tmp/cs437-scale-confirmed
```

The baseline used the shipped indexes. The treatment added `ix_scale_funding_deadline (RequestState, PolicyCode, FundingDeadlineAt, RequestID)` and explicitly selected it on the marketplace request alias. The other two SQL statements ran unchanged. The runner also captured unhinted funding plans with the experimental index present. This measures the selected access path and its maintenance cost. The index script and the query hint live under `tests/scale`. [Funding SQL](../../tests/scale/funding.sql) · [Overdue SQL](../../tests/scale/overdue.sql) · [Monthly SQL](../../tests/scale/monthly.sql) · [Experimental index](../../tests/scale/add_index.sql)

The order was baseline, treatment, treatment, baseline. In each block, the runner refreshed optimizer statistics, opened four concurrent UTC connections, warmed all six cases once per connection, and timed ten mixed iterations per connection. Each connection ran the six cases in a different rotation. Each latency includes execution, local socket transfer and PyMySQL row decoding. It excludes connect time, correctness comparison and EXPLAIN instrumentation. Timings are warmed, with some InnoDB buffer misses. A server restart or OS-cache flush was outside this run. There were 80 timed samples per case per arm. [Baseline EXPLAIN ANALYZE](scale-ac28-ac47/plans-A.txt) · [Treatment and unhinted EXPLAIN ANALYZE](scale-ac28-ac47/plans-B.txt)

Funding uses lender ID 24001, a $250–$1,750 principal range, a 50-row limit and the deadline plus request ID cursor. The first case uses three installments and the as-of boundary. The seek case uses six installments and the cursor (2026-11-06 00:00:00 UTC, 20000). The query recomputes whether the borrower has overdue principal. Scheduled and paid amounts model the project-wide overdue worklist at 30 and 90 minimum days past due. The monthly cases use August–November 2026 and August 2025–November 2026, with November zero-filled at the cutoff. All 1,088 full, ordered result comparisons passed against the independent Python fixture results, including the unhinted funding checks. The evidence records per-case result hashes.

## Observed results

| Query | Returned rows | Baseline p50 / p95 (ms) | Treatment p50 / p95 (ms) |
| --- | ---: | ---: | ---: |
| Funding first page | 50 | 46.535 / 53.364 | 28.085 / 43.002 |
| Funding cursor seek | 50 | 40.237 / 46.751 | 18.167 / 29.318 |
| Overdue ≥ 30 days | 4,058 | 122.532 / 146.479 | 148.167 / 211.580 |
| Overdue ≥ 90 days | 3,361 | 113.318 / 136.040 | 131.775 / 190.483 |
| Monthly narrow | 4 | 11.454 / 13.460 | 11.715 / 14.608 |
| Monthly wide | 16 | 28.718 / 31.293 | 29.462 / 37.142 |

- **Funding.** The baseline and unhinted treatment both started with active users, probing the request borrower index 23,416 times. The forced range path started with open D1 requests and visited 7,463 index rows for the first page and 4,856 for the seek. It still materialized and sorted eligible results before applying the limit. Median funding latency fell 40% and 55%. The two arms' mixed timed blocks took 3.69–3.81 s and 3.96–4.00 s respectively. The run demonstrated faster funding queries with the selected path. Mixed workload throughput did not improve and both unhinted plans retained the borrower lookup.
- **Overdue.** The representative plan scanned 16,000 loans, joined 41,169 schedules for the 8,471 active loans and grouped 47,195 allocations using the allocation index. It used temporary aggregation and sorted the qualifying worklist. The funding index targeted no join in this report. Higher overdue latency occurred under concurrent load even though the representative overdue plans were similar.
- **Monthly.** Both windows scanned 47,195 repayment rows and sorted qualifying payments for grouped and distinct counts. The narrow window grouped 11,641 rows. The wide window included all payments. MySQL chose this scan with the existing posting-time index available. The grouped SELECT needs `Amount`, which that index does not cover.
- **Write and storage cost.** A single connection applied six committed 1,000-row deadline updates per block, alternating +15 and −15 minutes on request IDs 16001–17000. The original values were restored and verified after each block, and ODS temporal triggers ran on every update. Across 12 transactions per arm, commit-inclusive p50/p95 went from 60.053/63.254 ms to 62.823/65.257 ms. Server-wide redo bytes during those writes rose from 17,778,688 to 19,290,112 (+8.5%). The new index occupied 97 × 16 KiB pages (1,589,248 bytes). The tablespace file grew from 21 to 22 MiB when the index was built and reached 24 MiB during later writes. Dropping the index freed its pages for reuse within that file. Create/drop took 73/19 ms including local client startup.
- **Cache and redo.** The four-reader mix used 68.94M vs 44.89M logical InnoDB buffer requests, including warm-ups, with 431 vs zero reported physical reads over the two blocks per arm. The first baseline block accounted for all 431 misses, so this is order-sensitive warm-run evidence. The server used a 128 MiB buffer pool, 100 MiB redo capacity, 16 KiB pages and flush-on-commit, with binary logging off. The 12,000 timed row updates per arm generated about 17.0 MiB vs 18.4 MiB of redo across the two write blocks. These observations characterize a small hot working set and short write bursts. A sizing decision needs a longer write soak with checkpoint age and log waits, monitored buffer-pool misses, representative mixed read/write concurrency, and the deployment's binary-log configuration.

## Integration and verification limits

Cherry-pick the benchmark and its evidence after the upstream base. It has no dependency on porting the RQ-06 procedure because `monthly.sql` implements the report's aggregate and zero-month semantics in the benchmark. Link this evidence from the integrated testing index alongside the existing small-demo record. The measured SQL covers the ODS queries. The run did not exercise service authentication, encrypted affordability inputs, report HTTP latency, or authorization-scoped delinquency drill-down. The funding case assumes the fixture's approved, non-delinquent borrowers pass affordability. The reconciled release tag and production storage, cache and redo settings await measurements in their own deployment.
