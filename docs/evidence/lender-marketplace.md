# Lender marketplace browser verification

December 3, 2026. The working changes over `2f06b2d` ran against disposable
MySQL 8.4.9 and Lending with Chrome 158 and Playwright 1.65.2.
[Runbook](../Lender_Marketplace.md#install-and-test) ·
[Browser checks](../../tests/marketplace/browser.cjs) ·
[Eligibility and database checks](../../tests/marketplace/live.py)

| Acceptance coverage | Observed result |
| --- | --- |
| FR-11 / RQ-01 / AC-06 | The browser listed 22 eligible requests in pages of 20 and two. Principal and term filters produced the expected IDs. Self-owned, unapproved and funded requests were excluded, and a cursor reused with different filters was rejected. The listing matched the public field allowlist. |
| FR-11 / BR-07 / FR-38 | An approved request disappeared while a competing Submitted request made it unaffordable, then reappeared after cancellation. Restricted ownership, a disabled funding action, and an overdue installment each excluded the request. An expired, otherwise eligible request disappeared at the deadline. A held read snapshot kept its earlier result while an account update committed, and a fresh HTTP read saw the restriction. Browsing inserted no funding evaluation. |
| FR-12–15 / AC-07–08 | The borrower submitted a $600 request and the Administrator approved it from the review screen. The first Lender contributed $350 and later $100. The second Lender contributed the final $150. The request left the list, one loan activated, and the database contained exactly three $200 installments and three Applied commitments. Zero and excess amounts, self-funding and new funding after activation were denied. |
| FR-30 / AC-15 | The browser lost the response to the committed $350 contribution. Reloading restored the same amount and reference. The retry returned the original receipt and created no duplicate. An exact retry after activation returned that same receipt. |
| SEC-03, SEC-04 and FR-28 | Anonymous and Borrower access were denied. Lenders saw aggregate market capacity and only their own commitment history. The credit login could not directly read private envelopes or receipt owners. The audit recorded each contributing Lender and the Lender who initiated activation, with the technical login. |

The borrower and review browser suites, the credit and independent-service
suites, and all 13 console and assessment unit tests passed. The generated
temporal SQL and baseline design checks passed.
