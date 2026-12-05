-- Historical repayment facts for AC-22. The worksheet dates are fixed in UTC.
START TRANSACTION;
INSERT INTO LoanRequest (RequestID,BorrowerID,Purpose,Principal,InstallmentCount,PolicyCode,RequestState,CreatedAt,SubmittedAt)
VALUES (601,1,'First fixture loan',600,6,'D1','Funded','2024-12-01','2024-12-01'),
       (602,1,'Second fixture loan',300,3,'D1','Funded','2024-12-01','2024-12-01'),
       (603,2,'Date boundary fixture loan',300,3,'D1','Funded','2024-12-01','2024-12-01');
INSERT INTO Loan (LoanID,RequestID,ActivatedAt,LastEvaluatedAt)
VALUES (701,601,'2024-12-10','2024-12-10'), (702,602,'2024-12-10','2024-12-10'), (703,603,'2024-12-10','2024-12-10');
INSERT INTO Installment (LoanID,InstallmentNumber,DueDate,ScheduledPrincipal)
VALUES (701,1,'2025-01-10',100),(701,2,'2025-02-10',100),(701,3,'2025-03-10',100),
       (701,4,'2025-04-10',100),(701,5,'2025-05-10',100),(701,6,'2025-06-10',100),
       (702,1,'2025-01-10',100),(702,2,'2025-02-10',100),(702,3,'2025-03-10',100),
       (703,1,'2025-01-10',100),(703,2,'2025-02-10',100),(703,3,'2025-03-10',100);
INSERT INTO OperationReceipt (OperationID,CallerUserID,OperationReference,ActionCode)
VALUES (801,1,'monthly-1','PostRepayment'),(802,1,'monthly-2','PostRepayment'),
       (803,1,'monthly-3','PostRepayment'),(804,1,'monthly-4','PostRepayment'),
       (805,2,'before-monthly','PostRepayment'),(806,2,'after-monthly','PostRepayment');
INSERT INTO Repayment (LoanID,RepaymentNumber,OperationID,Amount,PostedAt)
VALUES (701,1,801,125,'2025-01-01'),(701,2,802,125,'2025-01-31 23:59:59.999999'),
       (701,3,803,150,'2025-02-01'),(702,1,804,200,'2025-03-31 23:59:59.999999'),
       (703,1,805,10,'2024-12-31 23:59:59.999999'),(703,2,806,10,'2025-05-01');
INSERT INTO RepaymentAllocation (LoanID,RepaymentNumber,InstallmentNumber,AllocatedPrincipal)
VALUES (701,1,1,100),(701,1,2,25),(701,2,2,75),(701,2,3,50),(701,3,3,50),(701,3,4,100),
       (702,1,1,100),(702,1,2,100),(703,1,1,10),(703,2,1,10);
COMMIT;
