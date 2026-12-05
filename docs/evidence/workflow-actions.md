# Administrator cancellation and recurring expiry

Executed December 5, 2026 on the Priority 2 working tree based on
`d376817a04dee11aaa06def15f4791ad4ccff7d7`. The harness ran Lending, Chrome
through Playwright and MySQL 8.4.9. The January and February 2027 times below
come from the disposable database's controlled UTC clock. The worker used a
one-second polling interval for this run. [Recorded observations](workflow-actions.json)

| Requirement | Observed result |
| --- | --- |
| FR-10 and AC-09, Administrator cancellation | The Administrator found partially funded request 202 by ID from Review Queue. It had two Pending commitments and was outside the stalled-funding list. The signed cancellation returned 200, released both commitments and created zero loans. The browser showed the release count and the Cancelled state. MySQL's event and typed history agreed on Administrator 74, `credit_gateway@localhost`, UTC time and correlation. |
| FR-36 and FR-38, current form and workflow | While the browser held the old 1,000-character form, a fixture change reduced the reason limit to 12. The signed write received 422, retained both Pending commitments and recorded a denied attempt. Opening the form again showed the revised label and limit. The API rejected a stale version and a disabled cancellation transition with 409. |
| Access controls | The Auditor's review queue omitted the cancellation lookup. Direct lookup and cancellation returned 403 for that role. The request also rejected a missing CSRF token, cross-origin submission and a client-supplied actor filter. The expiry login received MySQL access denials for reading requests, writing commitments and opening a human delegation. |
| FR-16 and AC-09, exact funding deadline | Request 203 rejected its final contribution at 2027-02-08 15:00 UTC with 409 `DEADLINE_REACHED`. It was still OpenFunding while the expiry transition was disabled. After re-enabling it, a worker poll at that controlled database time expired the request and released its one commitment. The browser and API showed Expired with zero Pending commitments. No loan was created. |
| Recurrence, restart and audit | An already-running Lending process picked up request 204 one minute later on the database clock. With Lending stopped, request 205 remained OpenFunding past its deadline. Startup caught it up. All three expiry events matched their respective temporal histories and pledge releases, with `funding_expiry_worker@localhost` and a null human actor. Reprocessing an expired request returned zero changes and the original single expiry event remained. |

The existing review queue browser suite passed, including stale decision
metadata, Administrator approvals and rejections, and Auditor redaction. The
credit regression passed the cancellation-versus-activation race and the
strict deadline checks. The signed financing history, Audit Trail browser
regression and nine entitlement unit tests also passed. The populated
signed cutover installed the new grants and preserved ODS and published rows
across a repeat of the workflow add-on installer.

## Reproduce

Run from the repository root using the MySQL, Python, and Playwright setup
described in the [review queue guide](../Review_Queue.md#test).

```bash
WORKFLOW_EVIDENCE=/tmp/workflow-actions.json python tests/workflow_actions/live.py
python tests/review/live.py
python tests/credit/live.py
python tests/audit_trail/upgrade.py
```

[Browser assertions](../../tests/workflow_actions/live.cjs) ·
[API and SQL assertions](../../tests/workflow_actions/live.py) ·
[Deployment and scheduling](../Credit_Workflow.md#recurring-funding-expiry)
