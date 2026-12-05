-- FRD 8.2: publishing a status alone cannot introduce an executable transition.
DELIMITER //
CREATE TRIGGER trg_account_status_transition BEFORE UPDATE ON `User`
FOR EACH ROW
BEGIN
    IF NEW.AccountStatus <> OLD.AccountStatus AND NOT (
        (OLD.AccountStatus='Active' AND NEW.AccountStatus IN ('Restricted','Inactive'))
        OR (OLD.AccountStatus='Restricted' AND NEW.AccountStatus IN ('Active','Inactive'))
        OR (OLD.AccountStatus='Inactive' AND NEW.AccountStatus='Active')
    ) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Account status transition unavailable';
    END IF;
END //
DELIMITER ;
