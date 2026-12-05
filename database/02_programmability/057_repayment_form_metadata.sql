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
VALUES ('PostRepayment', 'amount', 1, 'Repayment amount', 'Money', TRUE, 0, USER(), fn_action_context());
COMMIT;

DELIMITER //
-- The canonical loan read supplies the balance. Validate the posted format using the
-- current scope and revision. The posting command owns authorization, replay and writes.
CREATE PROCEDURE sp_repayment_form_terms(IN p_Loan BIGINT UNSIGNED, IN p_Reference TEXT,
    IN p_Amount TEXT, IN p_Revision BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Actor BIGINT UNSIGNED DEFAULT (@ml_signed_in_user);
    DECLARE v_Request BIGINT UNSIGNED;
    DECLARE v_Role VARCHAR(16);
    DECLARE v_Revision BIGINT UNSIGNED;
    DECLARE v_Label VARCHAR(80);
    DECLARE v_Digits TINYINT UNSIGNED;
    DECLARE v_Required BOOLEAN;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    START TRANSACTION;
    SELECT l.RequestID INTO v_Request FROM Loan l WHERE l.LoanID=p_Loan;
    IF v_Request IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Loan unavailable: unknown target';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM LoanRequest WHERE RequestID=v_Request AND BorrowerID=v_Actor) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Loan unavailable: owner required';
    END IF;
    CALL sp_require_permission(v_Actor,NULL,'repayment.post',v_Request,v_Role);
    IF NOT EXISTS (SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Borrower') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
    SELECT Revision,Label,MinFractionDigits,IsRequired INTO v_Revision,v_Label,v_Digits,v_Required
    FROM LendingFormField WHERE FormCode='PostRepayment' AND FieldCode='amount'
    ORDER BY Revision DESC LIMIT 1;
    IF p_Reference IS NULL THEN
        SELECT CAST(v_Revision AS CHAR) AS Revision,v_Label AS Label,v_Digits AS MinFractionDigits,v_Required AS IsRequired;
    ELSEIF NOT EXISTS (SELECT 1 FROM OperationReceipt WHERE CallerUserID=v_Actor AND OperationReference=p_Reference) THEN
        IF p_Revision IS NOT NULL AND p_Revision<>v_Revision THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Stale repayment form version';
        END IF;
        IF NOT REGEXP_LIKE(p_Amount,
            CASE v_Digits WHEN 0 THEN '^[0-9]+([.][0-9]{1,2})?$'
                          WHEN 1 THEN '^[0-9]+[.][0-9]{1,2}$' ELSE '^[0-9]+[.][0-9]{2}$' END,'c') THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Invalid repayment amount format';
        END IF;
    END IF;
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
    IF NOT EXISTS (SELECT 1 FROM `Role` WHERE RoleCode=v_Role AND RoleClass='Administrator') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Permission denied';
    END IF;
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
