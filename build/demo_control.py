"""Build and manage a private, persistent classroom demo from one terminal.

Services run from the selected tag's saved source, not later working-tree edits.
The current checkout supplies only this controller and initial-password helper.
"""
import argparse
import base64
from collections import deque
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request


REPO = Path(__file__).resolve().parents[1]
SERVICES = ('mysql', 'lending', 'dashboard', 'reporting', 'delinquency')
PORTS = {'lending': 8765, 'dashboard': 8766, 'reporting': 8767}
ODS = 'micro_lending_midterm_demo'
SNAPSHOT_REQUIRED = ('demo.json', 'mysql-data', 'run', 'source', 'installer.login',
                     'tokens.json', 'financial-keys.json', 'logs')
SNAPSHOT_OPTIONAL = ('runtime.cnf', 'runtime_mysql.py', 'runtime-mysql')
SNAPSHOT_ROOTS = (*SNAPSHOT_REQUIRED, *SNAPSHOT_OPTIONAL)


class DemoError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise DemoError(message)


def private_json(path, value):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as file:
        os.chmod(temporary, 0o600)
        json.dump(value, file, indent=2)
        file.write('\n')
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def private_text(path, content, mode=0o600):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as file:
        os.chmod(temporary, mode)
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


def snapshot_name(name):
    require(bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', name)),
            'Snapshot name must be 1–64 letters, digits, underscores or hyphens, starting with a letter or digit.')
    return name


def inventory(root):
    """Hash a closed filesystem copy; reject links and live socket/device files."""
    require(root.is_dir() and not root.is_symlink(), 'Snapshot payload must be a real directory.')
    result = {}
    for path in sorted(root.rglob('*')):
        require(not path.is_symlink(), 'Snapshot state contains a symlink; no external paths will be copied.')
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            result[relative] = {'kind': 'directory'}
        else:
            require(path.is_file(), f'Snapshot contains a non-regular file: {relative}')
            with path.open('rb') as file:
                result[relative] = {'kind': 'file', 'size': path.stat().st_size,
                                    'sha256': hashlib.file_digest(file, 'sha256').hexdigest()}
    return result


def copy_state(source, target, names):
    target.mkdir(mode=0o700)
    for name in names:
        item = source / name
        require(not item.is_symlink(), f'Refusing linked state path: {name}')
        if item.is_dir():
            shutil.copytree(item, target / name, symlinks=True)
        else:
            require(item.is_file(), f'Missing state file: {name}')
            shutil.copy2(item, target / name)


def clean_environment():
    # Do not inherit a different evaluator, DB, signing key or runtime login.
    return {key: value for key, value in os.environ.items()
            if not key.startswith(('LENDING_', 'ENTITLEMENTS_', 'REPORTING_', 'MYSQL_',
                                   'ODS_', 'REPORT_', 'BI_', 'GIT_'))}


def fingerprint(pid):
    # Birth time is stable. MySQL rewrites options and macOS Python changes its
    # displayed executable, so callers also check the owned script/data argument.
    result = subprocess.run(['ps', '-ww', '-p', str(pid), '-o', 'lstart=', '-o', 'command='],
                            env={**os.environ, 'LC_ALL': 'C'}, capture_output=True, text=True, timeout=5)
    require(result.returncode == 0 or not result.stderr.strip(),
            'Process inspection was denied; cannot safely identify or stop demo processes.')
    return result.stdout.strip() if result.returncode == 0 else ''


def same_process(saved, current, required_argument=None):
    if not current:
        return False
    saved_parts, current_parts = saved.split(maxsplit=5), current.split(maxsplit=5)
    if len(saved_parts) != 6 or len(current_parts) != 6:
        return saved == current
    if saved_parts[:5] != current_parts[:5]:
        return False
    if required_argument is not None:
        # Do not identify a process by a truncated comm= field or interpreter
        # alias. Require our exact script/datadir argument as well as birth time.
        return (' ' + required_argument + ' ') in (' ' + current_parts[5] + ' ')
    # Accept old records containing argv, but require the same birth time and
    # executable. New records contain comm= only, unaffected by rewritten options.
    executable = current_parts[5]
    return saved_parts[5] == executable or saved_parts[5].startswith(executable + ' ')


def mysql_tools():
    base = os.environ.get('MYSQL_BASE')
    if base:
        base = str(Path(base).expanduser().resolve())
    def tool(name, variable):
        explicit = os.environ.get(variable)
        candidate = explicit or (str(Path(base) / 'bin' / name) if base else name)
        found = shutil.which(candidate)
        if not found and not explicit and not base and Path('/usr/local/mysql/bin', name).is_file():
            found = str(Path('/usr/local/mysql/bin', name))
        require(found, f'Missing {name}. Set MYSQL_BASE or {variable} to installed MySQL 8 binaries.')
        return str(Path(found).resolve())
    mysql, mysqld = tool('mysql', 'MYSQL_BIN'), tool('mysqld', 'MYSQLD_BIN')
    editor = tool('mysql_config_editor', 'MYSQL_CONFIG_EDITOR_BIN')
    versions = []
    for binary in (mysql, mysqld):
        result = subprocess.run([binary, '--no-defaults', '--version'],
                                capture_output=True, text=True, timeout=10)
        match = re.search(r'\bVer\s+(\d+)\.(\d+)\.(\d+)', result.stdout)
        version = tuple(map(int, match.groups())) if match else None
        require(result.returncode == 0 and version and version[0] == 8
                and version >= (8, 0, 16) and 'MariaDB' not in result.stdout,
                f'The tagged evaluator requires Oracle MySQL 8, but {binary} reports '
                + ('.'.join(map(str, version)) if version else 'an unsupported version')
                + '. Set MYSQL_BASE and any MYSQL_BIN/MYSQLD_BIN overrides to the MySQL 8 installation. '
                  'No database was initialized.')
        versions.append(version)
    require(versions[0] == versions[1] and len({Path(path).parent for path in (mysql, mysqld, editor)}) == 1,
            'Select mysql, mysqld and mysql_config_editor from the same MySQL 8 installation.')
    return mysql, mysqld, editor, base or str(Path(mysqld).parent.parent)


def http(port, path, *, token=None, post=False):
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    request = Request(f'http://127.0.0.1:{port}{path}', headers=headers,
                      data=b'' if post else None, method='POST' if post else 'GET')
    # Bypass any proxy configured in the user's shell for these loopback calls.
    from urllib.request import ProxyHandler, build_opener
    with build_opener(ProxyHandler({})).open(request, timeout=30 if post else 3) as response:
        return json.load(response)


class Demo:
    def __init__(self, home):
        self.home = home
        self.config_path = home / 'demo.json'
        self.config = read_json(self.config_path) if self.config_path.exists() else {}

    def save(self):
        private_json(self.config_path, self.config)

    def require_ready(self):
        require(not (self.home / 'restore-journal.json').exists(),
                'A restore was interrupted. Run: bash demo.sh recover')
        require(self.config.get('state') == 'ready',
                'No completed demo build here. Build into a new --home; partial builds are never overwritten.')
        require(Path(self.config['source']).is_dir(), 'The saved tagged source is missing.')

    def quiesce(self):
        """Stop recorded writers, then refuse any untracked writer using this home."""
        for name in reversed(SERVICES):
            self.stop(name)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            try:
                probe.connect(str(self.home / 'mysql.sock'))
            except (FileNotFoundError, ConnectionRefusedError):
                pass
            else:
                raise DemoError('The demo MySQL socket still accepts connections; snapshot/restore refused.')
        processes = subprocess.run(['ps', '-ax', '-ww', '-o', 'command='], capture_output=True,
                                   text=True, timeout=5, check=True).stdout
        writer_paths = [str(self.home / 'mysql-data'), str(self.home / 'run/warehouse.duckdb'),
                        str(self.home / 'source/app/'), str(self.home / 'source/reporting/')]
        require(not any(path in command for command in processes.splitlines() for path in writer_paths),
                'An untracked process references this demo state. Stop it before snapshot/restore.')

    def snapshot(self, name):
        self.require_ready()
        snapshot_name(name)
        parent = self.home / 'snapshots'
        require(not parent.is_symlink(), 'Snapshot directory must not be a symlink.')
        parent.mkdir(mode=0o700, exist_ok=True)
        destination = parent / name
        require(not destination.exists() and not destination.is_symlink(),
                'Snapshot already exists; use a different name to preserve the baseline.')
        require(all((self.home / path).exists() for path in SNAPSHOT_REQUIRED), 'Required demo state is missing.')
        print('Stopping demo writers for a consistent baseline...', flush=True)
        self.quiesce()
        temporary = parent / ('.saving-' + secrets.token_hex(8))
        temporary.mkdir(mode=0o700)
        try:
            roots = [path for path in SNAPSHOT_ROOTS if (self.home / path).exists()]
            copy_state(self.home, temporary / 'payload', roots)
            entries = inventory(temporary / 'payload')
            private_json(temporary / 'manifest.json', {
                'format': 1, 'name': name, 'home': str(self.home),
                'created_at': datetime.now(timezone.utc).isoformat(),
                'sha': self.config['sha'], 'roots': roots, 'entries': entries})
            temporary.rename(destination)
        except BaseException:
            shutil.rmtree(temporary)
            raise
        print(f'Snapshot saved: {name}. Password hashes, MySQL databases, warehouse, keys and reporting progress are retained.\n'
              'Services are stopped. Run: bash demo.sh start', flush=True)

    def validated_snapshot(self, name):
        snapshot_name(name)
        parent = self.home / 'snapshots'
        saved = parent / name
        require(not parent.is_symlink() and not saved.is_symlink() and saved.is_dir(), 'Snapshot not found or linked.')
        require(not (saved / 'manifest.json').is_symlink(), 'Snapshot manifest must not be linked.')
        manifest = read_json(saved / 'manifest.json')
        require(manifest.get('format') == 1 and manifest.get('home') == str(self.home)
                and manifest.get('name') == name, 'Snapshot belongs to another demo home or has an unsupported format.')
        roots = manifest.get('roots', [])
        require(isinstance(roots, list) and all(isinstance(path, str) for path in roots), 'Invalid snapshot roots.')
        require(set(SNAPSHOT_REQUIRED) <= set(roots) <= set(SNAPSHOT_ROOTS)
                and len(roots) == len(set(roots)), 'Snapshot is missing required state or contains unsupported paths.')
        require(inventory(saved / 'payload') == manifest.get('entries'),
                'Snapshot integrity check failed. Current demo state was not changed.')
        require({path.name for path in (saved / 'payload').iterdir()} == set(roots), 'Snapshot root inventory differs.')
        config = read_json(saved / 'payload/demo.json')
        require(config.get('state') == 'ready' and config.get('sha') == manifest['sha'], 'Snapshot build record differs.')
        for field in ('python', 'mysql', 'mysqld', 'mysql_base', 'socket', 'source'):
            require(config.get(field) == self.config.get(field),
                    'Snapshot requires the original demo home and toolchain; cross-installation restore is not supported.')
        return saved, manifest

    def recover(self):
        journal_path = self.home / 'restore-journal.json'
        require(journal_path.is_file(), 'No interrupted restore needs recovery.')
        journal = read_json(journal_path)
        # Recovery uses only controller-generated, home-relative directory names.
        for field, prefix in (('stage', '.restore-'), ('backup', 'before-restore-')):
            require(isinstance(journal.get(field), str)
                    and re.fullmatch(re.escape(prefix) + r'[0-9a-f]{16}', journal[field]), 'Invalid restore recovery journal.')
        stage = self.home / journal['stage']
        backup = self.home / 'recoveries' / journal['backup']
        require(not stage.is_symlink() and not (self.home / 'recoveries').is_symlink()
                and not backup.is_symlink(), 'Linked recovery path refused.')
        require(set(journal.get('items', {})) == set(SNAPSHOT_ROOTS), 'Invalid recovery state inventory.')
        self.quiesce()
        displaced = backup / 'interrupted-restored-state'
        displaced.mkdir(mode=0o700, exist_ok=True)
        for name, flags in journal['items'].items():
            live, old = self.home / name, backup / 'payload' / name
            require(not live.is_symlink() and not old.is_symlink(), 'Linked recovery item refused.')
            installed_new = flags['saved'] and not (stage / 'payload' / name).exists()
            if old.exists() or (not flags['had_live'] and installed_new):
                if live.exists():
                    require(not (displaced / name).exists(), 'Recovery destination occupied; inspect saved recovery directories.')
                    live.rename(displaced / name)
                if old.exists():
                    old.rename(live)
        self.config = read_json(self.config_path)
        journal_path.unlink()
        if stage.exists():
            shutil.rmtree(stage)
        print('Recovered the state from before the interrupted restore. Services remain stopped.', flush=True)

    def restore(self, name):
        self.require_ready()
        saved, manifest = self.validated_snapshot(name)
        print(f'Verified snapshot {name}. Stopping demo writers...', flush=True)
        self.quiesce()
        token = secrets.token_hex(8)
        stage = self.home / ('.restore-' + token)
        stage.mkdir(mode=0o700)
        journal_path = self.home / 'restore-journal.json'
        try:
            copy_state(saved / 'payload', stage / 'payload', manifest['roots'])
            require(inventory(stage / 'payload') == manifest['entries'], 'Staged restore failed integrity verification.')
            backups = self.home / 'recoveries'
            require(not backups.is_symlink(), 'Recovery directory must not be linked.')
            backups.mkdir(mode=0o700, exist_ok=True)
            backup = backups / ('before-restore-' + token)
            backup.mkdir(mode=0o700)
            (backup / 'payload').mkdir(mode=0o700)
            items = {path: {'had_live': (self.home / path).exists(), 'saved': path in manifest['roots']}
                     for path in SNAPSHOT_ROOTS}
            require(all(not (self.home / path).is_symlink() for path in SNAPSHOT_ROOTS), 'Linked live state refused.')
            private_json(journal_path, {'stage': stage.name, 'backup': backup.name, 'items': items})
            # Rename on one filesystem. The durable journal permits rollback even
            # if the controller is interrupted between moving old and new state.
            for path, flags in items.items():
                live = self.home / path
                if flags['had_live']:
                    live.rename(backup / 'payload' / path)
                if flags['saved']:
                    (stage / 'payload' / path).rename(live)
            self.config = read_json(self.config_path)
            for service in SERVICES:
                self.record_path(service).unlink(missing_ok=True)
            private_json(backup / 'recovery.json', {'snapshot_restored': name,
                         'created_at': datetime.now(timezone.utc).isoformat(), 'home': str(self.home)})
            journal_path.unlink()
        except BaseException:
            if journal_path.exists():
                print('Restore stopped. Recovering the previous demo state...', flush=True)
                try:
                    self.recover()
                except BaseException:
                    print('Automatic recovery did not finish. Do not start services; run: bash demo.sh recover', file=sys.stderr)
            raise
        finally:
            if stage.exists() and not journal_path.exists():
                shutil.rmtree(stage)
        print(f'Restored {name}. Use the same website passwords as at snapshot time.\n'
              f'Previous practice state retained at {backup}.\n'
              'Services are stopped. Run: bash demo.sh start', flush=True)

    def record_path(self, name):
        return self.home / f'{name}.process.json'

    def running(self, name):
        path = self.record_path(name)
        if not path.exists():
            return None
        record = read_json(path)
        pid = record['pid']
        require(type(pid) is int and pid > 1, f'Invalid {name} process record; inspect {path}.')
        scripts = {'lending': 'app/lending_service.py', 'dashboard': 'app/dashboard_service.py',
                   'reporting': 'reporting/service.py', 'delinquency': 'app/delinquency_worker.py'}
        required = ('--datadir=' + str(self.home / 'mysql-data') if name == 'mysql'
                    else str(Path(self.config['source']) / scripts[name]))
        if not same_process(record['identity'], fingerprint(pid), required):
            return None
        state = subprocess.run(['ps', '-p', str(pid), '-o', 'stat='],
                               capture_output=True, text=True, timeout=5).stdout.strip()
        if not state or state.startswith('Z'):
            return None
        return pid

    def installer_env(self):
        return {**clean_environment(), 'PYTHON_BIN': self.config['python'],
                'MYSQL_BIN': self.config['mysql'], 'MYSQL_UNIX_SOCKET': self.config['socket'],
                'MYSQL_TEST_LOGIN_FILE': str(self.home / 'installer.login'),
                'MYSQL_LOGIN_PATH': 'cs437_demo_installer', 'ENTITLEMENTS_DATABASE': ODS}

    def run(self, command, *, env=None, log=None, input=None):
        if log:
            with (self.home / 'logs' / log).open('a') as output:
                result = subprocess.run(command, env=env, input=input, text=True,
                                        stdout=output, stderr=subprocess.STDOUT)
        else:
            result = subprocess.run(command, env=env, input=input, text=True)
        require(result.returncode == 0,
                f'Command stopped (exit {result.returncode}). ' +
                (f'See {self.home / "logs" / log}.' if log else 'See the message above.'))

    def spawn(self, name, command, env):
        require(not self.running(name), f'{name} is already running.')
        if name in PORTS:
            with socket.socket() as probe:
                try:
                    # Match the HTTP servers so closed connections do not block a restart.
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind(('127.0.0.1', PORTS[name]))
                    probe.listen()
                except OSError:
                    raise DemoError(f'Port {PORTS[name]} is occupied. No existing process was stopped.') from None
        with (self.home / 'logs' / f'{name}.log').open('a') as output:
            process = subprocess.Popen(command, cwd=self.config['source'], env=env,
                                       stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        identity = fingerprint(process.pid)
        require(identity and process.poll() is None, f'{name} exited; inspect its log.')
        private_json(self.record_path(name), {'pid': process.pid, 'identity': identity})
        print(f'Started {name} (PID {process.pid}).', flush=True)
        return process

    def stop(self, name):
        pid = self.running(name)
        if not pid:
            print(f'{name}: stopped (or saved PID no longer matches).')
            return
        require(os.getpgid(pid) == pid, f'{name}: process group changed; refusing to signal it.')
        # Signal only the recorded process group after checking PID birth/command.
        os.killpg(pid, signal.SIGTERM)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if not self.running(name):
                print(f'Stopped {name}.', flush=True)
                self.record_path(name).unlink(missing_ok=True)
                return
            time.sleep(0.2)
        raise DemoError(f'{name} has not stopped after 30 seconds. Inspect its log; no force-kill or data deletion performed.')

    def mysql_ready(self):
        result = subprocess.run([self.config['mysql'], '--no-defaults',
                                 '--login-path=cs437_demo_installer', '--protocol=SOCKET',
                                 '--socket=' + self.config['socket'], '--connect-timeout=2',
                                 '--batch', '--skip-column-names', '-e', 'SELECT 1'],
                                env=self.installer_env(), capture_output=True, text=True, timeout=5)
        return result.returncode == 0 and result.stdout.strip() == '1'

    def wait_ready(self, name, process):
        deadline = time.monotonic() + (45 if name == 'mysql' else 20)
        while time.monotonic() < deadline:
            require(process.poll() is None, f'{name} exited; see {self.home / "logs" / (name + ".log")}.')
            try:
                if name == 'mysql':
                    if self.mysql_ready():
                        return
                elif name in PORTS:
                    if http(PORTS[name], '/healthz').get('service') == name:
                        return
                else:
                    time.sleep(0.3)
                    require(process.poll() is None, f'{name} exited; inspect its log.')
                    return
            except (OSError, URLError, ValueError, subprocess.TimeoutExpired):
                pass
            time.sleep(0.2)
        raise DemoError(f'{name} did not become healthy; inspect {self.home / "logs"}.')

    def start_mysql(self):
        if self.running('mysql'):
            require(self.mysql_ready(), 'Recorded MySQL is running but not responding; inspect mysql.log.')
            return False
        command = [self.config['mysqld'], '--no-defaults', '--basedir=' + self.config['mysql_base'],
                   '--datadir=' + str(self.home / 'mysql-data'), '--socket=' + self.config['socket'],
                   '--pid-file=' + str(self.home / 'mysql-server.pid'), '--skip-networking', '--mysqlx=0',
                   '--performance-schema=ON', '--performance-schema-instrument=transaction=ON',
                   '--performance-schema-consumer-events-transactions-current=ON',
                   '--log-error=' + str(self.home / 'logs' / 'mysql-server.log')]
        process = self.spawn('mysql', command, self.installer_env())
        try:
            self.wait_ready('mysql', process)
        except BaseException:
            self.stop('mysql')
            raise
        return True

    def build(self, tag, expected=None, tools=None):
        require(not self.config, 'This demo home already has a build. Use a new --home; nothing was reset.')
        require(sys.version_info >= (3, 12), 'Run with Python 3.12 or newer (PYTHON_BIN).')
        result = subprocess.run(['git', '--no-replace-objects', '-C', str(REPO), 'rev-parse',
                                 '--verify', f'refs/tags/{tag}^{{commit}}'],
                                env=clean_environment(), capture_output=True, text=True)
        require(result.returncode == 0, 'Supply an existing exact local Git tag, not a branch or bare SHA.')
        sha = result.stdout.strip()
        require(expected is None or expected == sha, 'Expected SHA does not match the selected tag.')
        mysql, mysqld, editor, base = tools or mysql_tools()
        source = self.home / 'source'
        source.mkdir(mode=0o700)
        archive = self.home / 'source.tar'
        with archive.open('wb') as output:
            subprocess.run(['git', '--no-replace-objects', '-C', str(REPO), 'archive', '--format=tar', sha],
                           env=clean_environment(), stdout=output, check=True)
        with tarfile.open(archive) as saved:
            saved.extractall(source, filter='data')
        archive.unlink()
        required = ('app/lending_service.py', 'app/dashboard_service.py', 'app/delinquency_worker.py',
                    'reporting/service.py', 'build/evaluate_release.sh')
        require(all((source / path).is_file() for path in required), 'Selected tag lacks final demo services.')
        self.config = {'state': 'building', 'tag': tag, 'sha': sha, 'source': str(source),
                       'python': str(self.home / 'venv' / 'bin' / 'python'),
                       'mysql': mysql, 'mysqld': mysqld,
                       'mysql_base': base or str(Path(mysqld).parent.parent),
                       'socket': str(self.home / 'mysql.sock'),
                       'quarters': [f'{year}-Q{n}' for year in sorted({2026, datetime.now(timezone.utc).year})
                                    for n in range(1, 5)]}
        require(len(os.fsencode(self.config['socket'])) < 100, 'Choose a shorter --home for the MySQL Unix socket.')
        self.save()
        print(f'Building {tag} ({sha}) in {self.home}. Detailed output: logs/build.log', flush=True)
        self.run([sys.executable, '-m', 'venv', str(self.home / 'venv')], log='build.log')
        self.run([self.config['python'], '-m', 'pip', 'install', '-r', str(source / 'reporting/requirements.txt'),
                  '-r', str(source / 'tests/assessment/requirements.txt')], log='build.log')
        # Same socket-only, private-directory bootstrap as Evaluator_Build.md.
        # Root has no TCP access; its passwordless bootstrap login stays private.
        self.run([editor, 'set', '--login-path=cs437_demo_installer', '--user=root',
                  '--socket=' + self.config['socket']], env=self.installer_env(), log='build.log')
        self.run([mysqld, '--no-defaults', '--initialize-insecure', '--basedir=' + self.config['mysql_base'],
                  '--datadir=' + str(self.home / 'mysql-data'),
                  '--log-error=' + str(self.home / 'logs' / 'mysql-initialize.log')], log='build.log')
        self.start_mysql()
        try:
            # Evaluator resolves/archives the exact tag itself and verifies inputs.
            self.run(['bash', str(REPO / 'build/evaluate_release.sh'), tag, str(self.home / 'run'), sha],
                     env=self.installer_env(), log='build.log')
            record = read_json(self.home / 'run/build-record.json')
            require(record['outcome'] == 'passed' and record['commit'] == sha, 'Evaluator build record does not match.')
            credentials = read_json(self.home / 'run/private-service-credentials.json')
            signers = read_json(self.home / 'run/private-delegation-keys.json')
            require({'console_operator', 'borrower_gateway', 'credit_gateway', 'repay_gateway',
                     'assessment_worker', 'funding_expiry_worker', 'delinquency_worker',
                     'quarterly_extract', 'quarterly_publish', 'quarterly_auditor'} <= credentials.keys(),
                    'Selected tag does not provision all required final-demo accounts.')
            require({'console_operator', 'borrower_gateway', 'credit_gateway', 'repay_gateway'} <= signers.keys(),
                    'Selected tag lacks required delegation signers.')
            private_json(self.home / 'tokens.json', {'extract': secrets.token_urlsafe(32), 'run': secrets.token_urlsafe(32)})
            private_json(self.home / 'financial-keys.json', {'current': 'demo', 'keys': {
                'demo': base64.b64encode(secrets.token_bytes(32)).decode('ascii')}})
            self.config['state'] = 'ready'
            self.save()
        except BaseException:
            self.stop('mysql')
            raise
        print('Build passed. Setting missing application passwords (existing passwords are kept).', flush=True)
        self.passwords()
        print('Ready. Run: bash demo.sh start', flush=True)

    def passwords(self):
        self.require_ready()
        self.start_mysql()
        self.run([self.config['python'], '-B', str(REPO / 'app/provision_admin.py'), '--demo',
                  '--login-path', 'cs437_demo_installer'], env=self.installer_env())

    def service_env(self, name):
        common = {**clean_environment(), 'PYTHONUNBUFFERED': '1', 'PYTHONDONTWRITEBYTECODE': '1',
                  'MYSQL_UNIX_SOCKET': self.config['socket'], 'ENTITLEMENTS_DATABASE': ODS}
        if name == 'dashboard':
            return clean_environment()
        credentials = read_json(self.home / 'run/private-service-credentials.json')
        if name == 'delinquency':
            return {**common, 'LENDING_DELINQUENCY_MYSQL_USER': 'delinquency_worker',
                    'LENDING_DELINQUENCY_MYSQL_PASSWORD': credentials['delinquency_worker']}
        tokens = read_json(self.home / 'tokens.json')
        common['REPORTING_EXTRACT_TOKEN'] = tokens['extract']
        if name == 'reporting':
            return {**common, 'REPORTING_RUN_TOKEN': tokens['run'], 'REPORT_USER': 'quarterly_publish',
                    'REPORT_PASSWORD': credentials['quarterly_publish'], 'BI_USER': 'quarterly_auditor',
                    'BI_PASSWORD': credentials['quarterly_auditor']}
        signers = read_json(self.home / 'run/private-delegation-keys.json')
        # The existing CLI adapter needs a saved runtime login path. A private
        # wrapper supplies a defaults file, never credentials in process arguments.
        common.update({'MYSQL_BIN': str(self.home / 'runtime-mysql'), 'MYSQL_LOGIN_PATH': 'cs437_demo_runtime',
                       'MYSQL_TEST_LOGIN_FILE': str(self.home / 'unused-runtime.login'),
                       'ENTITLEMENTS_LOG_DIR': str(self.home / 'logs/telemetry'),
                       'LENDING_INTAKE_KEYRING': str(self.home / 'financial-keys.json'),
                       'LENDING_CREDIT_KEYRING': str(self.home / 'financial-keys.json'),
                       'ODS_USER': 'quarterly_extract', 'ODS_PASSWORD': credentials['quarterly_extract']})
        for prefix, account in (('', 'console_operator'), ('INTAKE_', 'borrower_gateway'),
                                ('CREDIT_', 'credit_gateway'), ('REPAYMENT_', 'repay_gateway')):
            common['LENDING_' + prefix + 'MYSQL_USER'] = account
            common['LENDING_' + prefix + 'MYSQL_PASSWORD'] = credentials[account]
            common['LENDING_' + prefix + 'DELEGATION_KEY_HEX'] = signers[account]
        for prefix, account in (('ASSESSMENT_', 'assessment_worker'), ('EXPIRY_', 'funding_expiry_worker')):
            common['LENDING_' + prefix + 'MYSQL_USER'] = account
            common['LENDING_' + prefix + 'MYSQL_PASSWORD'] = credentials[account]
        return common

    def runtime_adapter(self):
        credentials = read_json(self.home / 'run/private-service-credentials.json')
        defaults = self.home / 'runtime.cnf'
        # Generated passwords are URL-safe. Quote the socket path for spaces.
        quoted_socket = self.config['socket'].replace('\\', '\\\\').replace('"', '\\"')
        private_text(defaults, '[client]\nuser=console_operator\npassword=' + credentials['console_operator']
                     + '\nsocket="' + quoted_socket + '"\n')
        adapter = self.home / 'runtime_mysql.py'
        private_text(adapter, 'import os, sys\n'
                           + 'args = [a for a in sys.argv[1:] if not a.startswith("--login-path=")]\n'
                           + 'os.execv(' + repr(self.config['mysql']) + ', [' + repr(self.config['mysql'])
                           + ', ' + repr('--defaults-file=' + str(defaults)) + '] + args)\n')
        wrapper = self.home / 'runtime-mysql'
        private_text(wrapper, '#!/bin/sh\nexec ' + shlex.quote(self.config['python']) + ' -B '
                     + shlex.quote(str(adapter)) + ' "$@"\n', mode=0o700)

    def start(self, target):
        self.require_ready()
        names = SERVICES if target == 'all' else (target,)
        started = []
        try:
            if target != 'dashboard' and self.start_mysql():
                started.append('mysql')
            if target in ('all', 'lending'):
                self.passwords()
                self.runtime_adapter()
            for name in names:
                if name == 'mysql' or self.running(name):
                    if name != 'mysql':
                        print(f'{name}: already running.')
                    continue
                source = Path(self.config['source'])
                scripts = {'lending': 'app/lending_service.py', 'dashboard': 'app/dashboard_service.py',
                           'reporting': 'reporting/service.py', 'delinquency': 'app/delinquency_worker.py'}
                command = [self.config['python'], '-B', str(source / scripts[name])]
                if name == 'lending':
                    command += ['--port', '8765', '--dashboard-url', 'http://127.0.0.1:8766/dashboard']
                elif name == 'dashboard':
                    command += ['--port', '8766', '--lending-url', 'http://127.0.0.1:8765']
                elif name == 'reporting':
                    require((self.home / 'run/warehouse.duckdb').is_file(), 'Persistent warehouse is missing; no empty replacement created.')
                    command += ['--port', '8767', '--lending-url', 'http://127.0.0.1:8765',
                                '--warehouse', str(self.home / 'run/warehouse.duckdb'), '--quarters', *self.config['quarters']]
                process = self.spawn(name, command, self.service_env(name))
                started.append(name)
                self.wait_ready(name, process)
        except BaseException:
            for name in reversed(started):
                self.stop(name)
            raise

    def status(self):
        print(f'Demo home: {self.home}\nBuild: {self.config.get("tag", "none")} {self.config.get("sha", "")}')
        for name in SERVICES:
            pid = self.running(name)
            state = f'running (PID {pid})' if pid else 'stopped'
            if pid and name in PORTS:
                try:
                    state += ' / healthy' if http(PORTS[name], '/healthz').get('service') == name else ' / unexpected health response'
                except (OSError, URLError, ValueError):
                    state += ' / health unavailable'
            print(f'{name:12} {state}')
        print('Lending: http://127.0.0.1:8765/borrower\nDashboard: http://127.0.0.1:8766/dashboard')


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    default = Path(tempfile.gettempdir()) / ('cs437-demo-' + hashlib.sha256(str(REPO).encode()).hexdigest()[:10])
    result.add_argument('--home', type=Path, default=Path(os.environ.get('CS437_DEMO_HOME', str(default))),
                        help='Private state directory outside the checkout (reuse across commands)')
    commands = result.add_subparsers(dest='command', required=True)
    build = commands.add_parser('build', help='Build an exact tag on a NEW isolated instance, then set passwords')
    build.add_argument('tag')
    build.add_argument('--sha', help='Expected full commit SHA')
    for name in ('start', 'stop', 'restart'):
        command = commands.add_parser(name)
        command.add_argument('service', nargs='?', choices=('all', *SERVICES), default='all')
    for name in ('passwords', 'status', 'refresh', 'report', 'recover'):
        commands.add_parser(name)
    for name in ('snapshot', 'restore'):
        command = commands.add_parser(name)
        command.add_argument('name', help='Named baseline saved after password setup')
    commands.add_parser('snapshots', help='List saved baseline names')
    logs = commands.add_parser('logs')
    logs.add_argument('service', nargs='?', choices=(*SERVICES, 'build'), default='lending')
    logs.add_argument('--lines', type=int, default=60)
    return result


def main(argv=None):
    os.umask(0o077)
    args = parser().parse_args(argv)
    home = args.home.expanduser().resolve()
    require(home != REPO and REPO not in home.parents, 'Choose --home outside the repository.')
    if args.command == 'build':
        require(not home.exists(), 'Build requires a new --home. Existing demo data is never reset.')
        # Reject an incompatible installation before creating a home or data dir.
        tools = mysql_tools()
        home.mkdir(parents=True, mode=0o700)
        (home / 'logs').mkdir(mode=0o700)
    else:
        require(home.is_dir(), 'Demo not built. Run: bash demo.sh build YOUR_EXACT_TAG')
        require(home.stat().st_uid == os.getuid() and home.stat().st_mode & 0o077 == 0,
                'Demo home must be owned by you and private (mode 0700).')
    with (home / '.controller.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DemoError('Another launcher command is active for this demo home.') from None
        demo = Demo(home)
        require(args.command in ('recover', 'stop', 'status', 'logs')
                or not (home / 'restore-journal.json').exists(),
                'A restore was interrupted. Run: bash demo.sh recover before any other operation.')
        if args.command == 'build':
            demo.build(args.tag, args.sha, tools=tools)
        elif args.command in ('stop', 'restart'):
            for name in reversed(SERVICES) if args.service == 'all' else (args.service,):
                demo.stop(name)
            if args.command == 'restart':
                demo.start(args.service)
        elif args.command == 'start':
            demo.start(args.service)
        elif args.command == 'passwords':
            demo.passwords()
        elif args.command == 'status':
            demo.status()
        elif args.command == 'snapshot':
            demo.snapshot(args.name)
        elif args.command == 'restore':
            demo.restore(args.name)
        elif args.command == 'recover':
            demo.recover()
        elif args.command == 'snapshots':
            parent = home / 'snapshots'
            require(not parent.is_symlink(), 'Snapshot directory must not be linked.')
            for saved in sorted(parent.iterdir()) if parent.exists() else []:
                if not saved.name.startswith('.') and saved.is_dir() and not saved.is_symlink():
                    print(saved.name)
        elif args.command in ('refresh', 'report'):
            demo.require_ready()
            require(demo.running('reporting'), 'Reporting is not running. Run: bash demo.sh start reporting')
            token = read_json(home / 'tokens.json')['run']
            try:
                value = http(8767, '/v1/loads' if args.command == 'refresh' else '/v1/quarters',
                             token=token, post=args.command == 'refresh')
            except HTTPError as error:
                raise DemoError(f'Reporting returned HTTP {error.code}. See reporting.log; previous publication is preserved.') from None
            print(json.dumps(value, indent=2))
        elif args.command == 'logs':
            require(1 <= args.lines <= 10000, '--lines must be between 1 and 10000.')
            path = home / 'logs' / (args.service + '.log')
            require(path.is_file(), f'No log yet: {path}')
            with path.open(errors='replace') as file:
                print(''.join(deque(file, maxlen=args.lines)), end='')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nInterrupted. Saved data remains; use status, passwords or start to continue.', file=sys.stderr)
        sys.exit(130)
    except (DemoError, OSError, ValueError, KeyError, subprocess.SubprocessError, URLError) as error:
        # Never render command environments, credential dictionaries or SQL payloads.
        message = str(error) if isinstance(error, DemoError) else type(error).__name__ + ': inspect the demo logs and saved configuration'
        print('Demo launcher: ' + message, file=sys.stderr)
        sys.exit(1)
