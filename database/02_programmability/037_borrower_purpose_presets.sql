-- Optional purpose presets expand to the existing free-text purpose at save time.
INSERT INTO IndicatorValue (IndicatorCode, ValueCode, Label, DisplayOrder) VALUES
    ('RequestPurposePreset', 'HomeRepairs', 'Home repairs', 10),
    ('RequestPurposePreset', 'CourseMaterials', 'Course materials', 30);

DELIMITER //
CREATE PROCEDURE sp_save_draft_with_purpose_preset(
    IN p_Actor BIGINT UNSIGNED, IN p_Request BIGINT UNSIGNED, IN p_Version BIGINT UNSIGNED,
    IN p_Preset TEXT, IN p_Purpose TEXT, IN p_Principal TEXT, IN p_InstallmentCount INT
)
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Label VARCHAR(80);
    SELECT Label INTO v_Label
    FROM IndicatorValue
    WHERE IndicatorCode='RequestPurposePreset' AND ValueCode=BINARY p_Preset AND IsActive=1;

    IF v_Label IS NULL OR NOT (BINARY v_Label <=> BINARY p_Purpose) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Purpose preset unavailable or changed';
    END IF;

    IF p_Request IS NULL THEN
        CALL sp_create_loan_request(p_Actor, v_Label, p_Principal, p_InstallmentCount);
    ELSE
        CALL sp_update_loan_request(p_Actor, p_Request, p_Version, v_Label, p_Principal, p_InstallmentCount);
    END IF;
END //
DELIMITER ;

INSERT INTO BorrowerFormField
    (FormCode, FieldCode, Label, FieldType, IsRequired, IndicatorCode, DisplayOrder)
VALUES ('draft', 'purposePreset', 'Purpose preset (optional)', 'select', 0, 'RequestPurposePreset', 5);
