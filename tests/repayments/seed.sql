-- Fictional activation boundary. No assessment or funding command is implied.
START TRANSACTION;
INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash) VALUES
    (71,'fiction71','Fictional Owner','owner71',X'01','fixture-no-login'),
    (72,'fiction72','Fictional Other','owner72',X'02','fixture-no-login');
INSERT INTO UserRole (UserID,RoleCode) VALUES (71,'Borrower'),(72,'Borrower');
INSERT INTO LoanRequest (RequestID,BorrowerID,Purpose,Principal,InstallmentCount,RequestState) VALUES
    (101,71,'Fictional school supplies',600,3,'Funded'),
    (102,71,'Fictional equipment',600,3,'Funded'),
    (103,72,'Fictional inventory',600,3,'Funded'),
    (104,71,'Fictional books',100,6,'Funded');
INSERT INTO Loan (LoanID,RequestID,ActivatedAt,LastEvaluatedAt)
SELECT RequestID+4000,RequestID,Activated,Activated FROM (
    SELECT RequestID,IF(RequestID=103,UTC_DATE()-INTERVAL 45 DAY,UTC_DATE()-INTERVAL 4 MONTH) AS Activated
    FROM LoanRequest
) dates;
INSERT INTO Installment (LoanID,InstallmentNumber,DueDate,ScheduledPrincipal)
SELECT LoanID,i,DATE_ADD(DATE(ActivatedAt),INTERVAL i MONTH),
       IF(LoanID=4104,IF(i=6,16.70,16.66),200.00)
FROM Loan CROSS JOIN (SELECT 1 i UNION ALL SELECT 2 UNION ALL SELECT 3
                      UNION ALL SELECT 4 UNION ALL SELECT 5 UNION ALL SELECT 6) n
WHERE i<=IF(LoanID=4104,6,3);
COMMIT;
