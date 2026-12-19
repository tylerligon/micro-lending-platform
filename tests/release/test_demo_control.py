"""Controller safety cases using isolated files and mocked processes; no MySQL."""
import importlib.util
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location('demo_control', Path(__file__).parents[2] / 'build/demo_control.py')
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)


class DemoControlTests(unittest.TestCase):
    def test_mysql_argument_rewrite_keeps_the_same_process_identity(self):
        saved = 'Wed Dec  9 03:08:52 2026 /mysql/bin/mysqld --instrument=ON --log-error=/tmp/server.log'
        stable = 'Wed Dec  9 03:08:52 2026 /mysql/bin/mysqld'
        self.assertTrue(control.same_process(saved, stable))
        self.assertFalse(control.same_process(saved, stable.replace('03:08:52', '03:09:52')))
        self.assertFalse(control.same_process(saved, stable.replace('/mysql/bin/mysqld', '/other/mysqld')))

    def test_wrong_mysql_major_is_rejected_during_tool_preflight(self):
        result = Mock(returncode=0, stdout='mysql  Ver 26.7.0 for macos15 on arm64', stderr='')
        with patch.dict(os.environ, {'MYSQL_BASE': '/example/mysql',
                                    'MYSQL_BIN': '/example/mysql/bin/mysql',
                                    'MYSQLD_BIN': '/example/mysql/bin/mysqld',
                                    'MYSQL_CONFIG_EDITOR_BIN': '/example/mysql/bin/mysql_config_editor'}), \
                patch.object(control.shutil, 'which', side_effect=lambda path: path), \
                patch.object(control.subprocess, 'run', return_value=result):
            with self.assertRaisesRegex(control.DemoError, 'requires Oracle MySQL 8'):
                control.mysql_tools()

    def test_existing_build_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            marker = home / 'keep'
            marker.write_text('business data')
            with self.assertRaises(control.DemoError):
                control.main(['--home', str(home), 'build', 'some-tag'])
            self.assertEqual(marker.read_text(), 'business data')

    def test_stale_pid_does_not_signal_an_unrelated_process(self):
        with tempfile.TemporaryDirectory() as directory:
            demo = control.Demo(Path(directory))
            demo.config = {'source': str(Path(directory) / 'source')}
            control.private_json(demo.record_path('lending'), {'pid': 23456, 'identity': 'old process'})
            with patch.object(control, 'fingerprint', return_value='different process'), \
                    patch.object(control.os, 'killpg') as kill:
                demo.stop('lending')
            kill.assert_not_called()

    def test_framework_python_reexec_is_recognized_only_for_our_script(self):
        birth = 'Wed Dec  9 03:32:06 2026 '
        saved = birth + '/private/tmp/demo/venv/bin/python'
        script = '/private/tmp/demo/source/reporting/service.py'
        current = birth + '/Library/Frameworks/Python.app/Python -B ' + script + ' --port 8767'
        self.assertTrue(control.same_process(saved, current, script))
        self.assertFalse(control.same_process(saved, current.replace(script, '/other/service.py'), script))
        self.assertFalse(control.same_process(saved, current.replace('03:32:06', '03:33:06'), script))

    def test_reporting_has_no_ods_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / 'run').mkdir()
            control.private_json(home / 'run/private-service-credentials.json', {
                'quarterly_publish': 'publish-secret', 'quarterly_auditor': 'reader-secret'})
            control.private_json(home / 'tokens.json', {'run': 'run-secret', 'extract': 'extract-secret'})
            demo = control.Demo(home)
            demo.config = {'socket': '/private/example.sock'}
            with patch.dict(os.environ, {'ODS_PASSWORD': 'ambient-secret',
                                        'LENDING_MYSQL_PASSWORD': 'ambient-runtime-secret'}):
                env = demo.service_env('reporting')
            self.assertNotIn('ODS_PASSWORD', env)
            self.assertNotIn('LENDING_MYSQL_PASSWORD', env)
            self.assertEqual(env['REPORT_USER'], 'quarterly_publish')

    def test_runtime_credentials_are_private_and_not_in_wrapper(self):
        with tempfile.TemporaryDirectory(prefix='demo space ') as directory:
            home = Path(directory)
            (home / 'run').mkdir()
            control.private_json(home / 'run/private-service-credentials.json', {'console_operator': 'private-secret'})
            demo = control.Demo(home)
            demo.config = {'python': '/example/python', 'mysql': '/example/mysql',
                           'socket': str(home / 'mysql.sock')}
            demo.runtime_adapter()
            self.assertEqual((home / 'runtime.cnf').stat().st_mode & 0o777, 0o600)
            self.assertNotIn('private-secret', (home / 'runtime-mysql').read_text())
            self.assertNotIn('private-secret', (home / 'runtime_mysql.py').read_text())
            self.assertIn('private-secret', (home / 'runtime.cnf').read_text())

    def test_failed_start_only_stops_processes_started_by_that_command(self):
        with tempfile.TemporaryDirectory() as directory:
            demo = control.Demo(Path(directory))
            demo.config = {'source': directory, 'python': '/example/python'}
            with patch.object(demo, 'require_ready'), \
                    patch.object(demo, 'start_mysql', return_value=False), \
                    patch.object(demo, 'passwords'), patch.object(demo, 'runtime_adapter'), \
                    patch.object(demo, 'running', return_value=None), \
                    patch.object(demo, 'service_env', return_value={}), \
                    patch.object(demo, 'spawn', return_value=Mock()), \
                    patch.object(demo, 'wait_ready', side_effect=control.DemoError('failed')), \
                    patch.object(demo, 'stop') as stop:
                with self.assertRaises(control.DemoError):
                    demo.start('lending')
            stop.assert_called_once_with('lending')

    def test_restart_reuses_port_after_a_connection_closes(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket() as server:
            home = Path(directory)
            (home / 'logs').mkdir()
            demo = control.Demo(home)
            demo.config = {'source': directory}
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(('127.0.0.1', 0))
            server.listen()
            address = server.getsockname()

            process = Mock(pid=23456)
            process.poll.return_value = None
            with patch.dict(control.PORTS, {'reporting': address[1]}), \
                    patch.object(control, 'fingerprint', return_value='reporting process'), \
                    patch.object(control.subprocess, 'Popen', return_value=process) as spawn:
                with self.assertRaisesRegex(control.DemoError, 'Port .* is occupied'):
                    demo.spawn('reporting', ['reporting'], {})
                spawn.assert_not_called()

                with socket.create_connection(address, timeout=2) as client:
                    with server.accept()[0] as connection:
                        connection.shutdown(socket.SHUT_WR)
                        self.assertEqual(client.recv(1), b'')
                server.close()

                self.assertIs(demo.spawn('reporting', ['reporting'], {}), process)
                spawn.assert_called_once()

    def test_private_json_is_written_without_group_or_other_access(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.json'
            control.private_json(path, {'state': 'ready'})
            self.assertEqual(json.loads(path.read_text()), {'state': 'ready'})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class DemoSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.home = Path(self.directory.name)
        for name in ('mysql-data', 'run', 'source', 'logs'):
            (self.home / name).mkdir()
        self.demo = control.Demo(self.home)
        self.demo.config = {'state': 'ready', 'sha': 'test-commit', 'tag': 'test-tag',
                            'source': str(self.home / 'source'), 'socket': str(self.home / 'mysql.sock'),
                            'python': '/example/python', 'mysql': '/example/mysql',
                            'mysqld': '/example/mysqld', 'mysql_base': '/example'}
        self.demo.save()
        (self.home / 'mysql-data/users.fixture').write_bytes(b'baseline password hashes and publication')
        (self.home / 'run/warehouse.duckdb').write_bytes(b'baseline warehouse and seen changes')
        (self.home / 'run/private-service-credentials.json').write_bytes(b'baseline service credentials')
        (self.home / 'source/app.fixture').write_bytes(b'tagged source')
        (self.home / 'installer.login').write_bytes(b'baseline installer connection')
        (self.home / 'financial-keys.json').write_bytes(b'baseline encryption keys')
        (self.home / 'tokens.json').write_bytes(b'baseline tokens')
        (self.home / 'logs/fallback.fixture').write_bytes(b'baseline fallback evidence')
        self.quiet = patch.object(self.demo, 'quiesce')
        self.quiesce = self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def test_roundtrip_restores_passwords_warehouse_keys_and_removes_practice_state(self):
        self.demo.snapshot('baseline')
        (self.home / 'mysql-data/users.fixture').write_bytes(b'practice payments and changed hash')
        (self.home / 'run/warehouse.duckdb').write_bytes(b'practice batch')
        (self.home / 'tokens.json').write_bytes(b'practice token')
        (self.home / 'logs/fallback.fixture').write_bytes(b'practice fallback')
        (self.home / 'run/practice-only').write_bytes(b'practice')
        self.demo.restore('baseline')
        self.assertEqual((self.home / 'mysql-data/users.fixture').read_bytes(), b'baseline password hashes and publication')
        self.assertEqual((self.home / 'run/warehouse.duckdb').read_bytes(), b'baseline warehouse and seen changes')
        self.assertEqual((self.home / 'tokens.json').read_bytes(), b'baseline tokens')
        self.assertEqual((self.home / 'logs/fallback.fixture').read_bytes(), b'baseline fallback evidence')
        self.assertFalse((self.home / 'run/practice-only').exists())
        self.assertFalse((self.home / 'restore-journal.json').exists())
        self.assertEqual(len(list((self.home / 'recoveries').iterdir())), 1)
        # Baselines are reusable and remain untouched by restore.
        self.demo.restore('baseline')
        self.assertEqual(len(list((self.home / 'recoveries').iterdir())), 2)

    def test_existing_baseline_cannot_be_overwritten(self):
        self.demo.snapshot('baseline')
        self.quiesce.reset_mock()
        with self.assertRaises(control.DemoError):
            self.demo.snapshot('baseline')
        self.quiesce.assert_not_called()

    def test_corrupt_baseline_is_rejected_before_services_stop(self):
        self.demo.snapshot('baseline')
        (self.home / 'snapshots/baseline/payload/tokens.json').write_bytes(b'corrupt')
        self.quiesce.reset_mock()
        with self.assertRaisesRegex(control.DemoError, 'integrity'):
            self.demo.restore('baseline')
        self.quiesce.assert_not_called()
        self.assertEqual((self.home / 'tokens.json').read_bytes(), b'baseline tokens')

    def test_failed_install_recovers_the_complete_pre_restore_state(self):
        self.demo.snapshot('baseline')
        (self.home / 'mysql-data/users.fixture').write_bytes(b'practice retained on failure')
        (self.home / 'tokens.json').write_bytes(b'practice token')
        rename = Path.rename
        failed = False

        def injected(path, target):
            nonlocal failed
            if path.name == 'tokens.json' and path.parent.name == 'payload' \
                    and path.parent.parent.name.startswith('.restore-') and not failed:
                failed = True
                raise OSError('injected installation failure')
            return rename(path, target)

        with patch.object(Path, 'rename', new=injected):
            with self.assertRaises(OSError):
                self.demo.restore('baseline')
        self.assertTrue(failed)
        self.assertEqual((self.home / 'mysql-data/users.fixture').read_bytes(), b'practice retained on failure')
        self.assertEqual((self.home / 'tokens.json').read_bytes(), b'practice token')
        self.assertFalse((self.home / 'restore-journal.json').exists())

    def test_path_traversal_and_external_symlinks_are_rejected(self):
        with self.assertRaises(control.DemoError):
            self.demo.snapshot('../outside')
        (self.home / 'run/link').symlink_to('/etc/passwd')
        with self.assertRaisesRegex(control.DemoError, 'symlink'):
            self.demo.snapshot('linked')
        self.assertFalse((self.home / 'snapshots/linked').exists())


if __name__ == '__main__':
    unittest.main()
