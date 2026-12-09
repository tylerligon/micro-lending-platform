# CS437 · Video-aligned live interview README

**Tyler Ligon · Anuvik Das · Micro-Lending Platform**

> **One handoff · 50/50 planned speaking time**
>
> **Anuvik: first 15 minutes**, through administrator approval of the $505 request.
> **Tyler: second 15 minutes**, the harder half: funding/repayment integrity,
> analytical pipeline, temporal design, service recovery and verification evidence.
> Each person controls the screen throughout their half. No planned hand-back.

> **Matches the video:** $25 payment on seeded loan 501, then a new **$505** loan
> funded **$350 + $155** and repaid **$255 + $105 + $145**. The original ordering
> is preserved, with one presenter handoff after approval. We explicitly show the
> temporal attribute-change grid to cover the instructor's audit direction.
>
> **Verification boundary:** the saved video narration describes the recorded flow;
> this chat has not inspected every video frame. The new background launcher and
> snapshots have syntax/help checks, but no live acceptance run in this chat.
> This is a rehearsal script, not a claim that the new commands have passed live.

## Navigation

- [Commands and links only](DEMO_COMMANDS_README.md)
- [Presenter split and requirements](#presenter-split-and-requirements)
- [One-time setup](#one-time-setup)
- [Save and restore the video baseline](#save-and-restore-the-video-baseline)
- [Preflight and run notes](#preflight-and-run-notes)
- [First half: Anuvik](#first-half-anuvik)
- [The single handoff](#the-single-handoff)
- [Second half: Tyler](#second-half-tyler)
- [Short checklist](#short-checklist)
- [If asked to open MySQL directly](#if-asked-to-open-mysql-directly)
- [Recovery and quick answers](#recovery-and-quick-answers)

---

## Presenter split and requirements

| Block | Owner | Time budget | Sequence |
|---|---|---:|---|
| **First 50%: steps 1–9** | **Anuvik** | **15 min** | Build/baseline → $25 payment → dashboard/audit → first warehouse refresh → metadata → Draft edit/toggle → delinquency rejection → $505 submission → approval |
| **One handoff** | Anuvik → Tyler | Included | Pass request/loan/payment notes; leave browser profiles signed in |
| **Harder second 50%: steps 10–15** | **Tyler** | **15 min** | Funding/activation → repayments/settlement → all four dashboard metrics and history → final reporting/pipeline explanation → service recovery → evidence/design |

These are equal **presentation-time budgets**, not measured durations or equal
numbers of headings. Rehearse to the assigned slot; questions can change timing.

### Required live coverage

| Requirement | Where to demonstrate |
|---|---|
| **ODS → application → dashboard → drill-down GUI** | Steps 3 and 12: click metrics and find the actual committed payments/loan |
| **Intraday columnar warehouse load → reporting query simulating Power BI** | Steps 4 and 13: refresh DuckDB/publication after live writes, query reporting and reconcile |
| **Audit Trail query screen** | Steps 3 and 12: search the specific request/record and show who changed what and when |
| **Typed temporal mirrors + validity + denormalized attribute-change grid** | Steps 3 and 12 use **Search history / Changes over time**, not only Financing cycle events; step 15 explains the objects |

**Yes, the video-style plan includes both required data flows.** A generic event
list alone does not demonstrate the November 9 temporal direction. Keep the
field-change grid and validity/as-of explanation in the live presentation.

The eight typed core mirrors are BorrowerProfileHistory, LoanRequestHistory,
RequestEvaluationHistory, FundingCommitmentHistory, LoanHistory,
InstallmentHistory, RepaymentHistory and RepaymentAllocationHistory. Other tables
use the protection/capture listed in the [mutation inventory](evidence/audit-coverage.md).
Do not say every ODS table has a temporal mirror.

**Course dates:** presentations **December 7–16, 2026**, at your assigned slot.
Deliverables are due **Friday, December 18, 2026, 11:59 PM ET**: FRD,
ODS/warehouse/reporting ERD, TDD, Testing Plan and traceability.

---

## One-time setup

### 1. Open one terminal

```bash
cd '/Users/tylerligon/Desktop/everything/Computer Science/CS437/micro-lending-platform'
```

Use Python **3.12+** and **Oracle MySQL 8**. Set `PYTHON_BIN` and `MYSQL_BASE` to
real installations if needed; see [launcher prerequisites](Demo_Launcher.md#first-build).
The first build creates a venv and installs dependencies, requiring package access.

**On Tyler's Mac:** `/usr/local/mysql` currently points to **26.7.0**, which the
tagged evaluator rejects. A separate official 8.0.46 archive was checksum-verified
and extracted under `/private/tmp`. Select it explicitly in this terminal:

```bash
export MYSQL_BASE=/private/tmp/mysql-8.0.46-macos15-arm64
export MYSQL_BIN="$MYSQL_BASE/bin/mysql"
export MYSQLD_BIN="$MYSQL_BASE/bin/mysqld"
export MYSQL_CONFIG_EDITOR_BIN="$MYSQL_BASE/bin/mysql_config_editor"
"$MYSQL_BIN" --no-defaults --version
"$MYSQLD_BIN" --no-defaults --version
```

Both must report **8.0.46**. On another machine, use its actual MySQL 8 location.
If a failed home was initialized using 26.7.0, preserve it and choose a new home;
never start its data directory with MySQL 8. The launcher now checks versions
before creating a home or initializing data.

### 2. Choose a fresh video-demo home

**Do not reuse the old $600-script baseline if you settled demo1's loans.**
That baseline cannot reproduce the video's $550 starting balance or rejection.
Keep that older home intact and choose a new unused home for this sequence.

Example below uses a short private temporary path. If it already exists, choose
another unused path and use that same path in every later terminal. OS temporary
storage is not a permanent backup.

```bash
export CS437_DEMO_HOME=/private/tmp/cs437-video-demo-8
```

**Build only if this home has not been built.** The reviewed application's existing
local scratch tag is shown below. Use the team's selected release tag instead
when it is finalized. The scratch tag is not an official submission tag.

```bash
bash demo.sh build scratch-verify-e626ef5
bash demo.sh start
bash demo.sh status
```

For an already-built video home, use `start`, not `build`. Services run from the
saved tagged application source; the controller/password helper are local tooling
from this checkout. Do not claim uncommitted changes are part of the tagged app.

### 3. Set the website passwords, including demo4

Build or first start prompts for demo1, demo2, demo5 and demo6. Existing passwords
are kept. To finish those accounts if necessary:

```bash
bash demo.sh passwords
```

**The video also uses demo4.** The current batch helper does not include it, so
provision its initial password once using the same private installer connection.
The following sets paths, not plaintext passwords:

```bash
export MYSQL_TEST_LOGIN_FILE="$CS437_DEMO_HOME/installer.login"
export MYSQL_UNIX_SOCKET="$CS437_DEMO_HOME/mysql.sock"
export MYSQL_LOGIN_PATH=cs437_demo_installer
export ENTITLEMENTS_DATABASE=micro_lending_midterm_demo
export MYSQL_BIN="$("$CS437_DEMO_HOME/venv/bin/python" -c 'import json,sys; print(json.load(open(sys.argv[1]))["mysql"])' "$CS437_DEMO_HOME/demo.json")"

"$CS437_DEMO_HOME/venv/bin/python" -B app/provision_admin.py 4 --role Borrower --login-path "$MYSQL_LOGIN_PATH"
```

The prompt is private and stores a password hash. If demo4 is already provisioned,
this single-account command refuses rotation; keep its existing password. The
baseline captures demo4's hash too, so restores do not require setting it again.
Re-export the installer path variables above in any new terminal where you need
the metadata INSERT in step 5. Launcher commands load their own scoped credentials.

| Account | Role | Use |
|---|---|---|
| `demo1` | Borrower | $25 seeded repayment and delinquency-rejected request |
| `demo4` | Borrower | Successful new $505 request and its repayments |
| `demo2` | Lender | $350 and $155 contributions |
| `demo5` | Administrator | Workflow toggle and approval |
| `demo6` | Auditor | Dashboard and redacted audit |

### 4. Prepare browser profiles

Use separate profiles for demo1, demo4, Lender, Administrator and Auditor, or sign
out/in explicitly when changing borrowers. Tabs within one profile share a login.
Use **127.0.0.1 consistently** on Lending and Dashboard.

| Profile | Pages |
|---|---|
| Borrowers | [Workspace](http://127.0.0.1:8765/borrower) · [Loans and repayment](http://127.0.0.1:8765/borrower/repayment) |
| Lender | [Marketplace](http://127.0.0.1:8765/marketplace) |
| Administrator | [Administration](http://127.0.0.1:8765/) · [Review queue](http://127.0.0.1:8765/review-queue) |
| Auditor | [Dashboard](http://127.0.0.1:8766/dashboard) · [Audit Trail](http://127.0.0.1:8765/audit-trail) |

### 5. Preserve the original seed conditions

Before saving the baseline, verify without posting payments or new requests:

- demo1 owns **loan 501 with $550 outstanding** on the untouched fixture.
- demo1 still has outstanding overdue principal. **Do not settle loans 501/502.**
- demo4 is Active and has no outstanding loan delinquency; its historical expired
  request is not a reason to edit its frozen inputs or reuse it for new funding.
- `SubmitRequest` from Draft is enabled.
- The **Equipment repair** preset is not already present; step 5 adds it live.
- No earlier practice payment/new loan is present in this home.

A prepared profile is fine, but the script saves valid profiles live. Historical
placeholder profile bytes are replaced through **Save profile**, not by editing
frozen submitted inputs. Do not make preparatory settlements as in the old script.

---

## Save and restore the video baseline

Once all five website accounts have passwords and the untouched business seed
is verified, save a **new named baseline**:

```bash
bash demo.sh snapshot video-baseline
bash demo.sh snapshots
bash demo.sh start
```

Snapshot stops all writers before copying. It saves the MySQL databases and
users/password hashes, DuckDB, checkpoints, keys, tokens and local audit evidence.
It leaves services stopped until `start`. Existing names cannot be overwritten.

**After every practice run:**

```bash
export CS437_DEMO_HOME=/private/tmp/cs437-video-demo-8
bash demo.sh restore video-baseline
bash demo.sh start
bash demo.sh status
```

Use your actual home path. Sign in with the same saved passwords, including demo4.
Reopen clean transaction tabs and discard pending retry intents from the old run.
Restore does not rewind the clock. Old deadlines can expire again on startup;
that does not create a new activated loan or repayment.

---

## Preflight and run notes

Before the timed presentation, verify services and keep the evidence tabs ready.
Do not make practice payments before starting the live sequence.

```bash
bash demo.sh status
```

| Item | Video reference | Actual live value |
|---|---|---|
| Seeded payment | Loan **501**, repayment **3**, **$25** | |
| Rejected request | **107** | |
| Successful request | **109**, **$505** | |
| New loan | **503** | |
| Starting 2026-Q4 repaid cents | **45,000** | |
| After seeded payment | **47,500** | |
| After new loan's settlement | **98,000** | |
| Final 2026-Q4 activation / funded cents | **1 / 50,500** | |
| Final publication batch / cutoff | Use live output | |

**IDs are references from the video, not values to force.** Record the IDs returned
by the actual run; rejected/failed calls can consume auto-increment values. Search
by those IDs. Use deltas if the starting dataset differs. The absolute Q4 figures
assume the untouched seed and a December 2026 run with no unrelated transactions.

The first-half budget is **1 + 2 + 3 + 2 + 1 + 2 + 1 + 1 + 2 = 15 minutes**.
The second-half budget is **3 + 2 + 3 + 3 + 2 + 2 = 15 minutes**.
These are planned timings, not measured rehearsal durations; questions are additional.

---

## First half: Anuvik

**Anuvik speaks and controls the screen through step 9.** Tyler does not need to
interleave explanations or commands. Anuvik performs the simple load commands in
this half; Tyler explains their implementation in the harder second half.

**Opening — Anuvik says before step 1:**

> “For my part, I'll be explaining how users move through the application and
> how our business rules affect their requests. I'll start with a $25 repayment
> and show it in the dashboard, audit trail and quarterly report. Then I'll
> demonstrate our metadata-driven forms, why delinquency causes a rejection,
> and how a different borrower's $505 request passes assessment and receives
> administrator approval. At that point, I'll hand over to Tyler.”

### 1. Introduce both workflows; show build and baseline — 1 minute

**Run:**

```bash
bash demo.sh logs build --lines 25
bash demo.sh status
bash demo.sh refresh
bash demo.sh report
```

**Show:** actual build/tag output and the **2026-Q4** row.

**Expect on fresh seed:** repaid principal **45,000 cents ($450)** in Q4.

**Say:**

> “Our platform models community lending using fictional money. We first trace
> a $25 payment from the borrower screen through dashboard, audit and reporting.
> Then we take a new $505 request through assessment, approval, funding and full
> repayment. Tyler will present the technical half after approval.”

> “This is the selected tagged application build. The reporting database starts
> Q4 at $450 repaid. We will reconcile each live change against that baseline.”

Do not describe the scratch tag as an official release or old acceptance logs as
fresh executions. Record starting activated count/funded principal too.

### 2. Stop Dashboard and post the $25 payment — 2 minutes

**Run:**

```bash
bash demo.sh stop dashboard
```

**Click:** in demo1's Borrower profile:

1. Open **Loans and repayment**.
2. Click **View loan #501**.
3. Show **$550 outstanding**.
4. Enter **25.00** under **Make a simulated repayment**.
5. Click **Post repayment**.
6. Show the committed receipt and refreshed balance.

**Expect on fresh seed:** receipt **501/3**, **$525 outstanding**, $25 allocated
against installment 2. The loan remains Active and still has overdue principal.

**Say:**

> “Dashboard is stopped, but Lending still accepts the borrower's payment. This
> is a real controlled repayment, not a manually inserted demo row. The receipt
> identifies the payment and its allocation.”

### 3. Restart Dashboard; query the payment and temporal audit — 3 minutes

**Run:**

```bash
bash demo.sh start dashboard
```

**Click — Dashboard, demo6 Auditor:**

1. Open Dashboard on port 8766 and sign in if needed.
2. Select today's **UTC day**, then **Refresh**.
3. Click **Repayments posted**.
4. Find loan **501**, repayment **3** (or the live number), amount **$25**.

**Click — Audit Trail, same Auditor profile:**

1. Open **Audit Trail** on Lending.
2. Under **Search history**, choose **Changes over time**.
3. Search the request linked to loan 501: seeded **Request ID 101**.
4. Alternatively select source table **Repayment**, key **501/3**, to isolate it.
5. Click **Search history**. Show amount, record key, database UTC time,
   verified user **1**, technical account **repay_gateway@localhost**, correlation,
   and available validity-end/**Open** detail.
6. Query **As-of detail** at a copied UTC instant inside the displayed coverage.

**Say:**

> “The dashboard found the same committed payment. The Audit Trail shows who
> made the change, what changed and when. The human is user 1; the database
> connection is a separate service identity.”

> “This attribute grid combines typed history tables. It records row versions
> with validity periods; it is not only a generic event log.”

**Required:** show the field-change grid. Financing cycle events alone are not
this temporal demonstration. A field's old value may be NULL for an INSERT;
explain that as an absent prior value. No private financial inputs are exposed.

### 4. Intraday refresh, reporting query and unchanged replay — 2 minutes

**Run:**

```bash
bash demo.sh refresh
bash demo.sh report
```

**Expect:** Q4 repaid cents **45,000 → 47,500**, a **2,500-cent increase**.
Record the publication batch and cutoff.

**Say:**

> “The intraday load carries this payment into DuckDB and publishes verified
> quarterly totals to the separate MySQL reporting database. The report increased
> by exactly $25.”

**Run again without another business change:**

```bash
bash demo.sh refresh
bash demo.sh report
```

**Expect:** same totals, batch ID and cutoff.

**Say:**

> “Repeating the load does not count the payment twice. Tyler will explain the
> change tracking and publication recovery in his half.”

`report` calls Reporting, which queries MySQL's `PublishedQuarterly` view. This is
the reporting query simulating a BI pull, not a query against the operational DB.

### 5. Add Equipment repair through reference metadata — 1 minute

Use the private installer environment set during setup. This is an authorized
operator configuration edit on the disposable demo, not a runtime table-write grant.
If the professor wants the interactive database prompt, use the
[direct MySQL walkthrough](#if-asked-to-open-mysql-directly) instead of the shell
INSERT below. Do not run both INSERTs.

**Run:**

```bash
"$MYSQL_BIN" --no-defaults --login-path="$MYSQL_LOGIN_PATH" \
  --protocol=SOCKET --socket="$MYSQL_UNIX_SOCKET" \
  "$ENTITLEMENTS_DATABASE" <<'SQL'
INSERT INTO IndicatorValue (IndicatorCode, ValueCode, Label, DisplayOrder)
VALUES ('RequestPurposePreset', 'EquipmentRepair', 'Equipment repair', 20);
SQL
```

**Click:** demo1 Borrower workspace → **Refresh** → open the purpose-preset list.
Show **Equipment repair**. Do not create another option or run the INSERT twice.

**Say:**

> “One database metadata row added a supported purpose choice. After refresh,
> the existing form displays it without a frontend release. That does not mean
> a new metadata label can implement a new financial product.”

### 6. Create $550 Draft, edit to $600, disable/re-enable Submit — 2 minutes

**Click — demo1 Borrower workspace:**

1. In **Financial profile**, save monthly income **2000.00**, external obligations
   **100.00**, using **Save profile**. These are fictional inputs chosen to make
   affordability pass while delinquency still fails.
2. Under **New draft**, select **Equipment repair** as the purpose preset.
3. Enter principal **550.00**, installment count **3**; click **Create draft**.
4. Record its ID (video: **107**).
5. Click **Edit**, change principal to **600.00**, click **Save draft changes**.
6. Show the **same Request ID**, still **Draft**, with changed principal.

**Click — demo5 Administrator:**

1. Open Administration → **Request workflow rules**.
2. Find **SubmitRequest / Draft** and click **Disable**.
3. Switch yourself to Borrower workspace and click **Refresh**; Submit disappears.
4. Return to Administrator and **Enable** that same transition.
5. Refresh Borrower workspace; Submit returns.

**Say:**

> “Draft terms can change before submission. Workflow metadata controls available
> actions, and the database enforces the enabled transition too. The version
> prevents an old configuration screen from silently overwriting newer changes.”

### 7. Submit demo1's request; show delinquency rejection — 1 minute

**Click:** on the edited $600 Draft, **Submit**.

**Expect:** assessment **Fail / Rejected**, affordability passes but delinquency
fails. The prior $25 payment left overdue debt; it did not settle the borrower.

**Say:**

> “This borrower can afford the proposed installment under our formula, but has
> outstanding delinquency. Both conditions must pass. Raising income or making
> only a partial payment does not remove the overdue-loan block.”

Record the actual failed conditions. If affordability also fails, inspect the
prepared inputs/exposure rather than saying it passed. Do not reuse the rejected
request or edit its frozen financial inputs.

### 8. Switch to demo4; submit the successful $505 request — 1 minute

**Click — demo4 Borrower profile:**

1. Open Borrower workspace and verify the signed-in account is **demo4**.
2. Save income **2000.00** and external obligations **100.00** via **Save profile**.
3. Create a new request with principal **505.00**, installments **3**, and purpose
   **Equipment repair** (preset) or the corresponding custom purpose.
4. Click **Create draft**, then **Submit**.
5. Record the Request ID (video: **109**).

**Expect:** automatic assessment **Pass**, state **PendingReview**.

**Say:**

> “This is a different borrower without outstanding delinquent loans. Submission
> freezes the inputs; assessment uses that retained snapshot and moves a passing
> request to PendingReview. It does not authorize funding by itself.”

If returned as **ASSESSMENT_PENDING**, submission committed. Use **Retry assessment**
or recovery; do not create duplicate requests to hide an incomplete assessment.

### 9. Administrator reviews and approves — 2 minutes

**Click — demo5 Administrator:**

1. Open **Review queue** and refresh/reopen the queue.
2. Find the actual demo4 **$505** request; click **Review**.
3. Show the passing assessment, terms and frozen submission inputs.
4. Enter reason **Approved after reviewing D1 eligibility**.
5. Choose the available **Approve** action.
6. Show **OpenFunding** and a deadline 14 days after approval.

**Say:**

> “Approval is separate from automated screening and rechecks current exposure
> and delinquency. The reviewer, reason and time are retained. Administrators
> cannot override an automatic failure.”

**Stop here for the single presenter handoff. Do not fund or repay yet.**

---

## The single handoff

**Anuvik says:**

> “We traced the $25 payment through the operational dashboard, temporal audit
> and reporting. We also demonstrated metadata, a delinquency rejection and a
> successful $505 request. That request is now approved. Tyler will take over
> for funding, repayment and the harder technical explanation and recovery checks.”

Leave browser profiles open. Give Tyler the actual rejected/successful Request
IDs and the **47,500-cent intermediate publication** (or actual live equivalent).
No presenter hand-back is planned. Tyler operates existing sessions himself.

---

## Second half: Tyler

**Tyler controls the screen and speaks throughout steps 10–15.** Explain the
mechanisms behind the actions instead of only reading receipts aloud.

**Opening — Tyler says immediately after the handoff:**

> “For my part, I'll be explaining how the database keeps the lending process
> consistent and how the same data reaches our reporting system. I'll take this
> approved $505 request through funding, loan activation and full repayment,
> explaining the transactions, locking, installment rounding and allocations.
> Then I'll show the completed activity in our dashboard and audit history,
> explain incremental warehouse loading and reporting, and demonstrate what
> happens when individual services stop. I'll finish with our database design,
> build, versioning and test evidence.”

### 10. Fund $350 + $155; explain atomic activation and schedule — 3 minutes

**Click — demo2 Lender:**

1. Open **Marketplace**. Find the approved **$505** request.
2. Click **Fund**, enter **350.00**, click **Submit contribution**.
3. Show **$155 remaining**, Pending contribution, no loan yet.
4. Fund again with **155.00** as a new intended contribution.
5. Record the resulting Loan ID (video: **503**).
6. Open **Loans I funded**, find the new loan and open its complete schedule.

**Expect:** both contributions Applied, request Funded, one Active loan, schedule:

| Installment | Scheduled principal |
|---|---:|
| 1 | $168.33 |
| 2 | $168.33 |
| 3 | $168.34 |
| **Total** | **$505.00** |

**Say:**

> “Repeated contributions are allowed; each has its own receipt and evaluation.
> Final funding creates one loan and all installments, applies the commitments,
> advances the request and records success audit in one transaction. Failure in
> schedule creation rolls back that final action, preserving earlier pledges.”

> “We use exact cents. The first installments round down; the final installment
> carries the remaining cent. Due dates are monthly anniversaries computed from
> the original activation date, avoiding month-end drift.”

**Explain locks and versions:**

> “Commands acquire the global policy mutex and the involved User rows, then
> request/loan records. The borrower lock orders exposure calculations; the
> calculation enforces affordability. RowVersion separately detects stale screens.
> Global serialization is a correctness baseline and a throughput limitation.”

### 11. Repay $255, $105 and $145; complete once — 2 minutes

**Click — demo4 Borrower:**

1. Open **Loans and repayment**; select the newly created loan, not 501.
2. Show **$505 outstanding**.
3. Post **255.00** → **$250 outstanding**.
4. Post **105.00** → **$145 outstanding**.
5. Post **145.00** → **$0 outstanding**, **Repaid**.
6. Show receipts, allocations and final schedule.

| Payment | Allocations | Outstanding after |
|---|---|---:|
| $255 | $168.33 to installment 1; $86.67 to installment 2 | $250 |
| $105 | $81.66 to installment 2; $23.34 to installment 3 | $145 |
| $145 | $145 to installment 3 | $0 |

**Say:**

> “Allocation is oldest-unpaid-first and cannot cross loans. Composite foreign
> keys share LoanID, while the locked procedure checks sums, caps and order.
> The final allocation trigger is the sole owner of loan completion. Its state
> change and audit commit with the payment, not through a second completion path.”

**If asked about retry:** explain `(CallerUserID, OperationReference)` uniqueness.
Exact retry returns the original stored receipt; changed contents conflict; a
new reference means a new intended operation. The video does not require an
additional live retry exercise here. Do not click Post again to simulate retry.

### 12. All four dashboard tiles; financing history through completion — 3 minutes

**Click — demo6 Auditor, Dashboard:**

1. Select today's **UTC day** and **Refresh**.
2. **Requests submitted:** find both the rejected demo1 request and successful
   demo4 request. The video references 107 and 109; use actual IDs.
3. **Loans activated:** find the new loan (video 503).
4. **Funded principal:** find its **$505** principal once, not once per contribution.
5. **Repayments posted:** find the three payments **$255, $105, $145** and the
   earlier seeded **$25** payment.
6. On a rehearsed date with enough rows, show **Next** and its bounded response.
   If no second page exists, state that and use recorded paging evidence later.

**Expected daily deltas versus before the whole live sequence:**

- **+2 submitted requests** (the rejected request still counts as a submission).
- **+1 activated loan**, **+$505 funded principal**.
- **+$530 repayments** ($25 seeded payment + $505 new-loan repayments).

**Click — Audit Trail:**

1. Under **Financing cycle events**, enter the new Loan ID and click **Find events**.
2. Follow request → assessment → approval → contributions → activation → payments
   → **LoanCompleted**.
3. Also use **Search history / Changes over time** for the associated Request ID.
   Show attribute old/new values, verified person, technical account, UTC time and
   version validity. Use an as-of query inside coverage if not already shown.

**Say:**

> “Each metric uses the correct event grain. We count an activated loan once,
> not once per commitment, and repayments once rather than once per allocation.
> Detail is server-paged with deterministic order, authorization and refresh
> detection when a comparison becomes stale.”

> “Events explain the financing cycle; typed temporal mirrors reconstruct state.
> The denormalized attribute grid gives one row per important changed attribute.
> Both service and on-behalf-of human identities remain attributable. Required
> success capture rolls back with the business change; denial evidence is separate.”

### 13. Publish final Q4 figures; explain the analytical pipeline — 3 minutes

**Run:**

```bash
bash demo.sh refresh
bash demo.sh report
```

**Expect on the untouched December-2026 fixture:**

| Q4 measure | Initial | After $25 | After $505 settlement |
|---|---:|---:|---:|
| Activated loan count | 0 | 0 | **1** |
| Funded principal cents | 0 | 0 | **50,500** |
| Repaid principal cents | 45,000 | 47,500 | **98,000** |

**Say:**

> “The new loan added $505 of activated principal and $505 of repayments. Including
> the earlier $25 payment, Q4 repayment increased by $530 from $450 to $980.”

```text
MySQL ODS → Lending snapshot API → DuckDB facts/batches
          → MySQL reporting → PublishedQuarterly query
```

> “DuckDB stores one activation per loan and one repayment per loan/payment number.
> Triggers journal affected keys in the same ODS transaction. The loader compares
> visible committed change IDs with persistent seen_changes and refreshes unseen
> keys. A lower ID committing later is still processed; MAX(ID) would miss it.”

> “Each batch commits changed facts, seen IDs and reconciled results together.
> The publisher replaces quarterly totals and advances the publication pointer
> atomically in reporting MySQL. On failure, the previous report stays available.”

**Show the SQL used by the reporting path:**

```sql
SELECT quarter, activated_count,
       funded_principal_cents, repaid_principal_cents,
       batch_id, source_cutoff
FROM micro_lending_reporting.PublishedQuarterly
ORDER BY quarter;
```

This is SQL for explanation or an authorized SQL reader, not a shell command.
The `report` command executes the published-view read through the Reporting API.

**Run unchanged replay if time permits:**

```bash
bash demo.sh refresh
bash demo.sh report
```

Expect unchanged totals, batch and cutoff. Explain that fact updates are incremental
but the extract still transfers full projected facts for reconciliation. DuckDB is
columnar; the ODS and publication schemas are separate MySQL databases. The daily
dashboard does not query DuckDB. These principal measures are not revenue/profit.

### 14. Stop Reporting, stop Lending, recover — 2 minutes

**Run:**

```bash
bash demo.sh stop reporting
```

**Click:** refresh Dashboard and a Lending screen. Both still respond.

```bash
bash demo.sh start reporting
bash demo.sh stop lending
bash demo.sh status
bash demo.sh report
bash demo.sh refresh
```

**Expect:** last published **98,000 Q4 repaid cents** remains readable through
Reporting. A new load fails because the Lending extract API is offline. Dashboard
process/static page can stay available, but data requests depending on Lending fail.

**Say:**

> “Independent lifecycle means another process stays running, not that it has no
> dependencies. Reporting can serve its last publication without Lending, while
> fresh loading requires Lending. Dashboard has its own process and no DB credentials.”

**Run recovery:**

```bash
bash demo.sh start lending
bash demo.sh status
bash demo.sh refresh
bash demo.sh report
```

**Expect:** refresh succeeds and totals remain unchanged. Sign in again on browser
screens because Lending sessions are in memory. Website passwords are unchanged.

### 15. Evidence: rollback, paging, upgrade, performance and ERD — 2 minutes

Open prepared tabs; do not launch a full test suite during the presentation.

| Evidence | What to show and say |
|---|---|
| [Release acceptance index](../CS437-acceptance-evidence/README.md) | Exact source revision, suite manifest and outcomes; distinguish recorded evidence from today's live actions |
| [Repayment results](../CS437-acceptance-evidence/repay.log) | A killed in-flight transaction left no partial repayment, completion, history or success audit; prior committed balance survived |
| [Dashboard evidence](evidence/dashboard-financial-drilldowns.md) | Recorded 20-row first page and five-row next page; say it is a test fixture if that is what you show |
| [Migration/recovery](../CS437-acceptance-evidence/followup/release-safety.log) | Data-preserving upgrade; partial MySQL DDL requires recovery rather than assumed full rollback |
| [Object versions](../CS437-acceptance-evidence/followup/object-versions.log) | BuildRun/StoreVersion and deployed-definition hashes establish what was installed |
| [Benchmark](evidence/scale-ac28-ac47.md) | State dataset, readers, query, plans, revision and costs; experimental indexing is not uniformly faster |
| [Executable model](Executable_Data_Model.md) and [draw.io source](diagrams/Micro_Lending_ERD.drawio) | ODS plus warehouse/reporting; Loan.RequestID uniqueness; same-loan composite allocation FKs |
| [Temporal capture](../database/02_programmability/050_temporal_capture.sql) and [field view](../database/02_programmability/051_temporal_attributes.sql) | Typed mirrors, ValidFrom/ValidTo, predecessor, person/system identity and combined attribute rows |

**Say:**

> “We distinguish intended behavior, actual implementation and executed evidence.
> A design validator alone cannot establish live concurrency or authorization.
> We retain separate SQL, HTTP, browser and failure results at named revisions.”

> “The build consumes a tag and verifies its SHA. Object-version records identify
> deployed definitions. Financial history remains immutable to runtime users.
> Temporal validity is half-open: ValidFrom is included and ValidTo is excluded.”

**Performance wording:** the video narration describes a displayed comparison of
about **126 → 150 ms**, a slowdown. If showing that clip, describe that result.
If opening the published benchmark tables instead, identify the actual query/row
and its timings; do not mix figures from different cases or claim every query
improved. The benchmark uses **420,443 business rows and four readers** at its
recorded revision. The experimental index lives under tests.

**Acceptance-count wording:** the video narration says 27 suites at e626ef.
The published acceptance index separately documents 26 suites at f9a4b48. Quote
only the count/source supported by the actual manifest you show; do not treat
narration as substitute proof or present the new launcher as live-tested.

**Trace one requirement:**

```text
FR-17/18/20/21 → sp_post_repayment + trg_allocation_after_insert
              → tests/repayments/live.py → executed log + source revision
```

Both partners should be able to defend these decisions if asked, regardless of
who presented the corresponding half.

---

## After the presentation or practice

**Keep today's results but stop processes:**

```bash
bash demo.sh stop
```

**Reset to the original video starting point, keeping passwords:**

```bash
bash demo.sh restore video-baseline
bash demo.sh start
```

No presenter switch is needed for cleanup. Restore removes the live Equipment
repair insertion, payments and new requests by restoring the saved state; it also
restores warehouse/reporting progress and matching keys. Prior practice state is
retained in a recovery copy. Sign in again with the same baseline passwords.

---

## Short checklist

**12-minute version: Anuvik 6 minutes, one handoff, Tyler 6 minutes.** Keep the
same two workflows and amounts. These condensed budgets require rehearsal.

| First half — Anuvik only | Budget | Action |
|---|---:|---|
| Seeded payment | 1 min | Baseline; stop Dashboard; demo1 repays $25 on 501 |
| Dashboard and temporal audit | 1 min | Restart Dashboard; find payment; query typed field history |
| Intraday reporting | 1 min | Refresh/report: Q4 45,000 → 47,500 cents; replay unchanged |
| Metadata and rejection | 2 min | Add Equipment repair; $550 Draft → $600 edit; toggle Submit; reject for delinquency |
| Passing request and approval | 1 min | demo4 submits $505/3; admin approves; hand off |

| Harder second half — Tyler only | Budget | Action |
|---|---:|---|
| Funding and schedule | 1 min | $350 + $155; one loan; $168.33/$168.33/$168.34 |
| Repayment | 1 min | $255 + $105 + $145; settle once |
| ODS and audit | 1 min | Four metrics; financing cycle; temporal grid |
| Warehouse/reporting | 1 min | Refresh/report; final Q4 1 / 50,500 / 98,000; explain seen IDs and publication |
| Service recovery | 1 min | Stop Reporting and recover; stop Lending, serve last report, fail new load, recover |
| Design/evidence | 1 min | ERD, temporal mirrors, rollback/paging evidence, tag/version/traceability |

If questions consume time, preserve the live ODS drill-down, intraday load/reporting
query and temporal query screen. Do not silently replace them with screenshots.

## If asked to open MySQL directly

**Optional Q&A branch, not another presenter handoff.** The person currently
presenting can perform this. Use it instead of the one-shot INSERT in step 5 if
the professor asks to inspect the metadata inside MySQL.

### A. Configure the installer connection in your regular terminal

First confirm you are using the successful demo home:

```bash
printf '%s\n' "$CS437_DEMO_HOME"
```

For the current practice environment, expect **`/private/tmp/cs437-video-demo-8`**.
If you deliberately selected another home, use its actual path. Do not connect
to the earlier failed MySQL 26 home.

Run each export on its own line, **without a trailing backslash**:

```bash
export MYSQL_BIN=/private/tmp/mysql-8.0.46-macos15-arm64/bin/mysql
export MYSQL_TEST_LOGIN_FILE="$CS437_DEMO_HOME/installer.login"
export MYSQL_UNIX_SOCKET="$CS437_DEMO_HOME/mysql.sock"
export MYSQL_LOGIN_PATH=cs437_demo_installer
export ENTITLEMENTS_DATABASE=micro_lending_midterm_demo
```

**Say:**

> “These variables select the private demo database connection. They do not
> change business data. The installer login is stored privately; no password is
> placed in the command.”

### B. Open the interactive MySQL prompt

Run this in the regular terminal:

```bash
"$MYSQL_BIN" --no-defaults --login-path="$MYSQL_LOGIN_PATH" \
  --protocol=SOCKET --socket="$MYSQL_UNIX_SOCKET" \
  "$ENTITLEMENTS_DATABASE"
```

**Expect:** a **`mysql>`** prompt. From this point until `exit;`, enter SQL rather
than `bash demo.sh` or `export` commands. The trailing backslashes above belong
to this one multiline connection command, not to the separate exports.

### C. Show the database and connection identity

At **`mysql>`**, enter:

```sql
SELECT DATABASE() AS CurrentDatabase,
       USER() AS ConnectedLogin,
       CURRENT_USER() AS EffectiveAccount;
```

**Expect:** database **micro_lending_midterm_demo** and the private installer
identity (root in this isolated evaluator setup), not a Borrower web session.

**Say:**

> “I am using the setup operator to demonstrate reference-data configuration.
> The normal application accounts have restricted routine grants; they do not
> receive this operator's direct table-write access. This database login is
> separate from the signed-in website user.”

### D. Inspect the reference choices before changing anything

```sql
SELECT IndicatorCode, ValueCode, Label, DisplayOrder, IsActive
FROM IndicatorValue
WHERE IndicatorCode = 'RequestPurposePreset'
ORDER BY DisplayOrder, ValueCode;
```

**Point to:** stable code, displayed label, ordering and active flag.

**Say:**

> “These rows are the purpose options consumed by our metadata-driven form.
> The indicator groups the choices; each value has a stable code, label,
> display order and lifecycle flag.”

If **EquipmentRepair already exists**, show it and skip the next INSERT. Do not
delete it, invent a replacement code or insert a duplicate merely for the demo.

### E. Add the option only if it is absent

```sql
INSERT INTO IndicatorValue
    (IndicatorCode, ValueCode, Label, DisplayOrder)
VALUES
    ('RequestPurposePreset', 'EquipmentRepair', 'Equipment repair', 20);
```

**Expect:** one row affected on a valid fresh baseline. No explicit transaction
is opened in this walkthrough; it uses the client's normal autocommit session.

Run the SELECT from step D again to show the stored row.

**Say:**

> “I added one supported configuration choice. This changes reference data,
> not frontend code. It does not create a loan or add new underwriting behavior.”

### F. Show the effect in the browser

Keep MySQL open and switch to the **Borrower workspace**:

1. Click **Refresh**.
2. Open **Purpose preset** under **New draft**.
3. Point to **Equipment repair**.

**Say:**

> “The existing page reads the current metadata and displays the new option.
> Server and SQL validation still apply. A new label cannot bypass principal,
> installment, eligibility or workflow rules.”

If asked about retirement, explain that `IsActive` controls new selections while
historical meaning is preserved. Do not retire the option during this main run;
the following scripted Draft uses it.

### G. If asked to show the table definition

At **`mysql>`**, run this optional read-only command:

```sql
SHOW CREATE TABLE IndicatorValue\G
```

Point to the composite key **(IndicatorCode, ValueCode)** and the column types.
The `\G` terminator displays the definition vertically; it is MySQL syntax.

### H. Return to the normal terminal

```sql
exit;
```

**Expect:** your usual shell prompt. Continue with the next README step. Do not
rerun step 5's one-shot INSERT after adding the row interactively.

## Recovery and quick answers

| Situation / question | Action / answer |
|---|---|
| Already used the old $600 baseline? | Use a new untouched video home; do not claim restored settled loans reproduce the video seed |
| demo4 cannot sign in | Provision user 4 once using the setup command before snapshot; use its saved password afterward |
| EquipmentRepair INSERT conflicts | Baseline already contains it or INSERT ran twice; inspect state or restore the correct video baseline |
| Wrong or missing request ID | Use IDs returned by this run; video IDs are references |
| demo1 unexpectedly passes | Confirm its overdue seed loans were not settled; restore the correct baseline |
| demo4 fails assessment | Inspect conditions, current profile, account and exposure; do not overwrite frozen inputs or announce a Pass |
| Assessment stays Submitted | Submission committed; Retry assessment/recovery handles the original evaluation |
| Need service diagnostics | `bash demo.sh status`, `bash demo.sh logs lending`, `bash demo.sh logs reporting` |
| Restore interrupted | `bash demo.sh recover`, then `restore video-baseline` and `start` |
| Why ODS for dashboard? | Current committed operational activity without waiting for analytics publication |
| Why warehouse plus reporting? | Warehouse prepares/reconciles; publication serves a stable verified report |
| Why not MAX(change_id)? | Allocated IDs can commit out of order; persistent seen IDs avoid skipping late commits |
| What releases the policy lock? | Commit, rollback, or connection termination once MySQL detects it; a waiter's timeout does not release the blocker |
| Why RowVersion too? | Locks serialize execution; versions detect stale intent from a previously loaded screen |
| Why not only AuditEvent? | Events explain actions; typed mirrors retain row versions, validity and attribute history |
| Does restore preserve passwords? | Yes: those saved in the baseline, including demo4; browser sessions are not preserved |

**Keep secrets out of scripts/screenshots. Do not rerun schema builds to fix a UI
error. State what was shown live and what was previously executed evidence.**
