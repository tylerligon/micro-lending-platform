-- Fixture keys, cents and event times match tests/reporting/fixture.json.
START TRANSACTION;
INSERT INTO `User` (UserID, LoginName, DisplayName, PublicAlias, PrivateEmailCipher, PasswordHash)
VALUES (1, 'borrower', 'Borrower', 'b1', X'01', 'fixture'),
       (5, 'auditor', 'Auditor', 'a5', X'01', 'fixture'),
       (301, 'lender1', 'Lender One', 'l1', X'01', 'fixture'),
       (302, 'lender2', 'Lender Two', 'l2', X'01', 'fixture');
INSERT INTO UserRole (UserID, RoleCode) VALUES (1, 'Borrower'), (5, 'Auditor'), (301, 'Lender'), (302, 'Lender');
INSERT INTO LoanRequest (RequestID, BorrowerID, Purpose, Principal, InstallmentCount, PolicyCode, RequestState,
                         CreatedAt, SubmittedAt)
VALUES (201, 1, 'Quarter boundary', 125.49, 3, 'D1', 'Funded', '2026-03-10', '2026-03-11');
INSERT INTO RequestEvaluation (EvaluationID, RequestID, EvaluationKind, AttemptNumber, EvaluatedAt,
                               PlatformBurdenCipher, NoDelinquencyPass, AffordabilityPass, CompletedAt, ContextID)
VALUES (1,201,'Funding',1,'2026-03-31',X'01',1,1,'2026-03-31',UNHEX(LPAD('1',32,'0'))),
       (2,201,'Funding',2,'2026-03-31',X'01',1,1,'2026-03-31',UNHEX(LPAD('2',32,'0')));
INSERT INTO OperationReceipt (OperationID, CallerUserID, OperationReference, ActionCode)
VALUES (1,301,'c1','CommitFunding'), (2,302,'c2','CommitFunding'), (3,1,'p1','PostRepayment');
INSERT INTO FundingCommitment (RequestID, OperationID, EvaluationID, Amount, CommitmentState, CreatedAt, AppliedAt)
VALUES (201,1,1,50.01,'Applied','2026-03-31','2026-03-31 23:59:59.999999'),
       (201,2,2,75.48,'Applied','2026-03-31','2026-03-31 23:59:59.999999');
INSERT INTO Loan (LoanID, RequestID, ActivatedAt, LastEvaluatedAt)
VALUES (401,201,'2026-03-31 23:59:59.999999','2026-03-31 23:59:59.999999');
INSERT INTO Installment (LoanID, InstallmentNumber, DueDate, ScheduledPrincipal)
VALUES (401,1,'2026-04-30',41.83), (401,2,'2026-05-31',41.83), (401,3,'2026-06-30',41.83);
INSERT INTO Repayment (LoanID, RepaymentNumber, OperationID, Amount, PostedAt)
VALUES (401,1,3,23.45,'2026-04-01');
INSERT INTO RepaymentAllocation VALUES (401,1,1,23.45);
COMMIT;
