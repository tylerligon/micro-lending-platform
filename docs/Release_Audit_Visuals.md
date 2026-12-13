# Delegated identity and Audit Trail

The [editable draw.io file](diagrams/Release_Audit_Flow.drawio) contains the sequence for a protected Lending action and the evidence paths available in Audit Trail.

## Delegated identity

[Open the delegated identity SVG](diagrams/18-delegated-identity-audit.svg)

The human actor comes from Lending's authenticated server-side session. Its backend uses a scoped MySQL connection and signs the command using a one-use challenge valid for 30 seconds. Verification binds the actor, action correlation, operation and normalized arguments to the connection and actual MySQL login. The SQL routine definer supplies execution privileges. Audit and history identify the actual login separately from the verified person. [Identity runbook](Delegated_Identity.md) · [Identity test](../tests/identity/live.py)

The business routine checks the current membership, account status, permission, scope and workflow rules as applicable. A credit or submission follow-up obtains a fresh proof on the same connection and active transaction. The database checks the original transaction event and prepared-state digest along with the actor and correlation. Committing or rolling back the preparation invalidates that follow-up. Financial retries use a fresh proof and retain the operation-receipt contract. [Delegation routines](../database/02_programmability/060_delegated_identity.sql) · [Credit and receipt rules](Credit_Workflow.md)

Business effects, required typed history or control capture, and success audit commit together when those records apply. Capture failures roll back those effects. Scheduled activity uses the worker's technical login without a human actor. Service actions can also be linked to a verified initiating person, such as the lender whose final contribution activates a loan. This link is distinct from the service actor and the database login. [Audit coverage](evidence/audit-coverage.md) · [Credit workflow](Credit_Workflow.md)

## Audit outcomes and history reads

[Open the audit outcomes and history SVG](diagrams/19-audit-history-failure.svg)

| Status | What can be recorded |
| --- | --- |
| Proof fails inside the SQL wrapper | The wrapper can record an unauthenticated denial under the actual DB login and a fresh database-generated correlation. The proof supplies no verified person. Raw SQL grant failures can occur before the wrapper is called. |
| HTTP rejection before a business routine | Lending can submit a separately signed failure when it knows the session actor. Requests without a session can use the anonymous failure path. |
| Verified operation rolls back | The financial, workflow, required history and success-audit effects roll back. The application or database failure handler can retain a separate denied or failed attempt with the original verified actor and action correlation. |
| Credit fails an eligibility check | The credit workflow commits the protected evaluation and denial without applying the requested financial effect. |
| Database audit storage is unavailable | Lending can retain a sanitized local observation under the application session with no database login. An interrupted connection can leave the caller's outcome uncertain. Audit Trail reads local fallback only once MySQL authorizes that exact attempt lookup and returns no matching database event. |

The [identity runbook](Delegated_Identity.md#mutation-and-failure-coverage), [delegation routines](../database/02_programmability/060_delegated_identity.sql) and [audit coverage](evidence/audit-coverage.md#lookup-and-cutover) detail the capture and recovery paths.

Audit Trail signs each lookup and checks current privileges for one active Administrator or Auditor role with project-wide request and loan read permissions. The temporal timeline takes safe old and new values from eight typed mirrors. As-of reads choose the version effective at the requested UTC instant using a start-inclusive, end-exclusive validity interval. The SQL projection withholds financial envelopes and free-text evaluation reasons for both roles, and terminal explanations for Auditors. [Audit Trail searches](Audit_Trail.md#search-and-read-history) · [Temporal query](../database/02_programmability/053_audit_trail.sql)

Financing cycle events include recorded actor, technical login, initiating person, outcome and permitted field changes when the target resolves to the selected request or loan. The Auditor's projection also withholds opaque operation references. The attempt read accepts an exact attempt correlation and omits private field values and payment references. [Financing cycle and attempt views](Audit_Trail.md#financing-cycle-events) · [Browser and database evidence](evidence/audit-trail.md)
