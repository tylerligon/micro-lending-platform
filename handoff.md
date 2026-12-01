# CS 437 partner handoff

December 1, 2026. **Suggested next ticket: implement automatic assessment of a submitted loan request (FR-08 / AC-04).** Submission already freezes the inputs and creates a submission evaluation. The next missing operation is to finish that evaluation and move the request to `PendingReview` or `Rejected`. This gives the team a real request for the later administrator-review ticket.

## Start from the right checkout

Run `git status -sb` and `git log -1 --oneline` from the micro-lending repository. At handoff, the shared local checkout was at `8fb8b54`, seven commits ahead of its local `origin/main` reference. The quarterly pipeline and its evidence were present as uncommitted work. If you are on another machine, coordinate with your partner to obtain the same revision and pipeline changes before editing shared files such as the SQL manifest or testing index. [Repository and validation commands](README.md)

## What you can rely on

- **Request submission.** Start by reading `sp_prepare_submission` and `sp_submit_request`. Find the insert into `RequestEvaluation` and identify which values the worker will read after the submission transaction commits. Keep the existing submission evaluation ID. [Implemented procedures](database/02_programmability/030_procedures.sql)
- **Dashboard.** The four daily totals and the submitted-request drill-down passed live MySQL, HTTP and browser checks. Paging, revocation and a late commit that forces a refresh were demonstrated. [Dashboard evidence](docs/evidence/dashboard-screen.md)
- **Quarterly reporting.** The same ODS fed DuckDB and a separate MySQL reporting database. A controlled $17.68 repayment changed Q2 repayments from $23.45 to $41.13. Replay preserved that total, and a failed publication left the previous report readable. Posting that repayment through the borrower application is still future work. [Pipeline evidence](docs/evidence/quarterly-pipeline.md)

## First working session

1. **Predict the result before editing.** Read FR-08, BR-07, BR-08 and AC-04. Trace one submission from the request to its evaluation. Write down the frozen inputs, the two condition flags, the allowed transition and the audit event. Compare this with the TDD’s same-connection eligibility and encryption design. [FRD](docs/Functional_Requirements_Document.md) · [TDD](docs/Technical_Design_Document.md)
2. **Find the smallest executable path.** Reuse the submission row, transaction conventions and workflow metadata. Complete the two checks against the retained snapshot, store the result and completion time, and move the request and record its success audit atomically. A later profile edit must leave the assessment unchanged. Choose the internal worker invocation and test organization that fit the existing code. Keep administrator approval and opening funding for AC-05.
3. **Test the boundary and failure cases on disposable MySQL.** Use a $600 request over three installments. “Available” below means frozen monthly income less external obligations and the retained burden from other platform credit.

| Case | Expected result |
|---|---|
| $200.00 available, no outstanding delinquency | Both conditions pass. The request becomes `PendingReview`. |
| $199.99 available, no outstanding delinquency | Affordability fails. The request becomes `Rejected` and the failed condition is identifiable. |
| $200.00 available, outstanding delinquency | Affordability passes, the delinquency check fails, and the request becomes `Rejected`. |
| Failure before the assessment transaction commits, followed by retry | The request stays `Submitted` after failure, with no completed evaluation or success event. Retry completes the original evaluation exactly once. |

4. **Leave evidence someone else can reproduce.** Record the command, revision, expected and actual results, plus sanitized before/after rows. Check that a repeated invocation cannot create a second completed evaluation or success event. Add the evidence link to AC-04 in the [testing index](docs/Testing_Index.md). Keep private financial inputs, keys and credentials out of logs.

## Where your input matters

The $200 boundary, frozen-input rule and resulting states are agreed business behavior. You own the implementation choices. In particular, check whether the worker can obtain verified frozen values through the trusted path described in the TDD. The old fixture uses placeholder ciphertext. If the trusted path is missing, document the dependency and propose the smallest testable implementation to your partner. You can still prepare the boundary fixtures and rollback assertions while deciding. A test driven only by hardcoded plaintext is useful arithmetic evidence; AC-04 also needs an actual submitted request processed through the controlled path.

At handback, show one pass, one rejection and one retry. Add a short note with **what you chose, why, what ran, and what still needs a decision**. If you find a better sequencing choice, identify the dependency it resolves and propose it before changing the lending rules.
