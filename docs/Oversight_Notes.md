# Oversight notes

Open **Oversight notes** from the Lending administration console, or go to
`/admin/oversight-notes`. Select **Request** or **Loan**, enter the record ID,
and load its notes. The review detail and delinquency result screens link
directly to notes for their selected record.

An active Administrator with note access can append a follow-up. Enter the
note and its reason together in **Note and reason**. To correct an earlier
note, use **Correct note #…** on that note, or enter its ID in **Corrects note
ID**. The correction must reference an existing note on the same request or
loan. Both entries remain visible. Notes show the verified Administrator ID
and database-assigned UTC timestamp. History shows up to 20 notes at a time,
newest first. Use **Older notes** and **Newest notes** to move through it.

An active Auditor with note access can read the same history. Borrower and
Lender roles have no note access. The review queue uses the latest timestamp
for request notes without including their text.

## API and database rules

| Route | Permission and input | Result |
| --- | --- | --- |
| `GET /admin/oversight-notes/list` | Active Administrator or Auditor with `note.read/ALL`. Pass exactly one of `requestID` or `loanID` to read notes. Optional `before` is an exclusive note ID cursor. Omit all filters to check access. | `canAppend`, `items`, and `nextBefore`. Note items contain the ID, author ID, UTC time, text and correction ID. |
| `POST /notes` | Active Administrator with `note.append/ALL`. Use the Lending session and `X-CSRF-Token`. Pass exactly one target ID, nonblank `noteText` of up to 4,000 characters, and optional `correctsNoteID`. IDs may be positive integers or decimal strings. | HTTP 201 with `noteID` and UTC `createdAt`. |

Lending supplies the signed-in identity to MySQL. The append routine verifies
the current permission, assigns the timestamp, and commits the note and its
`NoteAppended` audit event together. Audit changes retain target and correction
IDs. Note text stays in the protected notes table and is excluded from the
audit event and request telemetry. The runtime can execute the controlled
routines. MySQL rejects direct runtime reads and writes and uses triggers to
prevent updates and deletes. Appends leave eligibility decisions, loan terms,
schedules, repayments and balances intact.

If the browser reports an unconfirmed save, load the newest notes and check
for the entry before submitting again. The browser never replays an append
automatically.

## Install and verify

The [canonical ODS manifest](../database/manifest.txt) installs the permissions,
triggers and procedures. For an existing ODS already running the delinquency
release, back up the ODS and stop Lending while applying
[`055_oversight_notes.sql`](../database/02_programmability/055_oversight_notes.sql)
once. Then run
[object validation](../database/05_validation/010_object_validation.sql) and
reapply [Lending grants](../database/lending_service_grants.sql) using the
deployed database and account names. Restart Lending. Existing notes and
financial rows stay in place.

Use the MySQL, Python, Node, Playwright and Chrome or Chromium setup in the
[borrower repayment guide](Borrower_Repayment.md#browser-verification).

```sh
python tests/oversight_notes/live.py
```

The suite starts disposable MySQL and Lending. It exercises both note targets,
browser paging and corrections, role scopes and revocation, database write
protection and rollback when the required audit write fails.
See the [executed results](evidence/oversight-notes.md).
