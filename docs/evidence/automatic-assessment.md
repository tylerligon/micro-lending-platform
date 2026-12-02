# Automatic assessment audit and evidence — December 2, 2026

Source: `f2b85ac` plus the assessment implementation in the same commit as this
file, on `main`. MySQL 26.7.0. No remote push or development-data migration was
performed. [Implementation, worker contract and commands](../Assessment.md).

## Handoff audit

The second download, `2.md`, is the December 1 handoff (also present as repository
`handoff.md`). It references an older `8fb8b54` checkout. The December 2 handoff
references `f2b85ac`; `git pull --ff-only origin main` now obtained that revision.
Both assign FR-08/AC-04 and reserve administrator review for the partner.

The earlier local `89b8e52` implementation was not on main. Its arithmetic,
transaction and retry code were reused, but these gaps needed correction:

- Read/decrypt/finish must hold one reserved connection and an active prepare
  transaction; a saved snapshot alone is insufficient evidence of that protocol.
- The decoder needs the retained ContextID to authenticate evaluation burden;
  EvaluationID is not its TDD cryptographic binding.
- Hardcoded plaintext boundary calls do not prove a submitted request passes
  through the authenticated worker. Live encrypted submissions were added.
- Integration must use workflow metadata and account for dashboard/history
  triggers, the manifest, executable object census and the AC-04 testing index.

The authenticated reader was absent from the checkout. The smallest testable
addition is an ML1 AES-GCM reader with caller-injected keys, two restricted SQL
routines, and a callable internal worker. No production keys, browser route,
administrator decision handler or funding behavior were added.

## Executed checks

Run from repository root:

```sh
PYTHON_BIN=/private/tmp/cs437-assessment-venv/bin/python bash build/test_assessment.sh
bash build/test_early_workflows.sh
bash tests/assessment/upgrade.sh
```

The first command passed **26 SQL assertions and 4 Python unit tests**, then the
live authenticated worker scenarios. The complete manifest census passed:
33 tables, 287 columns, 34 foreign keys, 67 checks, 50 procedures, 4 functions,
8 views and 55 triggers. Existing early-workflow tests passed **87 checks**.
The populated upgrade preserved request/evaluation/audit/history counts; rerun
was refused. Test databases and temporary worker account were removed on success.
The first upgrade-test attempt correctly hit the historical sample seed's
allowed-database guard. The final reproducible test instead creates its own
submitted request through the existing submission procedures.

Expected and actual results agreed:

| Scenario (fictional inputs) | Actual |
| --- | --- |
| $600/3, $200 available | PendingReview, Pass, both flags true |
| $600/3, $199.99 available | Rejected, Fail, affordability false |
| $600/3, $200 available with unpaid overdue loan | Rejected, Fail, affordability true and no-delinquency false |
| Current profile changed after submission | Frozen input still determines Pass |
| AuditChange exception before commit | Submitted, incomplete original evaluation, zero success events; history write rolled back |
| Retry and duplicate invocation | Original EvaluationID/result/time; exactly one AssessmentCompleted event |
| Two concurrent worker connections | Same result, one completion and one success event |
| Corrupted authenticated ciphertext | Rejected by decoder; request/evaluation unchanged |
| Finish without prepare or after commit | Denied; no assessment completion |
| Worker direct table read/write | SQL privilege denial |

Sanitized live before/after rows (no keys, envelopes or plaintext amounts):

| Point | RequestState | Result | Completed | Success events | Evaluation history rows |
| --- | --- | --- | ---: | ---: | ---: |
| Interrupted | Submitted | NULL | 0 | 0 | 1 |
| Pass then retry | PendingReview | Pass | 1 | 1 | 2 |
| Rejection | Rejected | Fail | 1 | 1 | 2 |

History correlation was also checked against the submission context. Unit tests
reject wrong request/context binding, tampering, truncation and unknown keys.
The SQL suite checks rounding remainder, nonzero other-request burden, frozen
results and replay after simulated review progression.

## Remaining decisions

The deployment must supply production key management, valid submission envelopes,
service-account provisioning and job invocation/retry scheduling. Legacy sample
ciphertext is not valid input to the worker. The interruption test injects a SQL
exception; it does not claim a process-kill/network-partition experiment. No live
borrower UI or administrator review flow was exercised. Those deployment and
cross-session acceptance checks remain open; the controlled submitted-request
assessment path now has executable evidence.
