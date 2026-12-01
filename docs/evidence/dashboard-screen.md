# Daily lending dashboard verification

December 1, 2026. Local working tree on `2d54c0038c4d2c231dab7a4771b35f4fc7502b80`, macOS 15.6.1 arm64, Python 3.12.11, MySQL Community Server 8.0.46 and headless Chromium 149.0.7827.55. All records and accounts were fictional. The harness ran the normal setup and manifest build on a new, disposable loopback server, then used the published console grants for the HTTP runtime. The server clock for dashboard test connections was fixed at **2026-09-12 12:00:00.000000 UTC**. Production obtains its cutoff from MySQL. [Fixture](../../tests/sql/daily_ods_metrics.sql) · [Harness](../../tests/entitlements/integration.py) · [HTTP assertions](../../tests/entitlements/dashboard_checks.py) · [Browser assertions](../../tests/entitlements/dashboard_browser.cjs)

## AC-31 passed on the local build

| UTC day and visible events | Requests submitted | Loans activated | Funded principal | Repayments posted |
| --- | ---: | ---: | ---: | ---: |
| Sep 12 at noon, while request 111 was uncommitted | 3 | 2 | $1,200.02 | $420.03 |
| Sep 10, empty day | 0 | 0 | $0.00 | $0.00 |

Administrator and Auditor saw the expected totals via authenticated HTTP. SQL included request 103 after its state changed, counted loans 502 and 504 once each at $600.01 despite repeat contributions, and summed four repayment keys. SQL checked adjacent UTC days, midnight, equality at cutoff and the next microsecond. An anonymous summary returned 401 and a signed-in Borrower received 403. Removing either required grant denied the private SQL read. Chromium exercised both Administrator and Auditor sign-in. The Auditor selected an empty day and then checked the cutoff and all four metric tiles.

## AC-32 passed for Requests submitted

| Separate service requests | Observed result |
| --- | --- |
| Auditor selected Sep 9 and requested offset 0, size 20 | 200, 20 rows, IDs 201 through 220 inclusive, next offset 20 |
| Same context, offset 20, size 20 | 200, 5 rows, IDs 221 through 225 inclusive, next offset null |
| Same-size page after revoking the Auditor's request.read grant between pages | 403 ROLE_REQUIRED, error envelope only. Restoring the grant returned the original five IDs. |
| Oversized page, negative offset, unsupported filter/operator/sort or client actor | 400 INVALID_INPUT |
| Wrong day, unknown handle or another signed-in user's handle | 409 REFRESH_REQUIRED |
| Independent writer staged request 111 at 11:30, before commit | Displayed count 3 and ordered IDs 103, 104, 109 |
| Same handle after commit, same noon cutoff | 409 REFRESH_REQUIRED. Chromium fetched a fresh summary and first page. Count 4 and IDs 103, 104, 111, 109. Other totals matched the original values. |

The 25 rows shared one submission timestamp and were inserted in reverse ID order. Assertions checked the exact IDs on each response and the two-field projection. Chromium clicked the metric, Next and Previous. A rolled-back change to a Draft's submission time kept its empty comparison valid. Committing the same update required a refresh. Direct runtime calls to the private routines and raw reads of request and revision tables were denied. The public SQL page routine also rejected size 21.

[Refreshed summary and four rows](dashboard-refreshed.png) · [Second page of 25](dashboard-page-two.png)

AC-32 coverage applies to the single implemented drill-down. Loans activated, Funded principal and Repayments posted are totals only. AC-44 database-verifiable human delegation and AC-47 scaled paging performance are open. [Paging and authorization contract](../Technical_Design_Document.md#82-daily-ods-dashboard-and-request-paging)

## Reproduce

Run from the repository root with `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` pointing to the extracted MySQL binaries. Use Python with scrypt support. For the browser pass, make the Node `playwright` package resolvable and provide a compatible Chromium with `CHROMIUM_BIN`, or use Playwright's installed Chromium. Set `DASHBOARD_SCREEN_DIR` to an existing directory to save the two screenshots. The original run used the same verified archive as the [earlier SQL review](final-review-verification.md#live-mysql).

```sh
DASHBOARD_BROWSER=1 python3 tests/entitlements/integration.py
python3 -m unittest discover -s tests/entitlements -v
python3 docs/diagrams/tools/validate_erd.py
python3 tests/reporting/check_quarterly.py
```

The clean build reported 21 tables, 138 columns, 33 foreign keys, 58 checks, 33 procedures, two functions, four views and four triggers. The integration run completed the 45 midterm and 87 early-workflow checks, entitlement and workflow SQL, historical migration preservation, runtime grants, two-session console HTTP, audit fallback, observability and redaction. The separate checks passed nine unit tests, 5,025 design assertions and the quarterly fixture with eight negative cases.
