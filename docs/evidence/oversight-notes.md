# FR-23 and AC-18 oversight notes

The console’s Oversight notes page loads a request or loan history. Administrators can post a reason and optionally reference an earlier note on that target. Auditors can read the same history. The API uses `GET /notes?loanID=501` or `GET /notes?requestID=101` and `POST /notes`. The post body accepts exactly one target, `noteText` and an optional `correctsNoteID`. The creation receipt contains `noteID` and `createdAt`. History returns up to 50 records with a continuation cursor.

MySQL checks live `note.read` or `note.append` authority under the entitlement policy lock. Each correction inserts a row after finding an existing note on the identical request or loan. Update and delete guards protect both original and correction rows. The existing console database identity receives execute permission on the two routines. The note, dated in UTC, commits with a `NoteAppended` event linking the author, role, technical account, correlation ID, target and prior note ID where present. The audit event stores identifiers. The reason stays in the role-gated note history. [SQL](../../database/02_programmability/037_oversight_notes.sql) · [Grants](../../database/oversight_notes_grants.sql)

| Verified on disposable MySQL 8.0.46 and Chrome | Result |
| --- | --- |
| Administrator appends a loan note and a same-loan correction | Both new rows and both seeded rows remained readable. The correction pointed to the original. The request route accepted a follow-up, and Chrome appended and corrected a request note. |
| Loan balance and retained financial records | Loan 501’s outstanding principal stayed at $550.00. Before and after snapshots of requests, evaluations, commitments, receipts, loans, installments, repayments and allocations matched. |
| Visibility and denials | Auditor history matched Administrator history and showed no append control. A revoked Auditor session immediately lost read access. Borrower and Lender requests, anonymous requests, missing CSRF, mismatched targets, edits and deletes were denied. |
| Audit and rollback | Successful appends carried the expected audited target and correction fields. A cross-loan correction recorded a denial with its target and correlation. An injected audit insert failure rolled back the note and retained a separate failed attempt. |

Run `python -u tests/oversight/live.py --browser` from the repository root with the application and reporting dependencies installed. Set `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` to MySQL 8 executables. The browser option uses Playwright and `CHROMIUM_BIN`. [Live test](../../tests/oversight/live.py) · [Browser test](../../tests/oversight/browser.cjs)

The fixture used a seeded passing submission assessment for request 101 and a funded loan with existing payments. Tyler owns the automatic assessment path. Deployment and delegated identity acceptance remain with the instructor. This feature uses the existing trusted console gateway.
