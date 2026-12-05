-- Controlled deployment DML is attributable even when the operator uses plain SQL.
-- Initial release seeds are covered by BuildStep. Never copy a signing key.
INSERT INTO DelegationAsset VALUES
    ('permission.manage','LendingFormField','publish amount format'),
    ('role.assign','User','advance membership version'),
    ('request.submit','RequestEvaluation','freeze submission checks'),
    ('funding.commit','OperationReceipt','record funding receipt'),
    ('funding.commit','RequestEvaluation','record funding checks'),
    ('funding.commit','LoanRequest','mark request funded'),
    ('repayment.post','OperationReceipt','record repayment receipt'),
    ('request.read','AuditEvent','read failed attempts'),
    ('loan.read','AuditEvent','read failed attempts'),
    ('request.read','v_temporal_fields','read temporal history'),
    ('loan.read','v_temporal_fields','read temporal history'),
    ('reports.monthly.read','LoanRequest','read monthly aggregates'),
    ('reports.review_queue.read','LoanRequest','read review worklist');

CREATE TABLE ControlChange (
    ChangeID BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    OccurredAt DATETIME(6) NOT NULL,
    TechnicalAccount VARCHAR(288) NOT NULL,
    ContextID BINARY(16) NOT NULL,
    VerifiedUserID BIGINT UNSIGNED,
    SourceTable VARCHAR(32) NOT NULL,
    Operation ENUM('INSERT','UPDATE','DELETE') NOT NULL,
    BeforeConfig JSON,
    AfterConfig JSON
) ENGINE=InnoDB;

CREATE INDEX ix_attempt_context ON AuditEvent (ContextID, Outcome);

CREATE TRIGGER trg_control_IndicatorValue_insert AFTER INSERT ON IndicatorValue
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'IndicatorValue','INSERT',
        NULL, JSON_OBJECT('IndicatorCode',NEW.IndicatorCode, 'ValueCode',NEW.ValueCode,
            'Label',NEW.Label, 'DisplayOrder',NEW.DisplayOrder,
            'IsActive',NEW.IsActive));

CREATE TRIGGER trg_control_IndicatorValue_update AFTER UPDATE ON IndicatorValue
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'IndicatorValue','UPDATE',
        JSON_OBJECT('IndicatorCode',OLD.IndicatorCode, 'ValueCode',OLD.ValueCode,
            'Label',OLD.Label, 'DisplayOrder',OLD.DisplayOrder,
            'IsActive',OLD.IsActive), JSON_OBJECT('IndicatorCode',NEW.IndicatorCode, 'ValueCode',NEW.ValueCode,
            'Label',NEW.Label, 'DisplayOrder',NEW.DisplayOrder,
            'IsActive',NEW.IsActive));

CREATE TRIGGER trg_control_IndicatorValue_delete AFTER DELETE ON IndicatorValue
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'IndicatorValue','DELETE',
        JSON_OBJECT('IndicatorCode',OLD.IndicatorCode, 'ValueCode',OLD.ValueCode,
            'Label',OLD.Label, 'DisplayOrder',OLD.DisplayOrder,
            'IsActive',OLD.IsActive), NULL);

CREATE TRIGGER trg_control_BorrowerFormField_insert AFTER INSERT ON BorrowerFormField
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'BorrowerFormField','INSERT',
        NULL, JSON_OBJECT('FormCode',NEW.FormCode, 'FieldCode',NEW.FieldCode,
            'Label',NEW.Label, 'FieldType',NEW.FieldType,
            'IsRequired',NEW.IsRequired, 'MaxLength',NEW.MaxLength,
            'MinAmount',NEW.MinAmount, 'MaxAmount',NEW.MaxAmount,
            'IndicatorCode',NEW.IndicatorCode, 'DisplayOrder',NEW.DisplayOrder));

CREATE TRIGGER trg_control_BorrowerFormField_update AFTER UPDATE ON BorrowerFormField
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'BorrowerFormField','UPDATE',
        JSON_OBJECT('FormCode',OLD.FormCode, 'FieldCode',OLD.FieldCode,
            'Label',OLD.Label, 'FieldType',OLD.FieldType,
            'IsRequired',OLD.IsRequired, 'MaxLength',OLD.MaxLength,
            'MinAmount',OLD.MinAmount, 'MaxAmount',OLD.MaxAmount,
            'IndicatorCode',OLD.IndicatorCode, 'DisplayOrder',OLD.DisplayOrder), JSON_OBJECT('FormCode',NEW.FormCode, 'FieldCode',NEW.FieldCode,
            'Label',NEW.Label, 'FieldType',NEW.FieldType,
            'IsRequired',NEW.IsRequired, 'MaxLength',NEW.MaxLength,
            'MinAmount',NEW.MinAmount, 'MaxAmount',NEW.MaxAmount,
            'IndicatorCode',NEW.IndicatorCode, 'DisplayOrder',NEW.DisplayOrder));

CREATE TRIGGER trg_control_BorrowerFormField_delete AFTER DELETE ON BorrowerFormField
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'BorrowerFormField','DELETE',
        JSON_OBJECT('FormCode',OLD.FormCode, 'FieldCode',OLD.FieldCode,
            'Label',OLD.Label, 'FieldType',OLD.FieldType,
            'IsRequired',OLD.IsRequired, 'MaxLength',OLD.MaxLength,
            'MinAmount',OLD.MinAmount, 'MaxAmount',OLD.MaxAmount,
            'IndicatorCode',OLD.IndicatorCode, 'DisplayOrder',OLD.DisplayOrder), NULL);

CREATE TRIGGER trg_control_TemporalReaderBinding_insert AFTER INSERT ON TemporalReaderBinding
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'TemporalReaderBinding','INSERT',
        NULL, JSON_OBJECT('TechnicalAccount',NEW.TechnicalAccount, 'UserID',NEW.UserID));

CREATE TRIGGER trg_control_TemporalReaderBinding_update AFTER UPDATE ON TemporalReaderBinding
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'TemporalReaderBinding','UPDATE',
        JSON_OBJECT('TechnicalAccount',OLD.TechnicalAccount, 'UserID',OLD.UserID), JSON_OBJECT('TechnicalAccount',NEW.TechnicalAccount, 'UserID',NEW.UserID));

CREATE TRIGGER trg_control_TemporalReaderBinding_delete AFTER DELETE ON TemporalReaderBinding
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'TemporalReaderBinding','DELETE',
        JSON_OBJECT('TechnicalAccount',OLD.TechnicalAccount, 'UserID',OLD.UserID), NULL);

CREATE TRIGGER trg_control_DelegationSigner_insert AFTER INSERT ON DelegationSigner
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'DelegationSigner','INSERT',
        NULL, JSON_OBJECT('TechnicalAccount',NEW.TechnicalAccount));

CREATE TRIGGER trg_control_DelegationSigner_update AFTER UPDATE ON DelegationSigner
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'DelegationSigner','UPDATE',
        JSON_OBJECT('TechnicalAccount',OLD.TechnicalAccount), JSON_OBJECT('TechnicalAccount',NEW.TechnicalAccount));

CREATE TRIGGER trg_control_DelegationSigner_delete AFTER DELETE ON DelegationSigner
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_action_context(),'DelegationSigner','DELETE',
        JSON_OBJECT('TechnicalAccount',OLD.TechnicalAccount), NULL);

-- Derived control keys share the signed command's correlation. The technical
-- login and UTC clock also cover operator/worker writes with no person.

CREATE TRIGGER trg_control_QuarterlyChange_insert AFTER INSERT ON QuarterlyChange
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,VerifiedUserID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_temporal_context(),fn_delegation_actor(@ml_context),'QuarterlyChange','INSERT',
        NULL,
        JSON_OBJECT('change_id',NEW.change_id, 'loan_id',NEW.loan_id, 'repayment_number',NEW.repayment_number));

CREATE TRIGGER trg_control_DashboardSubmissionDay_insert AFTER INSERT ON DashboardSubmissionDay
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,VerifiedUserID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_temporal_context(),fn_delegation_actor(@ml_context),'DashboardSubmissionDay','INSERT',
        NULL,
        JSON_OBJECT('DayUTC',NEW.DayUTC, 'Revision',NEW.Revision));

CREATE TRIGGER trg_control_DashboardSubmissionDay_update AFTER UPDATE ON DashboardSubmissionDay
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,VerifiedUserID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_temporal_context(),fn_delegation_actor(@ml_context),'DashboardSubmissionDay','UPDATE',
        JSON_OBJECT('DayUTC',OLD.DayUTC, 'Revision',OLD.Revision),
        JSON_OBJECT('DayUTC',NEW.DayUTC, 'Revision',NEW.Revision));

CREATE TRIGGER trg_control_DashboardFinancialDay_insert AFTER INSERT ON DashboardFinancialDay
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,VerifiedUserID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_temporal_context(),fn_delegation_actor(@ml_context),'DashboardFinancialDay','INSERT',
        NULL,
        JSON_OBJECT('DayUTC',NEW.DayUTC, 'ActivationRevision',NEW.ActivationRevision, 'RepaymentRevision',NEW.RepaymentRevision));

CREATE TRIGGER trg_control_DashboardFinancialDay_update AFTER UPDATE ON DashboardFinancialDay
FOR EACH ROW INSERT INTO ControlChange
    (OccurredAt,TechnicalAccount,ContextID,VerifiedUserID,SourceTable,Operation,BeforeConfig,AfterConfig)
VALUES (fn_temporal_utc(),USER(),fn_temporal_context(),fn_delegation_actor(@ml_context),'DashboardFinancialDay','UPDATE',
        JSON_OBJECT('DayUTC',OLD.DayUTC, 'ActivationRevision',OLD.ActivationRevision, 'RepaymentRevision',OLD.RepaymentRevision),
        JSON_OBJECT('DayUTC',NEW.DayUTC, 'ActivationRevision',NEW.ActivationRevision, 'RepaymentRevision',NEW.RepaymentRevision));
