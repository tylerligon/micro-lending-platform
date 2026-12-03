# Review and funding workflow verification

December 3, 2026. The live suite used MySQL 8.4.9, the canonical ODS manifest and a
temporary Lending process. It provisioned fictional users and keys. Successful
cases reached review through ordinary submission and the automatic assessment
worker. The main loan was created by the funding command, then repaid through
the existing borrower API. See [the test harness](../../tests/credit/live.py).

| Case | Observed behavior |
| --- | --- |
| Review and recheck | A passed request opened for exactly 14 days after the final Administrator decision. Manual rejection retained the reason. Premature, unauthorized, stale-version, repeated and automatic-Fail approvals were denied. Changed platform exposure blocked both an approval and a later new contribution, with separate failed evaluations. A stale Current observation did not make an overdue loan eligible. |
| Funding and activation | The first Lender contributed $350 and $100 without creating a loan. A second Lender's $150 applied all three commitments and created one $600 loan with three $200 installments. The new loan accepted a $250 borrower repayment and had $350 outstanding. The smaller concurrent case created one $100 loan with $33.33, $33.33 and $33.34 installments. A January 31, 2028 activation produced due dates on February 29, March 31 and April 30. |
| Denial, replay and concurrency | The API rejected self-funding, over-capacity, nonpositive and fractional-cent contributions, closed requests and conflicting reference reuse. A partial receipt replayed unchanged after activation. A revoked Lender permission blocked replay. A race between different Lenders admitted one final contribution, and concurrent identical retries produced one effect. |
| Rollback, cancellation and expiry | An injected second-installment failure rolled back the final commitment, receipt, loan, schedule and success events. Earlier commitments remained Pending and the same reference succeeded when retried. A cancellation racing final funding produced one terminal state. Separate cancellation and worker expiry each released pending funds with no loan. The funding command refused a contribution at the exact expiry timestamp. |
| Audit and ownership | The new loan appeared in the ODS quarterly activation projection. Activation schedule history recorded the closing Lender, technical account and matching event correlation. Expiry recorded the worker account without a human actor. The Lending runtime could not directly update requests or read private evaluations. |

The service lifecycle and integrated repayment-to-reporting regressions also ran
against disposable MySQL 8.4.9 instances. The release will still need a repeat on
the submitted tag. The broader multi-loan clearance scenario remains a separate acceptance case.
