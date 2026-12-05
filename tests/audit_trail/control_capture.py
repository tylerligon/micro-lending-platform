"""Exercise the documented SQL publication path under a restricted deployment login."""
from contextlib import closing
import json
from pathlib import Path
import secrets
import sys
import tempfile

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/services'))
from live import ODS, connect, denied, install, rows, server


def exercise(sock, root):
    rows(root, "CREATE USER 'catalogue_deployer'@'localhost'")
    for table in ('IndicatorValue','BorrowerFormField'):
        rows(root, f"GRANT SELECT,INSERT,UPDATE,DELETE ON {ODS}.{table} TO 'catalogue_deployer'@'localhost'")
    for account in ('console_operator','repay_gateway','catalogue_deployer'):
        with closing(connect(sock, account, ODS)) as caller:
            denied(caller, 'SELECT * FROM ControlChange')
            denied(caller, 'DELETE FROM ControlChange WHERE 1=0')
            if account != 'catalogue_deployer':
                denied(caller, "UPDATE IndicatorValue SET IsActive=0 WHERE 1=0")
                denied(caller, "UPDATE BorrowerFormField SET IsRequired=1 WHERE 1=0")
    ctx = secrets.token_hex(16)
    with closing(connect(sock, 'catalogue_deployer', ODS)) as publisher:
        rows(publisher, 'SET @ml_context=UNHEX(%s)', (ctx,))
        # Publish, revise (including a key rename), and retire a catalogue option.
        rows(publisher, """INSERT INTO IndicatorValue VALUES
            ('RequestPurposePreset','EquipmentRepair','Equipment repair',20,1)""")
        rows(publisher, """UPDATE IndicatorValue SET ValueCode='Equipment',DisplayOrder=25
            WHERE IndicatorCode='RequestPurposePreset' AND ValueCode='EquipmentRepair'""")
        rows(publisher, "DELETE FROM IndicatorValue WHERE IndicatorCode='RequestPurposePreset' AND ValueCode='Equipment'")
        rows(publisher, "UPDATE BorrowerFormField SET MaxLength=900 WHERE FormCode='draft' AND FieldCode='purpose'")
        rows(root, """CREATE TRIGGER test_capture_failure BEFORE INSERT ON ControlChange FOR EACH ROW
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='test required capture failure'""")
        try:
            rows(publisher, "UPDATE BorrowerFormField SET MaxLength=500 WHERE FormCode='draft' AND FieldCode='purpose'")
        except pymysql.MySQLError as error:
            assert error.args == (1644,'test required capture failure'), error
        else:
            raise AssertionError('Publication committed without its required capture')
        rows(root, 'DROP TRIGGER test_capture_failure')
        rows(root, f"REVOKE UPDATE ON {ODS}.BorrowerFormField FROM 'catalogue_deployer'@'localhost'")
        denied(publisher, "UPDATE BorrowerFormField SET MaxLength=500 WHERE FormCode='draft' AND FieldCode='purpose'")

    changes = rows(root, """SELECT SourceTable, Operation, BeforeConfig, AfterConfig, TechnicalAccount,
        ABS(TIMESTAMPDIFF(SECOND,OccurredAt,fn_temporal_utc()))<30 FROM ControlChange
        WHERE ContextID=UNHEX(%s) ORDER BY ChangeID""", (ctx,))
    assert [(c[0],c[1]) for c in changes] == [
        ('IndicatorValue','INSERT'),('IndicatorValue','UPDATE'),('IndicatorValue','DELETE'),('BorrowerFormField','UPDATE')]
    assert all(c[4:] == ('catalogue_deployer@localhost',1) for c in changes)
    assert changes[0][2] is None and changes[0][3] == changes[1][2]
    assert changes[1][3] == changes[2][2] and changes[2][3] is None
    assert json.loads(changes[1][3])['ValueCode'] == 'Equipment'
    assert json.loads(changes[3][2])['MaxLength'] == 1000 and json.loads(changes[3][3])['MaxLength'] == 900
    assert rows(root, "SELECT MaxLength FROM BorrowerFormField WHERE FormCode='draft' AND FieldCode='purpose'") == ((900,),)
    rows(root, "INSERT INTO TemporalReaderBinding VALUES ('named_auditor@localhost',5)")
    assert json.loads(rows(root, """SELECT AfterConfig FROM ControlChange WHERE SourceTable='TemporalReaderBinding'
        ORDER BY ChangeID DESC LIMIT 1""")[0][0]) == {'TechnicalAccount':'named_auditor@localhost','UserID':5}
    signers = rows(root, "SELECT AfterConfig FROM ControlChange WHERE SourceTable='DelegationSigner'")
    assert len(signers) == 5 and all(set(json.loads(image)) == {'TechnicalAccount'} for image, in signers)
    # Audit ledgers do not publish control changes. Validation triggers may run on those ledgers.
    assert rows(root, """SELECT TRIGGER_NAME FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE()
        AND EVENT_OBJECT_TABLE IN ('ControlChange','AuditEvent','AuditChange','DelegationActivity')
        AND REGEXP_LIKE(TRIGGER_NAME,'^trg_control_','i')""") == ()
    assert rows(root, 'SELECT COUNT(*) FROM AuditEvent WHERE ContextID=UNHEX(%s)', (ctx,)) == ((0,),)
    before = rows(root, 'SELECT COUNT(*) FROM ControlChange')
    rows(root, "CALL sp_record_failure(NULL,'test control capture','INVALID_INPUT',UNHEX(%s),FALSE)", (ctx,))
    assert rows(root, 'SELECT Outcome FROM AuditEvent WHERE ContextID=UNHEX(%s)', (ctx,)) == (('Denied',),)
    assert rows(root, 'SELECT COUNT(*) FROM ControlChange') == before
    print('PASS 4 committed catalogue mutations, old/new keys, technical login, UTC, correlation, capture rollback,')
    print('     runtime denials, protected reader provisioning, signer-key exclusion and audit non-recursion')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='audit-controls-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock, mysql), closing(connect(sock)) as root:
            install(directory, mysql, root)
            exercise(sock, root)
