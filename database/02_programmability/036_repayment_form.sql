-- Install after 035_repayments.sql. Configuration revisions are append-only to
-- the runtime. The first revision is seeded by the installer.
CREATE TABLE LendingFormField (
    FormCode VARCHAR(32) COLLATE utf8mb4_0900_bin NOT NULL,
    FieldCode VARCHAR(32) COLLATE utf8mb4_0900_bin NOT NULL,
    Revision BIGINT UNSIGNED NOT NULL,
    Label VARCHAR(80) NOT NULL,
    FieldKind VARCHAR(12) COLLATE utf8mb4_0900_bin NOT NULL,
    IsRequired BOOLEAN NOT NULL,
    MinFractionDigits TINYINT UNSIGNED NOT NULL,
    ConfiguredAt DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    ConfiguredBy BIGINT UNSIGNED NULL,
    ActingRoleCode VARCHAR(16) COLLATE utf8mb4_0900_bin NULL,
    TechnicalAccount VARCHAR(288) NOT NULL,
    ContextID BINARY(16) NOT NULL,
    PRIMARY KEY (FormCode, FieldCode, Revision),
    FOREIGN KEY (ConfiguredBy) REFERENCES `User` (UserID),
    FOREIGN KEY (ActingRoleCode) REFERENCES `Role` (RoleCode),
    CHECK (Revision > 0),
    CHECK (FieldKind IN ('Money')),
    CHECK (IsRequired IN (0, 1)),
    CHECK (MinFractionDigits <= 2),
    CHECK ((ConfiguredBy IS NULL) = (ActingRoleCode IS NULL))
) ENGINE=InnoDB;

START TRANSACTION;
INSERT INTO LendingFormField
    (FormCode, FieldCode, Revision, Label, FieldKind, IsRequired, MinFractionDigits, TechnicalAccount, ContextID)
VALUES ('PostRepayment', 'amount', 1, 'Repayment amount (USD)', 'Money', TRUE, 0, USER(), fn_action_context());
INSERT INTO Permission (PermissionCode, BorrowerScope, AllowRestricted)
VALUES ('repayment.form.read', 'SELF', 1);
INSERT INTO RolePermission (RoleCode, PermissionCode, ScopeCode)
VALUES ('Borrower', 'repayment.form.read', 'SELF');
COMMIT;

DELIMITER //
CREATE PROCEDURE sp_list_repayment_loans(IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16),
    IN p_After BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Role VARCHAR(16);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    START TRANSACTION;
    CALL sp_require_permission(p_Actor,p_Role,'repayment.form.read',p_Actor,v_Role);
    IF NOT EXISTS (SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Borrower') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
    SELECT CAST(l.LoanID AS CHAR) AS LoanID, l.LoanState
    FROM Loan l JOIN LoanRequest q USING (RequestID)
    WHERE q.BorrowerID=p_Actor AND l.LoanID>COALESCE(p_After,0)
    ORDER BY l.LoanID LIMIT 51;
    COMMIT;
END //

CREATE PROCEDURE sp_read_repayment_form(IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16),
    IN p_Loan BIGINT UNSIGNED, IN p_Reference VARCHAR(64))
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Request BIGINT UNSIGNED;
    DECLARE v_Role VARCHAR(16);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    START TRANSACTION;
    CALL sp_require_permission(p_Actor,p_Role,'repayment.form.read',p_Actor,v_Role);
    SELECT q.RequestID INTO v_Request FROM Loan l JOIN LoanRequest q USING (RequestID)
    WHERE l.LoanID=p_Loan AND q.BorrowerID=p_Actor;
    IF v_Request IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Owner required for repayment form';
    END IF;
    CALL sp_require_permission(p_Actor,v_Role,'repayment.post',v_Request,v_Role);
    IF NOT EXISTS (SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Borrower') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;

    -- The app uses this boolean only to let the posting command resolve a
    -- previous reference. Conflicts and the original receipt stay in that command.
    SELECT CAST(b.LoanID AS CHAR) AS LoanID, b.LoanState, b.OutstandingPrincipal,
           v_Role AS ActingRole, EXISTS(SELECT 1 FROM OperationReceipt
           WHERE CallerUserID=p_Actor AND OperationReference=p_Reference) AS HasReference
    FROM v_loan_balances b WHERE b.LoanID=p_Loan;
    SELECT FieldCode, CAST(Revision AS CHAR) AS Revision, Label, FieldKind, IsRequired, MinFractionDigits
    FROM LendingFormField
    WHERE FormCode='PostRepayment' AND FieldCode='amount'
    ORDER BY Revision DESC LIMIT 1;
    COMMIT;
END //

-- A format change is attributable and version checked. Every cent amount remains
-- expressible after the change. Only a holder of permission.manage may configure it.
CREATE PROCEDURE sp_set_repayment_amount_format(IN p_Actor BIGINT UNSIGNED, IN p_Role VARCHAR(16),
    IN p_MinFractionDigits INT, IN p_ExpectedRevision BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Role VARCHAR(16);
    DECLARE v_Revision BIGINT UNSIGNED;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    CALL sp_require_permission(p_Actor,p_Role,'permission.manage',NULL,v_Role);
    SELECT Revision INTO v_Revision FROM LendingFormField
    WHERE FormCode='PostRepayment' AND FieldCode='amount' ORDER BY Revision DESC LIMIT 1 FOR UPDATE;
    IF p_ExpectedRevision IS NULL OR p_ExpectedRevision<>v_Revision THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Stale repayment form version';
    END IF;
    IF p_MinFractionDigits IS NULL OR p_MinFractionDigits NOT BETWEEN 0 AND 2 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid amount format';
    END IF;
    INSERT INTO LendingFormField
        (FormCode, FieldCode, Revision, Label, FieldKind, IsRequired, MinFractionDigits,
         ConfiguredBy, ActingRoleCode, TechnicalAccount, ContextID)
    SELECT FormCode, FieldCode, Revision+1, Label, FieldKind, IsRequired, p_MinFractionDigits,
           p_Actor, v_Role, USER(), fn_action_context()
    FROM LendingFormField WHERE FormCode='PostRepayment' AND FieldCode='amount' AND Revision=v_Revision;
    COMMIT;
END //
DELIMITER ;
