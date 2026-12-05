-- An inactive account must be reactivated before an administrator can restrict it.
DELIMITER //
CREATE TRIGGER trg_account_status_transition BEFORE UPDATE ON `User`
FOR EACH ROW
BEGIN
    IF OLD.AccountStatus='Inactive' AND NEW.AccountStatus='Restricted' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Account status transition unavailable';
    END IF;
END //
DELIMITER ;
