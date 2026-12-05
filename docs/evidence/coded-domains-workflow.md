# Coded domains and workflow acceptance

December 5, 2026. The suites ran against disposable MySQL 8.0.46 and Chrome
158.0.8127.108 with Playwright 1.62.1. The upgrade started from a populated
database built from commit `4280c8d4615005ed6e693dcf0427f1cd82d92f6e`.

| Case | Observed result |
| --- | --- |
| AC-33 | On refresh, Chrome picked up the shorter purpose limit and the retired term disappeared from the choices. The service rejected stale submissions for those fields. Chrome blocked a $99 draft before making a POST, and posting the same amount directly returned 422 for principal. |
| AC-34 | The local SQL installer published `EquipmentRepair` with [one INSERT](../Borrower_Intake.md#publish-a-purpose-preset). The same browser session showed **Equipment repair** between **Home repairs** and **Course materials** after refresh. The normal create action saved the label on a six-installment Draft, and edit saved **Course materials**. Both writes appeared in the request audit with the borrower and intake SQL account. The intake account could execute the scoped write and was denied direct catalogue INSERT. |
| AC-34 denials and report | HTTP and the scoped SQL command rejected `equipmentrepair` and `Unregistered`. SQL also rejected a mismatched label and a four-installment selection. Constraints rejected a catalogue value of four and the request-state values `EquipmentRepair` and `draft`. In a controlled fixture, Chrome displayed **Unmapped term (6)** when the retained term lacked a catalogue entry. Restoring the entry restored the label. |
| AC-35 request workflow | The owner submitted and reached PendingReview or Rejected according to the assessment. A different borrower could not edit a legal Draft. Disabling Submit rejected the direct SQL and HTTP calls, with an audited administrator toggle and unchanged request, evaluation and success audit rows. The owner could not edit a Rejected request even with its current version. The review suite independently exercised authorization, approval and rejection, and a disabled decision. |
| AC-35 account workflow | The original setter accepted `Inactive` → `Restricted`. The guard now rejects that edge through both the setter and direct SQL. The account version and success audit remain at their prior values. `Inactive` → `Active` → `Restricted` passed through the setter. |
| Populated upgrade | The preset and account guard fragments installed on the populated base and passed object validation at 35 tables, 302 columns, 34 foreign keys, 68 checks, 78 procedures, four functions, eight views and 60 triggers. Ten business, audit and temporal tables matched their pre-upgrade rows. A newly granted intake account saved a preset-backed draft, and the guard rejected the illegal account transition while allowing reactivation. |

The preset is a choice for filling the existing purpose field. MySQL keeps the
resolved label as the recorded purpose. The term-report fixture covers a retained
code with a missing reference label. Release-wide metadata adoption and
publication audit outside this path remain follow-up work.

```sh
python -u tests/borrower/live.py
python -u tests/review/live.py
python -m unittest discover -s tests/entitlements -v
python -m unittest discover -s tests -v
```

The [intake runbook](../Borrower_Intake.md#browser-verification) describes the
disposable browser harness and MySQL settings.
