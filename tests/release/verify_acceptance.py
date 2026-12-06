"""Run the acceptance suite in a fresh exact-tag checkout. Each live suite owns its fixtures."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
SUITES = {
    'accounts': 'tests/entitlements/integration.py',
    'units': '-m unittest discover -s tests/entitlements -v',
    'design': 'docs/diagrams/tools/validate_erd.py',
    'financial': 'tests/dashboard/live_financial.py',
    'repay': 'tests/repayments/live.py',
    'temporal': 'tests/temporal/run.py',
    'quarterly': 'tests/reporting/live_quarterly.py',
    'oracle': 'tests/reporting/check_quarterly.py',
    'release-safety': 'tests/release/check_release.py',
    'services': 'tests/services/live.py',
    'credit': 'tests/credit/live.py',
    'assessment': 'tests/assessment/disposable.py',
    'exposure': 'tests/assessment/live_credit.py',
    'recovery': 'tests/assessment/live_recovery.py',
    'borrower': 'tests/borrower/live.py',
    'review': 'tests/review/live.py',
    'workflow-actions': 'tests/workflow_actions/live.py',
    'market': 'tests/marketplace/live.py',
    'stored-domains': 'tests/domains/live.py',
    'control-capture': 'tests/audit_trail/control_capture.py',
    'audit': 'tests/audit_trail/live.py',
    'overdue': 'tests/delinquency/live.py',
    'notes': 'tests/oversight_notes/live.py',
    'identity': 'tests/identity/live.py',
    'outcomes': 'tests/observability/lending_outcomes.py',
    'tls': 'tests/release/protected_connections.py',
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag')
    parser.add_argument('commit')
    parser.add_argument('output',type=Path,help='new output directory')
    parser.add_argument('--jobs',type=int,choices=range(1,5),default=2)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory(prefix='acceptance-',dir='/tmp') as temp:
        repo = Path(temp)/'source'
        subprocess.run(['git','clone','--quiet','--no-local',str(ROOT),str(repo)],check=True)
        tag = f'refs/tags/{args.tag}^{{commit}}'
        commit = subprocess.check_output(['git','-C',str(repo),'rev-parse','--verify',tag],text=True).strip()
        if commit != args.commit:
            sys.exit('Tag and expected commit differ')
        subprocess.run(['git','-C',str(repo),'switch','--quiet','--detach',commit],check=True)
        commands = {name: shlex.split(cmd) for name,cmd in SUITES.items()}
        commands['temporal'] += ['--mysql-home',str(Path(os.environ['MYSQLD_BIN']).resolve().parents[1]),'--with-repayment']
        commands['candidate'] = ['tests/release/candidate.py',args.tag,commit,'--evidence-dir',str(output/'build')]
        def run(item):
            name, parts = item
            started = time.monotonic()
            with (output/f'{name}.log').open('w') as log:
                result = subprocess.run([sys.executable,'-u',*parts],cwd=repo,env={**os.environ,'DASHBOARD_BROWSER':'1'},
                                        stdout=log,stderr=subprocess.STDOUT)
            elapsed = round(time.monotonic()-started,2)
            print(f'{name}: exit {result.returncode} ({elapsed}s)',flush=True)
            return name,dict(command=parts,exit=result.returncode,seconds=elapsed)
        with ThreadPoolExecutor(args.jobs) as pool:
            outcomes = dict(pool.map(run,commands.items()))
        (output/'run.json').write_text(json.dumps(dict(tag=args.tag,commit=commit,suites=outcomes),indent=2)+'\n')
        return int(any(result['exit'] for result in outcomes.values()))


if __name__ == '__main__':
    sys.exit(main())

