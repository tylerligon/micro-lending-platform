"""Verify the audit-only cutover on the populated, exact signed predecessor."""
from contextlib import closing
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
            assert new_ods.pop('ControlChange') == set() and new_report.pop('PublicationChange') == set()
            assert ods.pop('DelegationAsset') < new_ods.pop('DelegationAsset')
            assert ods == new_ods and report == new_report
            routines = rows(root, """SELECT ROUTINE_NAME FROM information_schema.ROUTINES
                WHERE ROUTINE_SCHEMA=%s AND ROUTINE_NAME IN ('sp_audit_trail_page','sp_delegated_audit_trail_page')""",(ODS,))
            assert routines == (('sp_delegated_audit_trail_page',),)
            grants = rows(root,"SHOW GRANTS FOR 'console_operator'@'localhost'")
            for name in ('sp_delegated_audit_trail_page', 'sp_delegated_rq08_history'):
                assert any(name in grant for grant, in grants)
            credit = rows(root,"SHOW GRANTS FOR 'credit_gateway'@'localhost'")
            assert any('sp_delegated_cancel_request_detail' in grant for grant, in credit)
            worker = rows(root,"SHOW GRANTS FOR 'funding_expiry_worker'@'localhost'")
            for name in ('sp_due_funding_requests', 'sp_run_due_funding_request'):
                assert any(name in grant for grant, in worker)
            installed = before_after(root)
            subprocess.run(['bash','build/upgrade_financing_history.sh'], cwd=ROOT, env=env, check=True)
            subprocess.run(['bash','build/upgrade_workflow_actions.sh'], cwd=ROOT, env=env, check=True)
            assert before_after(root) == installed
            again = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
            assert again.returncode != 0 and 'Expected the signed predecessor' in again.stderr
            print('PASS populated signed candidate cutover preserved ODS and published rows, retired unsigned reader, '
                  'installed RQ-08, cancellation and scheduled expiry grants, and safely repeated both add-on upgrades')


if __name__ == '__main__':
    main()
