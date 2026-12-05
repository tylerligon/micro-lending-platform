# Tyler’s CS 437 handoff · December 2

## Your task

Continue the automatic loan assessment from the first handoff (FR-08, AC-04). Keep any work already on your branch. My local reference commit is f2b85ac. If your checkout differs, send me your branch and short commit hash so we can compare before merging.

Submission already creates a RequestEvaluation and freezes the inputs. Finish that same evaluation using the values captured at submission. Save the affordability and delinquency results, reason and completion time. In the same transaction, move a passing request to PendingReview or a failing one to Rejected and record the audit event. The administrator-review session picks up at PendingReview.

Start with sp_prepare_submission and sp_submit_request in database/02_programmability/030_procedures.sql and AC-04 in docs/Functional_Requirements_Document.md. You own how the worker is invoked. If the trusted path for reading frozen financial inputs is missing, flag it and continue with the transaction and boundary tests. The existing sample ciphertext is a placeholder.

## What to test

For a $600 request over three months, $200.00 available per month passes and $199.99 fails. An outstanding delinquent loan fails even when the borrower can afford the payment. Editing the current profile after submission must leave the assessment unchanged. Interrupt the assessment before commit, confirm the request stays Submitted, then retry and verify one completed evaluation and one success event.

## What to send back

Send your branch and commit, the command that runs the tests, and a short example of a pass, a rejection and a retry. Flag any design decision you want to discuss. The other sessions own administrator review and funding, the borrower repayment form, database identity and the Audit Trail screen.
