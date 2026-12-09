# CS437 · Demo commands and links

[Full speaking script](INTERVIEW_README.md) · [Launcher help](Demo_Launcher.md)

## Terminal setup — existing demo

```bash
cd '/Users/tylerligon/Desktop/everything/Computer Science/CS437/micro-lending-platform'
export CS437_DEMO_HOME=/private/tmp/cs437-video-demo-8
export MYSQL_BASE=/private/tmp/mysql-8.0.46-macos15-arm64
export MYSQL_BIN="$MYSQL_BASE/bin/mysql"
export MYSQLD_BIN="$MYSQL_BASE/bin/mysqld"
export MYSQL_CONFIG_EDITOR_BIN="$MYSQL_BASE/bin/mysql_config_editor"
export MYSQL_TEST_LOGIN_FILE="$CS437_DEMO_HOME/installer.login"
export MYSQL_UNIX_SOCKET="$CS437_DEMO_HOME/mysql.sock"
export MYSQL_LOGIN_PATH=cs437_demo_installer
export ENTITLEMENTS_DATABASE=micro_lending_midterm_demo
bash demo.sh start
bash demo.sh status
```

## Browser profiles and links

| Profile | Login | Pages |
|---|---|---|
| **BORROWER** | `demo1`, then sign out and use `demo4` | [Workspace](http://127.0.0.1:8765/borrower) · [Repayment](http://127.0.0.1:8765/borrower/repayment) |
| **LENDER** | `demo2` | [Marketplace](http://127.0.0.1:8765/marketplace) · [Loans I funded](http://127.0.0.1:8765/operational-reports?view=funded) |
| **ADMIN** | `demo5` | [Administration](http://127.0.0.1:8765/) · [Review queue](http://127.0.0.1:8765/review-queue) |
| **AUDITOR** | `demo6` | [Dashboard](http://127.0.0.1:8766/dashboard) · [Audit Trail](http://127.0.0.1:8765/audit-trail) |

## First half — Anuvik

### 1. Build record and reporting baseline

```bash
bash demo.sh logs build --lines 25
bash demo.sh status
bash demo.sh refresh
bash demo.sh report
```

**Fresh-seed Q4:** `repaid_principal_cents = 45000`.

### 2. Stop Dashboard; seeded payment

```bash
bash demo.sh stop dashboard
```

**BORROWER / demo1 → Repayment → loan 501 → Post repayment `25.00`.**

**Expect:** receipt `501/3`, outstanding `$525` on a fresh seed.

### 3. Restart Dashboard; dashboard and temporal audit

```bash
bash demo.sh start dashboard
```

- **AUDITOR → Dashboard → today's UTC day → Refresh → Repayments posted.**
- **AUDITOR → Audit Trail → Changes over time → Request `101` → Search history.**
- **Isolate payment:** Source `Repayment`, key `501/3`.
- **As-of detail:** choose an instant inside displayed coverage.

### 4. Load, query, replay

```bash
bash demo.sh refresh
bash demo.sh report
```

**Q4 repaid:** `47500` cents.

```bash
bash demo.sh refresh
bash demo.sh report
```

**Expect:** unchanged totals, batch and cutoff.

### 5. Add Equipment repair — once only

```bash
"$MYSQL_BIN" --no-defaults --login-path="$MYSQL_LOGIN_PATH" \
  --protocol=SOCKET --socket="$MYSQL_UNIX_SOCKET" \
  "$ENTITLEMENTS_DATABASE" <<'SQL'
INSERT INTO IndicatorValue (IndicatorCode, ValueCode, Label, DisplayOrder)
VALUES ('RequestPurposePreset', 'EquipmentRepair', 'Equipment repair', 20);
SQL
```

**BORROWER → Workspace → Refresh → Purpose preset → Equipment repair.**

### 6–9. Requests and approval

| Profile | Click / enter |
|---|---|
| demo1 | Save profile: income `2000.00`, external obligations `100.00` |
| demo1 | Equipment repair; principal `550.00`; installments `3` → Create draft |
| demo1 | Edit principal to `600.00` → Save draft changes |
| ADMIN | SubmitRequest / Draft → Disable |
| demo1 | Refresh; Submit unavailable |
| ADMIN | Same transition → Enable |
| demo1 | Refresh → Submit → expect delinquency rejection |
| BORROWER | Sign out demo1 → sign in demo4 |
| demo4 | Save profile: income `2000.00`, external obligations `100.00` |
| demo4 | New Equipment repair request: `505.00`, `3` installments → Submit |
| ADMIN | Review queue → actual $505 Request ID → Review → reason → Approve |

**Handoff state:** demo4 request **OpenFunding**, no contributions yet.

---

## Second half — Tyler

### 10. Funding and schedule

**LENDER → Marketplace → approved $505 request → Fund:**

| Contribution | Expected result |
|---:|---|
| `350.00` | `$155` remaining; no loan yet |
| `155.00` | One loan activates; commitments Applied |

**Loans I funded → new Loan ID → schedule:** `$168.33 / $168.33 / $168.34`.

### 11. Repayment and settlement

**BORROWER / demo4 → Repayment → new Loan ID:**

| Post repayment | Outstanding afterward |
|---:|---:|
| `255.00` | `$250` |
| `105.00` | `$145` |
| `145.00` | `$0`, Repaid |

### 12. Dashboard and history

- **AUDITOR → Dashboard → UTC day → Refresh → all four tiles.**
- **AUDITOR → Audit Trail → Financing cycle events → actual Loan ID → Find events.**
- **AUDITOR → Changes over time → actual Request ID → Search history.**

**Live deltas:** `+2` submissions, `+1` activation, `+$505` funded, `+$530` repaid.

### 13. Final warehouse load and reporting query

```bash
bash demo.sh refresh
bash demo.sh report
```

**Fresh-seed final Q4:** activation `1`, funded cents `50500`, repaid cents `98000`.

```bash
bash demo.sh refresh
bash demo.sh report
```

**Expect:** unchanged replay.

### 14. Service independence and recovery

```bash
bash demo.sh stop reporting
```

**Refresh Dashboard and Lending: both still respond.**

```bash
bash demo.sh start reporting
bash demo.sh stop lending
bash demo.sh status
bash demo.sh report
bash demo.sh refresh
```

**Expect:** published report reads; new load fails while Lending is stopped.

```bash
bash demo.sh start lending
bash demo.sh status
bash demo.sh refresh
bash demo.sh report
```

**Sign in again in browser profiles.**

### 15. Evidence links

[ERD](Executable_Data_Model.md) ·
[draw.io](diagrams/Micro_Lending_ERD.drawio) ·
[Acceptance](../CS437-acceptance-evidence/README.md) ·
[Rollback](../CS437-acceptance-evidence/repay.log) ·
[Paging](evidence/dashboard-financial-drilldowns.md) ·
[Versions](../CS437-acceptance-evidence/followup/object-versions.log) ·
[Migration](../CS437-acceptance-evidence/followup/release-safety.log) ·
[Performance](evidence/scale-ac28-ac47.md) ·
[Traceability](Testing_Index.md)

---

## Direct MySQL — if asked

### Open from the regular terminal

```bash
"$MYSQL_BIN" --no-defaults --login-path="$MYSQL_LOGIN_PATH" \
  --protocol=SOCKET --socket="$MYSQL_UNIX_SOCKET" \
  "$ENTITLEMENTS_DATABASE"
```

### At `mysql>` — SQL only

```sql
SELECT DATABASE(), USER(), CURRENT_USER();
```

```sql
SELECT IndicatorCode, ValueCode, Label, DisplayOrder, IsActive
FROM IndicatorValue
WHERE IndicatorCode = 'RequestPurposePreset'
ORDER BY DisplayOrder, ValueCode;
```

```sql
SHOW CREATE TABLE IndicatorValue\G
```

```sql
SELECT quarter, activated_count,
       funded_principal_cents, repaid_principal_cents,
       batch_id, source_cutoff
FROM micro_lending_reporting.PublishedQuarterly
ORDER BY quarter;
```

```sql
exit;
```

**EquipmentRepair already present: do not insert it again.**

---

## Snapshots — select the stage you need

### Save untouched start — once, after all passwords

```bash
bash demo.sh snapshot video-baseline
bash demo.sh start
```

### Save handoff — once, after approval and before funding

```bash
bash demo.sh snapshot tyler-handoff
bash demo.sh start
```

### Repeat the entire demo

```bash
bash demo.sh restore video-baseline
bash demo.sh start
```

### Repeat Tyler's half only

```bash
bash demo.sh restore tyler-hadnoff
bash demo.sh start
```

### List / diagnose / stop

```bash
bash demo.sh snapshots
bash demo.sh status
bash demo.sh logs lending
bash demo.sh logs reporting
```

**Interrupted restore only:**

```bash
bash demo.sh recover
```

**End session, keep current data:**

```bash
bash demo.sh stop
```

**Use actual IDs from this run. Snapshot/restore stops services. Passwords stay
as saved; browser sessions do not. Do not rebuild an existing practice home.**
