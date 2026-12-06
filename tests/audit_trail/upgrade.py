"""Verify the audit-only cutover on the populated, exact signed predecessor."""
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests/release'))
from candidate import ODS, before_after, connect, evaluate, installer, rows, server

BASE = '5b414a31f4a128025605c515095a0746f94bf83f'


def main():
    with tempfile.TemporaryDirectory(prefix='audit-cutover-', dir='/tmp') as temp:
        directory = Path(temp)
        with server(directory) as (sock, _), closing(connect(sock)) as root:
            env = installer(directory,sock)
            output = directory/'prior-build'
            prior = directory/'predecessor'
            subprocess.run(['git','clone','--quiet','--shared',str(ROOT),str(prior)],check=True)
            subprocess.run(['git','-C',str(prior),'switch','--quiet','--detach',BASE],check=True)
            subprocess.run(['git','-C',str(prior),'tag','scratch-audit-predecessor',BASE],check=True)
            evaluate(prior,'scratch-audit-predecessor',BASE,output,env)
            ods, report = before_after(root)
            assert ods['LoanRequestHistory'] and report['QuarterlyTotals']
            env.update(MYSQL_DATABASE=ODS, LENDING_MYSQL_USER='console_operator')
            subprocess.run(['bash','build/upgrade_lending_forms.sh'],cwd=ROOT,env=env,check=True)
            forms, report_after_forms = before_after(root)
            assert all(snapshot <= forms[name] for name,snapshot in ods.items())
            assert report == report_after_forms
            ods = forms
            command = ['bash','build/upgrade_audit_capture.sh']
            subprocess.run(command, cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL)
            new_ods, new_report = before_after(root)
            catalogue = json.loads((ROOT/'database/reference_domains.json').read_text())
            new_reference_options = {(domain,value) for domain, values in catalogue.items() for value in values}
            assert len(new_ods.pop('ControlChange')) == 10 + len(new_reference_options)
            assert new_report.pop('PublicationChange') == set()
            old_options = ods.pop('IndicatorValue')
            new_options = new_ods.pop('IndicatorValue')
            assert old_options <= new_options
            assert {(r[0],r[1]) for r in new_options-old_options} == {
                ('AccountStatus','Active'),('AccountStatus','Restricted'),('AccountStatus','Inactive'),
                ('AuditOutcome','Success'),('AuditOutcome','Denied'),('AuditOutcome','Failed'),('AuditOutcome','Interrupted')} | new_reference_options
            old_fields = ods.pop('BorrowerFormField')
            new_fields = new_ods.pop('BorrowerFormField')
            assert old_fields <= new_fields
            assert {(r[0],r[1]) for r in new_fields-old_fields} == {
                ('auditFilter','loanID'),('auditFilter','eventType'),('auditFilter','outcome')}
            assert ods.pop('DelegationAsset') < new_ods.pop('DelegationAsset')
            assert ods == new_ods and report == new_report
            routines = rows(root, """SELECT ROUTINE_NAME FROM information_schema.ROUTINES
                WHERE ROUTINE_SCHEMA=%s AND ROUTINE_NAME IN ('sp_audit_trail_page','sp_delegated_audit_trail_page')""",(ODS,))
            assert routines == (('sp_delegated_audit_trail_page',),)
            assert any('sp_delegated_audit_trail_page' in grant for grant, in rows(root,"SHOW GRANTS FOR 'console_operator'@'localhost'"))
            again = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
            assert again.returncode != 0 and 'Expected the signed predecessor' in again.stderr
            print('PASS populated signed candidate cutover preserved ODS and published rows, retired unsigned reader, refused rerun')


if __name__ == '__main__':
    main()
