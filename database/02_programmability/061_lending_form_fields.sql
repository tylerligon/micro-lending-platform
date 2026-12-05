-- Extend the existing field catalogue used by borrower intake. Codes identify
-- implemented forms and inputs. Business procedures still own their invariants.
ALTER TABLE BorrowerFormField
    MODIFY FieldType ENUM('text','money','select','id','date','input','version','boolean','month') NOT NULL;

INSERT INTO IndicatorValue (IndicatorCode,ValueCode,Label,DisplayOrder) VALUES
    ('OversightTarget','requestID','Request',10),
    ('OversightTarget','loanID','Loan',20),
    ('RoleClass','Borrower','Borrower',10),
    ('RoleClass','Lender','Lender',20),
    ('RoleClass','Administrator','Administrator',30),
    ('RoleClass','Auditor','Auditor',40),
    ('PermissionScope','SELF','Self',10),
    ('PermissionScope','OWN','Owned records',20),
    ('PermissionScope','PARTICIPATING','Participating records',30),
    ('PermissionScope','ALL','All permitted records',40),
    ('AuditMode','changes','Changes over time',10),
    ('AuditMode','asof','As-of detail',20);

INSERT INTO BorrowerFormField
    (FormCode,FieldCode,Label,FieldType,IsRequired,MaxLength,MinAmount,MaxAmount,IndicatorCode,DisplayOrder)
VALUES
    ('review','reason','Decision reason','text',1,1000,NULL,NULL,NULL,10),
    ('reviewFilters','category','Category','select',0,NULL,NULL,NULL,'ReviewQueueCategory',10),
    ('reviewFilters','submittedFrom','Submitted from (UTC)','date',0,NULL,NULL,NULL,NULL,20),
    ('reviewFilters','submittedTo','Submitted through (UTC)','date',0,NULL,NULL,NULL,NULL,30),
    ('fund','amount','Your contribution','money',1,NULL,0.01,2000,NULL,10),
    ('fundFilters','minPrincipal','Minimum principal','money',0,NULL,0,9999999999999999.99,NULL,10),
    ('fundFilters','maxPrincipal','Maximum principal','money',0,NULL,0,9999999999999999.99,NULL,20),
    ('fundFilters','installmentCount','Installment count','select',0,NULL,NULL,NULL,'D1Installments',30),
    ('cancel','reason','Cancellation reason','text',1,1000,NULL,NULL,NULL,10),
    ('evaluate','loan','Loan ID','id',1,20,NULL,NULL,NULL,10),
    ('noteLookup','type','Record type','select',1,NULL,NULL,NULL,'OversightTarget',10),
    ('noteLookup','record','Record ID','id',1,20,NULL,NULL,NULL,20),
    ('noteAppend','noteText','Note and reason','text',1,4000,NULL,NULL,NULL,10),
    ('noteAppend','correctsNoteID','Corrects note ID (optional)','id',0,20,NULL,NULL,NULL,20),
    ('role','code','Role code','input',1,16,NULL,NULL,NULL,10),
    ('role','category','Role class','select',1,NULL,NULL,NULL,'RoleClass',20),
    ('role','description','Description','input',1,255,NULL,NULL,NULL,30),
    ('role','active','Active','boolean',0,NULL,NULL,NULL,NULL,40),
    ('role','version','Version (blank for new)','version',0,20,NULL,NULL,NULL,50),
    ('permission','role','Role','select',1,NULL,NULL,NULL,'ActiveRole',10),
    ('permission','permission','Permission from matrix','select',1,NULL,NULL,NULL,'RegisteredPermission',20),
    ('permission','scope','Scope','select',0,NULL,NULL,NULL,'PermissionScope',30),
    ('permission','version','Current role version','version',1,20,NULL,NULL,NULL,40),
    ('membership','user','User ID','id',1,20,NULL,NULL,NULL,10),
    ('membership','role','Role','select',1,NULL,NULL,NULL,'ActiveRole',20),
    ('membership','grant','Grant','boolean',0,NULL,NULL,NULL,NULL,30),
    ('monthly','role','Acting role','select',1,NULL,NULL,NULL,'MonthlyReportRole',10),
    ('monthly','monthFrom','From month (UTC)','month',1,NULL,NULL,NULL,NULL,20),
    ('monthly','monthTo','Through month (UTC)','month',1,NULL,NULL,NULL,NULL,30),
    ('auditFilter','requestId','Request ID','id',0,20,NULL,NULL,NULL,10),
    ('auditFilter','table','Source table','select',0,NULL,NULL,NULL,NULL,20),
    ('auditFilter','recordKey','Record key','input',0,62,NULL,NULL,NULL,30),
    ('auditFilter','mode','View','select',1,NULL,NULL,NULL,'AuditMode',40),
    ('auditFilter','from','From (UTC, inclusive)','input',0,27,NULL,NULL,NULL,50),
    ('auditFilter','until','Until (UTC, exclusive)','input',0,27,NULL,NULL,NULL,60),
    ('auditFilter','at','As-of time (UTC)','input',1,27,NULL,NULL,NULL,70),
    ('auditFilter','actorId','Verified user ID','id',0,20,NULL,NULL,NULL,80),
    ('auditFilter','technicalAccount','Technical account','input',0,288,NULL,NULL,NULL,90);

DELIMITER //
CREATE FUNCTION fn_lending_text_valid(p_Form VARCHAR(16),p_Field VARCHAR(32),p_Value TEXT)
RETURNS BOOLEAN NOT DETERMINISTIC READS SQL DATA
BEGIN
    RETURN EXISTS (
        SELECT 1 FROM BorrowerFormField
        WHERE FormCode=BINARY p_Form AND FieldCode=BINARY p_Field AND FieldType IN ('text','input')
          AND (NOT IsRequired OR REGEXP_LIKE(COALESCE(p_Value,''),'[^[:space:]]'))
          AND CHAR_LENGTH(COALESCE(TRIM(p_Value),''))<=MaxLength
    );
END //

CREATE PROCEDURE sp_delegated_lending_form(IN p_User BIGINT UNSIGNED, IN p_Context VARBINARY(255),
    IN p_Proof VARBINARY(255), IN p_Form VARCHAR(16))
SQL SECURITY DEFINER
BEGIN
    DECLARE v_Permission VARCHAR(40);
    DECLARE v_Role VARCHAR(16);
    DECLARE v_Verified BOOLEAN DEFAULT FALSE;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        DECLARE v_Number INT;
        DECLARE v_Message TEXT;
        GET STACKED DIAGNOSTICS CONDITION 1 v_Number=MYSQL_ERRNO,v_Message=MESSAGE_TEXT;
        CALL sp_delegation_failed('lending_form',p_Context,v_Number,v_Message,v_Verified);
        RESIGNAL;
    END;

    CALL sp_delegation_verify(p_User,p_Context,p_Proof,
        CONCAT('lending_form|',fn_delegation_field(p_Form)),FALSE);
    SET v_Verified=TRUE;
    SET v_Permission=CASE
        WHEN BINARY p_Form='review' THEN 'request.review'
        WHEN BINARY p_Form='reviewFilters' THEN 'reports.review_queue.read'
        WHEN BINARY p_Form='fund' THEN 'funding.commit'
        WHEN BINARY p_Form='fundFilters' THEN 'funding.commit'
        WHEN BINARY p_Form='evaluate' THEN 'loan.evaluate'
        WHEN BINARY p_Form='noteLookup' THEN 'note.read'
        WHEN BINARY p_Form='noteAppend' THEN 'note.append'
        WHEN BINARY p_Form='monthly' THEN 'reports.monthly.read'
        WHEN BINARY p_Form='auditFilter' THEN 'request.read'
        WHEN BINARY p_Form='membership' THEN 'role.assign'
        WHEN BINARY p_Form IN ('role','permission') THEN 'permission.manage'
    END;
    START TRANSACTION;
    CALL sp_require_permission(@ml_signed_in_user,NULL,v_Permission,NULL,v_Role);
    IF BINARY p_Form='auditFilter' THEN
        CALL sp_require_permission(@ml_signed_in_user,NULL,'loan.read',NULL,v_Role);
    END IF;
    SELECT f.*,i.ValueCode,i.Label AS ValueLabel
    FROM BorrowerFormField f
    LEFT JOIN (
        SELECT IndicatorCode,ValueCode,Label,DisplayOrder FROM IndicatorValue WHERE IsActive=1
        UNION ALL
        SELECT 'ActiveRole',RoleCode,RoleCode,0 FROM `Role`
        WHERE BINARY p_Form IN ('membership','permission') AND IsActive=1
        UNION ALL
        SELECT 'RegisteredPermission',PermissionCode,PermissionCode,0 FROM Permission
        WHERE BINARY p_Form='permission'
        UNION ALL
        SELECT 'MonthlyReportRole',r.RoleCode,r.RoleCode,0
        FROM UserRole ur JOIN `Role` r USING(RoleCode) JOIN RolePermission rp USING(RoleCode)
        WHERE BINARY p_Form='monthly' AND ur.UserID=@ml_signed_in_user AND ur.ActiveMarker=1 AND r.IsActive=1
          AND rp.PermissionCode='reports.monthly.read' AND rp.ScopeCode='ALL'
    ) i ON i.IndicatorCode=f.IndicatorCode
        AND CASE i.IndicatorCode
            WHEN 'ReviewQueueCategory' THEN i.ValueCode IN ('PendingReview','OpenFunding')
            WHEN 'OversightTarget' THEN i.ValueCode IN ('requestID','loanID')
            WHEN 'RoleClass' THEN i.ValueCode IN ('Borrower','Lender','Administrator','Auditor')
            WHEN 'AuditMode' THEN i.ValueCode IN ('changes','asof')
            WHEN 'PermissionScope' THEN i.ValueCode IN ('SELF','OWN','PARTICIPATING','ALL')
            ELSE TRUE
        END
    WHERE f.FormCode=BINARY p_Form
    ORDER BY f.DisplayOrder,f.FieldCode,i.DisplayOrder,i.ValueCode;
    COMMIT;
    CALL sp_delegation_clear();
END //
DELIMITER ;
