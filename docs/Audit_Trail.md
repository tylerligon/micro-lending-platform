# Audit Trail

Open `/audit-trail` on Lending or follow **Audit Trail** from the administration
console. An active Administrator or Auditor needs project-wide request and loan
read permissions. The service checks the signed-in person's current
entitlements on every page.

## Search and read history

1. Enter a **Request ID** to query a request and its related history. To search a
   single record, choose its source table and enter the record key. Keys use
   slash-separated ID components in primary-key order. For example, a
   Repayment key has the loan ID followed by the repayment number.
2. Use **Changes over time** to see the old and new values. Filter by an exact
   verified user ID, technical account, or a UTC date window if needed.
   UTC timestamps can include microseconds. The start is inclusive and the
   end is exclusive. The old value can come from a version before the
   requested window.
3. Use **As-of detail** to see which version was effective at a particular UTC
   instant. The time must be within the displayed coverage. At the boundary,
   a version becomes visible at its start and stops being visible at its end.

The grid shows effective times, the source table and record key, the field,
the change operation, both attribution columns and the correlation ID.
**Open** means the version has no recorded end. **Unattributed** means there
is no verified human on that version. Automated work and historical baselines
can still identify the technical account. **NULL** is a recorded missing
value. **Redacted** marks a field whose values the projection withholds.

Both roles see permitted values only. The SQL projection withholds financial
envelopes and free-text evaluation reasons for both roles. It also withholds
terminal explanations from Auditors in the timeline and as-of detail.
Enter the response's `attempt_context_id` under **Failed or denied attempt** to look up a rejection or rollback. The result identifies the source, UTC time, recorded actor, outcome and safe reason. A local fallback entry identifies the Lending session. Attempt lookup omits payment references and private field values.

## Paging and deployment

Lending reads the existing denormalized temporal field view. MySQL returns up
to 20 visible rows plus a lookahead, ordered by effective time, source table,
history ID, and field. The signed continuation applies to the same filters and
signed-in person. Every page uses a fresh, consistent read snapshot. Restart the
search to include a late commit whose effective time was earlier than the
current page boundary.

The [ODS manifest](../database/manifest.txt) includes the
[Audit Trail reader](../database/02_programmability/053_audit_trail.sql).
For an existing signed candidate at `5b414a3`, take a snapshot and stop Lending, Reporting and ODS writers. Set the installer login path, socket, ODS database and runtime account as for the original deployment. From the new checkout, run `bash build/upgrade_lending_forms.sh` followed by `bash build/upgrade_audit_capture.sh`. It installs the signed reader and capture hooks, replaces the old unsigned grant, upgrades the reporting store if present, and validates the ODS census. Restart using the matching application and loader. MySQL DDL commits individually. After a partial DDL failure, keep callers drained and restore the pre-cutover snapshot before retrying. The integrated predecessor upgrade calls the same script.

Lending obtains the person from its authenticated session and signs every Audit Trail lookup. Named SQL timeline and as-of readers use the existing database-login bindings. All history readers query the same typed mirrors. The [release inventory](evidence/audit-coverage.md) lists the permitted mutations, keys, protection and evidence for every installed table.

| HTTP route | Behavior |
| --- | --- |
| GET `/audit-trail` | Displays the sign-in and search screen. |
| GET `/audit-trail/search` | Returns metadata and a bounded page. Filters are `requestId`, `table`, `recordKey`, `from`, `until`, `at`, `actorId`, `technicalAccount` and the optional `after` cursor. An empty query returns role and coverage metadata. |
| GET `/audit-trail/attempt` | Looks up one denied, failed or interrupted attempt by its 32-hex `context` parameter. |

## Browser verification

Use the same MySQL, Python, Node, Playwright, and browser setup as
[borrower repayment](Borrower_Repayment.md#browser-verification).

```sh
python tests/audit_trail/live.py
```

The harness uses disposable MySQL and Lending. Signed-in callers create,
approve, fund and repay a fictional request. Chromium exercises temporal
searches, paging, role redaction, and a permission revocation between pages.
See the [executed results](evidence/audit-trail.md).


## Financing cycle events

In **Financing cycle events**, enter a request ID or its resulting loan ID.
Both searches include the request, evaluations, commitments, notes, resulting loan
and repayments. Search by exact event type or outcome and optional UTC start
(inclusive) and end (exclusive). **More events** continues in timestamp and event-ID
order. Each page returns up to 20 events and checks the signed-in person's current
Administrator or Auditor permissions. The report shows recorded actor, technical
account, initiating person, operation, financial or decision context and permitted
field changes. Outcome choices and their displayed labels come from the registered audit outcomes. The Auditor projection withholds opaque operation references and
terminal explanations. Private assessment envelopes are excluded from both roles.

`GET /history` accepts exactly one of `requestID` or `loanID`, plus optional
`eventType`, `outcome`, `from`, `until` and `after`. For example,
`/history?loanID=501&eventType=RepaymentPosted` returns posted payment events for
the seeded loan. Failed attempts appear when their stored target identifies this
cycle. An older action-only failure can still be looked up by its original correlation
under **Failed or denied attempt**. The report never assigns those attempts by time.

For a populated December 5 acceptance ODS, stop writers, back up the stores and
run `bash build/upgrade_cycle_history.sh` with the installer login path and ODS
settings documented for the audit upgrade. The migration preserves existing
business and audit rows, adds three field definitions, and installs the signed
reader and request-target capture. It then migrates account-status and audit-outcome membership into the existing indicator catalogue. After a partial DDL failure restore the backup
to a fresh instance before retrying. Older supported migrations install this change
as their final step.
