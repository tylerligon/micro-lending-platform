-- Install all capture objects before initializing the warehouse. The first load
-- reads existing loans/payments and the visible journal in one InnoDB snapshot.
-- No synthetic historical change IDs or commit timestamps are needed.
CREATE TABLE QuarterlyChange (
    change_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    loan_id BIGINT UNSIGNED NOT NULL,
    repayment_number INT UNSIGNED NOT NULL
) ENGINE = InnoDB;

-- The ETL account needs SELECT on these two views and the journal only.
-- Definer rights let it read the approved fields without base-table grants.
CREATE SQL SECURITY DEFINER VIEW QuarterlyActivation AS
SELECT l.LoanID AS loan_id, l.ActivatedAt AS event_at,
       CAST(q.Principal * 100 AS DECIMAL(18,0)) AS principal_cents
FROM Loan AS l JOIN LoanRequest AS q ON q.RequestID = l.RequestID;

CREATE SQL SECURITY DEFINER VIEW QuarterlyRepayment AS
SELECT LoanID AS loan_id, RepaymentNumber AS repayment_number,
       PostedAt AS event_at, CAST(Amount * 100 AS DECIMAL(18,0)) AS principal_cents
FROM Repayment;

-- A zero repayment number denotes an activation. Real repayment numbers are
-- strictly positive. Tombstones retain keys, so there are no FKs to live rows.
-- Every insert below shares the originating DML transaction, including aborts.
DELIMITER //
CREATE TRIGGER trg_quarterly_loan_insert AFTER INSERT ON Loan
FOR EACH ROW
    INSERT INTO QuarterlyChange (loan_id, repayment_number) VALUES (NEW.LoanID, 0) //

CREATE TRIGGER trg_quarterly_loan_update AFTER UPDATE ON Loan
FOR EACH ROW
BEGIN
    IF OLD.LoanID <> NEW.LoanID THEN
        INSERT INTO QuarterlyChange (loan_id, repayment_number) VALUES (OLD.LoanID, 0);
    END IF;
    IF OLD.LoanID <> NEW.LoanID OR OLD.RequestID <> NEW.RequestID
       OR OLD.ActivatedAt <> NEW.ActivatedAt THEN
        INSERT INTO QuarterlyChange (loan_id, repayment_number) VALUES (NEW.LoanID, 0);
    END IF;
END //

CREATE TRIGGER trg_quarterly_loan_delete AFTER DELETE ON Loan
FOR EACH ROW
    INSERT INTO QuarterlyChange (loan_id, repayment_number) VALUES (OLD.LoanID, 0) //

CREATE TRIGGER trg_quarterly_principal_update AFTER UPDATE ON LoanRequest
FOR EACH ROW
BEGIN
    IF NEW.Principal <> OLD.Principal THEN
        -- The FK check for a new/reassigned loan locks its parent request.
        -- A current read here sees a loan even if it committed after this
        -- transaction's first snapshot. Later assignments journal themselves.
        INSERT INTO QuarterlyChange (loan_id, repayment_number)
        SELECT LoanID, 0 FROM Loan WHERE RequestID = NEW.RequestID FOR SHARE;
    END IF;
END //

CREATE TRIGGER trg_quarterly_repayment_insert AFTER INSERT ON Repayment
FOR EACH ROW
    INSERT INTO QuarterlyChange (loan_id, repayment_number)
    VALUES (NEW.LoanID, NEW.RepaymentNumber) //

CREATE TRIGGER trg_quarterly_repayment_update AFTER UPDATE ON Repayment
FOR EACH ROW
BEGIN
    IF OLD.LoanID <> NEW.LoanID OR OLD.RepaymentNumber <> NEW.RepaymentNumber THEN
        INSERT INTO QuarterlyChange (loan_id, repayment_number)
        VALUES (OLD.LoanID, OLD.RepaymentNumber);
    END IF;
    IF OLD.LoanID <> NEW.LoanID OR OLD.RepaymentNumber <> NEW.RepaymentNumber
       OR OLD.PostedAt <> NEW.PostedAt OR OLD.Amount <> NEW.Amount THEN
        INSERT INTO QuarterlyChange (loan_id, repayment_number)
        VALUES (NEW.LoanID, NEW.RepaymentNumber);
    END IF;
END //

CREATE TRIGGER trg_quarterly_repayment_delete AFTER DELETE ON Repayment
FOR EACH ROW
    INSERT INTO QuarterlyChange (loan_id, repayment_number)
    VALUES (OLD.LoanID, OLD.RepaymentNumber) //
DELIMITER ;
