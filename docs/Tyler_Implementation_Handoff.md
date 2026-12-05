# Tyler’s implementation handoff

Reviewed December 5, 2026. The original project handoff pinned `0e5679b`. The December 1 assessment handoff used `f2b85ac`. GitHub `main` is at `4280c8d4615005ed6e693dcf0427f1cd82d92f6e`, 15 commits ahead of the assessment handoff. Tyler authored and committed all 15. Ref refresh and GitHub branch and PR checks showed only `main`, with no advertised feature or PR refs and no open or closed PRs returned. The history since the original handoff is linear and contains no merge commits or co-author trailers. Unpushed branches and deleted refs are outside the verified history. [GitHub comparison](https://github.com/tylerligon/micro-lending-platform/compare/f2b85ac...4280c8d)

## What changed on `main`

| Commit | Change | How to exercise it |
| --- | --- | --- |
| `bc834f1` | Adds assessment prepare/finish routines, write guards, manifest entries, grants and an upgrade script. | Build from the manifest or apply `build/upgrade_assessment.sh` to the documented predecessor. |
| `69d5724` | Adds the worker that reads authenticated financial envelopes from the original submission. | Run `tests/assessment/live_worker.py` against the configured test database. |
| `97895f4` | Adds the exact-cent, delinquency, rollback, upgrade and retry checks. | Run `bash build/test_assessment.sh` with the configured disposable MySQL login. |
| `7987cc7` | Documents setup and the first assessment run. | Follow the prerequisites in the [assessment guide][assessment]. |
| `0d0b43c` | Records successful outcomes and separate failed attempts with the audit correlation. | Inject the assessment failure in `tests/sql/assessment.sql` and check the retained failure and rolled-back state. |
| `45823f1` | Reads assessment transitions from workflow metadata. | Disable and restore the transition in the assessment suite. |
| `e7c56a7` | Documents transition rules and assessment evidence. | Compare observed cases with the [assessment evidence][assessment-evidence]. |
| `30da79f` | Runs Lending, Dashboard and Reporting as three independent processes. Lending exposes the ODS extract over HTTP. Adds administrator review, expiry/cancellation, contributions and atomic loan activation. Also carries the signed-in actor into database events and history. | Run `python tests/services/live.py` and `python tests/credit/live.py`. Follow the [service runbook][services] for a manual demonstration. |
| `cc88c09` | Adds the Borrower Workspace, profile and draft edits, real encrypted submission and immediate post-commit assessment. A borrower can retry the original evaluation from the workspace. | Open `/borrower` or run `python tests/borrower/live.py`. |
| `2f06b2d` | Adds a scoped review queue and administrator approval/rejection screens. | Run `python tests/review/live.py` from a browser-originated submission. |
| `cc91e39` | Adds the lender marketplace, funding screen and scoped contribution receipts. | Run `python tests/marketplace/live.py` to approve, partially fund and activate a request. |
| `de662ce` | Adds a borrower-owned repayment form, schedules and receipts. The browser test follows the same payment into the dashboard and quarterly publication. | Run `python tests/borrower_repayment/live.py`. |
| `d397230` | Adds searchable Audit Trail history with request, actor, date, table and key filters, as-of detail and role-based redaction. | Run `python tests/audit_trail/live.py`. |
| `ed36c23` | Adds an independent daily UTC delinquency worker, on-demand administrator checks and post-repayment refresh. | Run `python tests/delinquency/live.py` or follow the [delinquency guide][delinquency]. |
| `4280c8d` | Adds append-only request and loan notes, same-target corrections, Auditor reads and note time in the review queue. | Run `python tests/oversight_notes/live.py`. |

Earlier Tyler commits `05fd24e`, `947ad55` and `a9303d5` established the initial account schema, loan request routines and SQL build structure. `b00bbe1` moved request transitions into metadata and `0e5679b` edited its documentation. The December range builds on these commits and on the intervening dashboard, repayment, temporal, quarterly and evaluator changes already in `f2b85ac`.

## Acceptance evidence and remaining work

- **AC-04 is implemented upstream.** The workbook’s `FRD cases!B9:H9` describes the older local seeded flow. Tyler’s recorded runs cover $200.00 versus $199.99, overdue failure, frozen inputs, rollback, concurrent retry and one successful evaluation. The browser submits and assesses real user-entered data. After a post-commit interruption, recovery currently depends on a borrower retry or operator intervention. Verify AC-29’s two concurrent exposure pairs and AC-30’s two-loan eligibility sequence through the deployed services. [SQL and worker evidence][assessment-evidence] · [Borrower browser evidence][borrower-evidence]
- **AC-17 and AC-18 have upstream and local evidence.** Tyler tested daily, manual and repayment-triggered delinquency, duplicate-transition prevention and failed-audit recovery. The notes test covers both target types, corrections, immutability and no change to financial rows. The local combined run separately exercised those features and tested AC-22’s monthly totals and exact review/unpledged queue. Tyler’s queue is present. RQ-06 monthly reporting is carried by the local implementation. Reconcile RQ-07 against the exact fixture after the port. [Upstream delinquency][delinquency-evidence] · [Upstream notes][notes-evidence] · [Local combined run](evidence/operational-integration.md)
- **C-08 / AC-25 and AC-44 use different identity contracts upstream and locally.** The professor requires three independent processes, API communication, service ownership of stored data, pre-write server authorization, and durable database attribution to the signed-in person and time. Tyler’s deployment meets the process split in the recorded lifecycle tests. Dashboard uses Lending’s API and has no DB login. Reporting reads the ODS through Lending’s HTTP extract and publishes its own data. Tyler uses the trusted private service login plus a session actor. The team retained FR-47’s database-verifiable delegation. The local HMAC pilot covers repayment, the role-to-asset read and a technical-only job. Roll the stronger contract into the split system and verify current authorization, human and technical attribution, and failure evidence across the protected paths. [Upstream service evidence][service-evidence] · [Local delegation pilot](evidence/delegated-identity.md)
- **Other acceptance work remains.** AC-06 and AC-21 need the complete scoped schedules, participation, installments and delinquency reports. AC-33–35 have intake metadata evidence with remaining screens and domains. AC-41, AC-43 and AC-45 have narrower audit, failure or retry tests with release-wide coverage and the full caller outcome contract still open. AC-28/47 need the deterministic 100,000-row run and a controlled comparison. AC-46 needs the reconciled exact-tag rehearsal, populated upgrade, and final ODS, warehouse and reporting model checks. [Upstream testing index][testing]

## Integration order

1. Reconcile against `4280c8d` in an isolated candidate. Preserve the shared checkout and compare the dirty `f2b85ac` state, including untracked files. Both versions touch `app/admin_console.py`, the manifest, evaluator, census, entitlement checks and test fixtures. Competing screens, routes, grants, routines and temporal dependencies also exist under different filenames. Use the upstream split process entry points and one canonical implementation per workflow.
2. Carry forward the locally verified monthly report and exact RQ-07 queue case, the approved FRD/TDD edits, and applicable evaluator/browser tests. Attach ODS reads to Lending’s scoped API and keep the published reporting schema under Reporting. Retain the local report fixture’s monthly totals of $250/$150/$200/$0 and queue IDs 611/612 as acceptance checks. Keep the stronger FR-47 proof and permission mapping as explicit integration requirements. Review the upstream FR-47, AC-44 and related SEC edits with the FRD/TDD owner before accepting those hunks.
3. Validate manifest order, grants, schema census, regenerated history SQL and populated upgrades as a unit. Run real lifecycle tests, the signed-in lending-to-reporting workflow, existing receipt and rollback cases, and the previously separate local regressions on the candidate. An evaluator tag should point to the verified integrated source. The recorded local scratch and upstream runs refer to their own source revisions.

## December 5 verification and follow-up

An isolated archive of `4280c8d` passed `build/test_assessment.sh` with a disposable MySQL 8.0.46 socket. The run completed four unit tests, 32 SQL checks and the authenticated worker checks for affordability, delinquency, frozen-input rollback and one successful result under retry. The nine live suites for services, credit, borrower intake, review, marketplace, borrower repayment, Audit Trail, delinquency and oversight notes also passed. Results apply to the upstream archive. The sandboxed MySQL server crashed during initialization and the disposable runs succeeded with approved local execution.

The evaluator built all three stores from the private exact tag `tyler-review-4280c8d`. Its standard console, repayment, temporal and quarterly grants passed. The additional service accounts and grants are documented in the individual runbooks. The separate historical evaluator suite reproduced safety refusals and partial DDL recovery. The design validator passed 5,067 assertions against the 15-entity model and its source exports. That baseline does not cover the full 35-table executable ODS or the analytics models.

| Work | Acceptance | Codex chat ID |
| --- | --- | --- |
| Reconciled release, operational reports and populated upgrade | AC-06, AC-21, AC-22, AC-25, AC-26, AC-46 | `01a24755-49fa-7790-b96e-c9b1110943cd` |
| Database-verifiable delegation and mutation coverage | AC-41, AC-44 and attribution for AC-43 | `01a24755-5f0f-75c2-9f93-d97990332879` |
| Concurrent assessment, two-loan eligibility and interrupted assessment recovery | AC-04, AC-29, AC-30 | `01a24755-7558-77b2-9eee-55093f9e855f` |
| Deterministic scale benchmark and controlled comparison | AC-28, AC-47 | `01a24755-6a35-7e42-b6e5-1ef8a42f6a06` |
| Caller outcome and correlated audit recovery | AC-43, AC-45 | `01a24756-764c-73a0-86e1-0db52482f7d8` |
| Configurable fields, coded domains and workflow controls | AC-33, AC-34, AC-35 | `01a24757-bed5-7f71-abc7-bae34f31e441` |
| Editable ODS, warehouse and publication models checked against runtime | AC-46 | `01a2475b-b5ec-76d2-9e5e-ae7f78828531` |

Assessment follow-up `2be2e7d` passed both AC-29 concurrent exposure pairs, independent repayment on two $600 loans, and AC-30 new-submission, approval and funding blocks with stale observations. It recovered the original assessment after killing and restarting Lending, with one completion by the technical worker. The parallel report work owns the participating-lender schedule and overdue read needed to finish AC-30. The populated upgrade adds the recovery index, procedure and worker grant.

Scale follow-up `a83ec9c` used 420,443 fictional business rows and four concurrent readers. All 1,088 result comparisons matched the independent oracle. The experimental index sped up the funding pages when explicitly selected. MySQL kept its original default plan, mixed throughput did not improve, and the extra index increased write cost. The change adds evidence and a reproducible harness. The index experiment stays outside the release schema.

Caller outcome follow-up `f292c21` returned a correlated committed warning, retried a real lock timeout to one successful payment, stopped after three blocked attempts with zero effects, and verified stable 422, 403, 404 and 409 outcomes. An injected post-write failure rolled back the business changes and retained a failed attempt. An audit outage produced protected fallback and recovered after a restart under the same correlation. The outcome and assessment suites also passed together in the private candidate.

Coded-domain follow-up `833ea22` added a purpose preset demonstrated with a single catalogue INSERT, then checked case-sensitive validation, missing-label display and fixed D1 terms. It closed an account state edge that previously let Inactive go directly to Restricted. The scope is borrower intake plus the request, review and account transitions exercised. Wider form metadata adoption and durable catalogue publication audit remain open.

Release follow-up `492eea9` ported the monthly report and scoped loan reports. The exact January–April totals and queue IDs passed. Two Applied commitments yielded two receipts and one loan summary. The participating lender saw one overdue loan and $75 overdue, while Administrator and Auditor each saw two loans and $175 overdue. Its borrower browser also verified amount-format revision, stale-form rejection and exact replay.

Delegation follow-up `dd8883d` passed live proof, attribution, revocation, concurrency, rollback, role-to-asset and technical-worker checks. The combined candidate also signs the preset and repayment-format writes added by the other follow-ups. The disposable outcome test passed on the signed repayment path.

Model follow-up `37558bc` preserved the original three ERD sheets and added six editable physical-schema sheets and matching SVGs. The live metadata checker rejected a drift fixture. Its refreshed candidate model matched 41 ODS tables with 37 foreign keys, six DuckDB tables, and two MySQL publication tables plus a view. Native diagrams.net round-trip verification remains open.

## Verified private candidate

Tag `cs437-private-verified-candidate` points to `5b414a31f4a128025605c515095a0746f94bf83f` in the private candidate checkout. The incremental `CS437-verified-candidate.bundle` contains that commit, the tag and its local branch. Its prerequisite is upstream `4280c8d`. The shared checkout remains at `f2b85ac` with the existing working changes.

The exact tag built and stamped all three stores. Its upgrade preserved the 35 predecessor ODS tables, published report rows and DuckDB file, then rejected a second invocation. A browser submission passed assessment and administrator review, received lender funding and took a borrower repayment. The same payment reconciled in the dashboard, monthly report and quarterly publication. The candidate’s assessment harness passed its four unit tests, 32 SQL checks and authenticated-worker checks. Live follow-up suites passed concurrent exposure, scoped overdue balances, worker restart, signed delegation, rollback and audit recovery. The executable models matched the tagged stores.

The benchmark was measured on upstream `4280c8d`. The final partner rehearsal, native diagram round-trip, release-wide metadata and audit coverage review, and submission tag remain open. The current acceptance workbook predates this candidate for several cases and should be reconciled with the evidence before reporting release readiness.

[assessment]: https://github.com/tylerligon/micro-lending-platform/blob/4280c8d/docs/Assessment.md
[assessment-evidence]: https://github.com/tylerligon/micro-lending-platform/blob/4280c8d/docs/evidence/automatic-assessment.md
[borrower-evidence]: https://github.com/tylerligon/micro-lending-platform/blob/4280c8d/docs/evidence/borrower-intake.md
[services]: https://github.com/tylerligon/micro-lending-platform/blob/4280c8d/docs/Service_Deployment.md
[service-evidence]: https://github.com/tylerligon/micro-lending-platform/blob/4280c8d/docs/evidence/service-boundaries.md
[delinquency]: https://github.com/tylerligon/micro-lending-platform/blob/4280c8d/docs/Delinquency.md
[delinquency-evidence]: https://github.com/tylerligon/micro-lending-platform/blob/4280c8d/docs/evidence/delinquency.md
[notes-evidence]: https://github.com/tylerligon/micro-lending-platform/blob/4280c8d/docs/evidence/oversight-notes.md
[testing]: https://github.com/tylerligon/micro-lending-platform/blob/4280c8d/docs/Testing_Index.md
