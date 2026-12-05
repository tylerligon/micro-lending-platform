# Borrower repayment form

Executed December 2, 2026 against the shared checkout based on `f2b85ac`. The run used a new socket-only MySQL 8.0.46 instance and a loopback application with real headless Chrome. The loan and schedule were seeded at the activation boundary. [Loan fixture](../../tests/repayments/seed.sql)

## Reproduce

From the repository root, use Python 3.12 with PyMySQL and Node with Playwright. Set `MYSQLD_BIN` and `MYSQL_CLIENT_BIN` to MySQL 8 binaries. Set `NODE_PATH` if Playwright is installed outside the project. Set `CHROMIUM_BIN` to a Chromium or Chrome executable if Playwright's configured browser is unavailable.

```sh
python -u tests/repayments/form_live.py
```

The harness creates its own schema, accounts, signing key and browser session. Native MySQL initialization needed scoped host execution on macOS because it crashed in the workspace sandbox. [HTTP and SQL test](../../tests/repayments/form_live.py) · [Browser test](../../tests/repayments/form_browser.cjs)

| Check | Observed |
| --- | --- |
| Authenticated ownership | The owner saw loans 4101, 4102 and 4104. The second borrower saw 4103. Access to another borrower's loan and to a missing loan returned the same HTTP 403 code. Anonymous requests, Administrator loan listing, injected actor/role fields, and forbidden CSRF or Origin attempts were denied. |
| Partial repayment | Posting simulated $250 to loan 4101 returned HTTP 201, allocated $200 and $50 to installments 1 and 2, and left $350 outstanding. A three-decimal amount and a $601 overpayment were rejected. |
| Metadata-only change | Administrator 73 changed the amount format from optional decimals to exactly two decimals. Revision 2 retained the Administrator role, maintenance MySQL account, timestamp and correlation. A borrower attempting the setting change, a stale administrator edit and direct table mutation were denied. |
| Stale and direct submissions | Chrome opened revision 1 before the change. Its old submit returned HTTP 409. Refresh displayed the new formatting rule and the browser rejected an integer string. A direct request with an integer string returned HTTP 400. A correctly formatted value with the obsolete revision still returned HTTP 409. |
| Replay and outcome recovery | The earlier $250 request returned byte-identical HTTP 201 receipt content after the metadata change. A changed amount with the same reference returned HTTP 409. Chrome posted $350, lost the response, reloaded and retried with the original key. The returned receipt was byte-identical and showed $150/$200 allocations, $0 outstanding and state Repaid. |
| Durable and attributable result | Loan 4101 had two payments, two posting events and one completion event. The seeded other loans stayed Active. Both repayment-history rows identified verified user 71 and the dedicated signer account. An old session lost access on the next attempt after posting permission was removed. |
| Restricted borrower | After the shared sign-in change, a Restricted borrower signed in, saw loan 4103 only, received HTTP 403 on loan 4101, and posted $1.00 to loan 4103, leaving $599.00 outstanding. |

## Integration and installation

- Install [036_repayment_form.sql](../../database/02_programmability/036_repayment_form.sql) after `035_repayments.sql`. The console needs `EXECUTE` on `sp_list_repayment_loans` and `sp_read_repayment_form`. The separately configured delegated identity account executes the verified wrapper, which invokes `sp_post_repayment`. [Form grants](../../database/repayment_form_grants.sql) · [Identity adapter](../../app/delegated_identity.py) · [Identity SQL](../../database/02_programmability/060_delegated_identity.sql)
- The shared router calls `borrower_repayments.matches(method, path)` and `borrower_repayments.handle(handler, session, error_type=ActionError)`. Serve the sign-in shell at `GET /borrower/repayments`. Establish the authenticated session for the data routes and verify CSRF for POST. [Route handlers](../../app/borrower_repayments.py)
- `GET /api/v1/me/repayment-loans` returns up to 50 owned loan identifiers and a cursor. `GET /api/v1/loans/{id}/repayment-form` returns the owned balance and field definitions. `POST /api/v1/loans/{id}/repayments` accepts a decimal-string `amount`, optional string `formRevision` and required `Idempotency-Key` header. Without a revision, the request still uses current server validation.
- A trusted maintenance MySQL account can receive `EXECUTE` on `sp_set_repayment_amount_format`. The maintenance runner supplies its authenticated application administrator identity. On revision 1, call `CALL sp_set_repayment_amount_format(<administrator id>, 'Administrator', 2, 1)`. A refresh then displays revision 2. Each amount remains representable to the cent. The metadata revision table preserves the configuration record. Grant the setter to the maintenance account only. The borrower runtime requires no access to the setter or metadata table.

## Boundaries

The route validates against the committed metadata snapshot read for that submission. An administrator can commit a revision while a previously validated request is in flight between the form read and posting. The later payment transaction independently rechecks authorization, ownership, the amount and the loan state. Known references go to the original command for exact replay and conflict detection.

The delegated identity pilot covers the financial write. The form read uses the existing trusted console's session actor and its scoped read procedure. The maintenance setter also uses the trusted gateway actor contract. This run demonstrates the repayment and metadata portions of AC-19, AC-25 and AC-33. Full request-to-activation coverage depends on the review and funding integration.

The existing repayment-command regression also passed directly against the shared checkout after the object census matched the installed schema. It covered interrupted and concurrent posts, oldest-first allocation, Restricted owner posting at the database layer, one completion, and replay of a historical receipt. [Posting regression](../../tests/repayments/live.py)
