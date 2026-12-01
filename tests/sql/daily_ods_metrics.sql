-- Fictional ODS facts. Load once into the disposable dashboard test database.
START TRANSACTION;

INSERT INTO `User` (UserID, LoginName, DisplayName, PublicAlias, PrivateEmailCipher, PasswordHash)
VALUES (1, 'borrower1', 'Borrower One', 'b1', X'01', 'fixture-not-a-login'),
       (2, 'lender1', 'Lender One', 'l1', X'01', 'fixture-not-a-login'),
       (3, 'lender2', 'Lender Two', 'l2', X'01', 'fixture-not-a-login'),
       (4, 'borrower2', 'Borrower Two', 'b2', X'01', 'fixture-not-a-login'),
       (5, 'admin', 'Administrator', 'admin', X'01', 'fixture-not-a-login'),
       (6, 'auditor', 'Auditor', 'auditor', X'01', 'fixture-not-a-login'),
       (7, 'dual', 'Dual Role', 'dual', X'01', 'fixture-not-a-login');
INSERT INTO UserRole (UserID, RoleCode)
VALUES (1, 'Borrower'), (2, 'Lender'), (3, 'Lender'), (4, 'Borrower'),
       (5, 'Administrator'), (6, 'Auditor'), (7, 'Borrower'), (7, 'Lender');

INSERT INTO LoanRequest (RequestID, BorrowerID, Purpose, Principal, InstallmentCount,
                         PolicyCode, RequestState, CreatedAt, SubmittedAt)
VALUES (101, 1, 'Previous day activation', 300.00, 3, 'D1', 'Funded', '2026-09-10', '2026-09-11 23:59:59.999999'),
       (102, 4, 'Start midnight activation', 600.01, 3, 'D1', 'Funded', '2026-09-10', '2026-09-11 10:00:00'),
       (103, 1, 'Start midnight submission', 120.00, 3, 'D1', 'Submitted', '2026-09-11', '2026-09-12 00:00:00'),
       (104, 1, 'Exactly at cutoff activation', 600.01, 3, 'D1', 'Funded', '2026-09-11', '2026-09-12 11:00:00'),
       (106, 4, 'Next midnight', 100.08, 3, 'D1', 'Funded', '2026-09-12', '2026-09-13 00:00:00'),
       (107, 4, 'Just after next midnight', 100.09, 3, 'D1', 'Funded', '2026-09-12', '2026-09-13 00:00:00.000001'),
       (108, 7, 'Draft created on selected day', 180.00, 3, NULL, 'Draft', '2026-09-12', NULL),
       (109, 1, 'Submission exactly at cutoff', 200.00, 3, 'D1', 'OpenFunding', '2026-09-11', '2026-09-12 12:00:00'),
       (110, 4, 'Expired with released funding', 150.00, 3, 'D1', 'Expired', '2026-09-10', '2026-09-11 10:00:00');

INSERT INTO Loan (LoanID, RequestID, ActivatedAt, LastEvaluatedAt)
VALUES (501, 101, '2026-09-11 23:59:59.999999', '2026-09-11 23:59:59.999999'),
       (502, 102, '2026-09-12 00:00:00', '2026-09-12 00:00:00'),
       (504, 104, '2026-09-12 12:00:00', '2026-09-12 12:00:00'),
       (506, 106, '2026-09-13 00:00:00', '2026-09-13 00:00:00'),
       (507, 107, '2026-09-13 00:00:00.000001', '2026-09-13 00:00:00.000001');

INSERT INTO RequestEvaluation (EvaluationID, RequestID, EvaluationKind, AttemptNumber,
                               EvaluatedAt, PlatformBurdenCipher, NoDelinquencyPass,
                               AffordabilityPass, CompletedAt, ContextID)
VALUES (301, 102, 'Funding', 1, '2026-09-11 22:00:00', X'01', 1, 1, '2026-09-11 22:00:00', UNHEX(LPAD('301', 32, '0'))),
       (302, 102, 'Funding', 2, '2026-09-11 23:00:00', X'01', 1, 1, '2026-09-11 23:00:00', UNHEX(LPAD('302', 32, '0'))),
       (303, 102, 'Funding', 3, '2026-09-12 00:00:00', X'01', 1, 1, '2026-09-12 00:00:00', UNHEX(LPAD('303', 32, '0'))),
       (304, 104, 'Funding', 1, '2026-09-12 12:00:00', X'01', 1, 1, '2026-09-12 12:00:00', UNHEX(LPAD('304', 32, '0'))),
       (305, 109, 'Funding', 1, '2026-09-12 12:01:00', X'01', 1, 1, '2026-09-12 12:01:00', UNHEX(LPAD('305', 32, '0'))),
       (306, 110, 'Funding', 1, '2026-09-11 12:01:00', X'01', 1, 1, '2026-09-11 12:01:00', UNHEX(LPAD('306', 32, '0')));

INSERT INTO OperationReceipt (OperationID, CallerUserID, OperationReference, ActionCode)
VALUES (401, 2, 'contribution1', 'CommitFunding'), (402, 2, 'contribution2', 'CommitFunding'),
       (403, 3, 'contribution3', 'CommitFunding'), (404, 3, 'contribution4', 'CommitFunding'),
       (405, 2, 'pending', 'CommitFunding'), (406, 3, 'released', 'CommitFunding'),
       (601, 1, 'payment-before-day', 'PostRepayment'), (602, 4, 'payment-at-midnight', 'PostRepayment'),
       (603, 4, 'payment-second', 'PostRepayment'), (604, 1, 'payment-cutoff-first', 'PostRepayment'),
       (605, 1, 'payment-cutoff-second', 'PostRepayment'), (607, 1, 'payment-before-midnight', 'PostRepayment'),
       (608, 1, 'payment-next-midnight', 'PostRepayment'), (609, 1, 'payment-after-midnight', 'PostRepayment');

-- The first lender contributes twice. The equal-principal loans still count twice.
INSERT INTO FundingCommitment (RequestID, OperationID, EvaluationID, Amount, CommitmentState,
                               CreatedAt, AppliedAt, ReleasedAt)
VALUES (102, 401, 301, 300.01, 'Applied', '2026-09-11 22:00:00', '2026-09-12 00:00:00', NULL),
       (102, 402, 302, 200.00, 'Applied', '2026-09-11 23:00:00', '2026-09-12 00:00:00', NULL),
       (102, 403, 303, 100.00, 'Applied', '2026-09-12 00:00:00', '2026-09-12 00:00:00', NULL),
       (104, 404, 304, 600.01, 'Applied', '2026-09-12 12:00:00', '2026-09-12 12:00:00', NULL),
       (109, 405, 305, 25.00, 'Pending', '2026-09-12 12:01:00', NULL, NULL),
       (110, 406, 306, 30.00, 'Released', '2026-09-11 12:01:00', NULL, '2026-09-12 09:00:00');

INSERT INTO Installment (LoanID, InstallmentNumber, DueDate, ScheduledPrincipal)
VALUES (501, 1, '2026-10-11', 100.00), (501, 2, '2026-11-11', 100.00), (501, 3, '2026-12-11', 100.00),
       (502, 1, '2026-10-12', 200.00), (502, 2, '2026-11-12', 200.00), (502, 3, '2026-12-12', 200.01),
       (504, 1, '2026-10-12', 200.00), (504, 2, '2026-11-12', 200.00), (504, 3, '2026-12-12', 200.01);

INSERT INTO Repayment (LoanID, RepaymentNumber, OperationID, Amount, PostedAt)
VALUES (501, 1, 601, 12.34, '2026-09-11 23:59:59.999999'),
       (502, 1, 602, 200.02, '2026-09-12 00:00:00'),
       (502, 2, 603, 199.99, '2026-09-12 09:00:00'),
       (504, 1, 604, 10.01, '2026-09-12 12:00:00'),
       (501, 2, 605, 10.01, '2026-09-12 12:00:00'),
       (501, 4, 607, 3.33, '2026-09-12 23:59:59.999999'),
       (501, 5, 608, 4.44, '2026-09-13 00:00:00'),
       (501, 6, 609, 5.55, '2026-09-13 00:00:00.000001');

INSERT INTO RepaymentAllocation (LoanID, RepaymentNumber, InstallmentNumber, AllocatedPrincipal)
VALUES (501, 1, 1, 12.34), (502, 1, 1, 200.00), (502, 1, 2, 0.02),
       (502, 2, 2, 199.98), (502, 2, 3, 0.01), (504, 1, 1, 10.01), (501, 2, 1, 10.01),
       (501, 4, 1, 3.33), (501, 5, 1, 4.44), (501, 6, 1, 5.55);

COMMIT;
