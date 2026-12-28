import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest

import manager


class Service:
    """No user systemd in tests. File transactions use real temporary files."""
    def __init__(self):
        self.running = True
        self.starts = 0
        self.stops = 0
        self.fail_next = False

    def active(self):
        return self.running

    def stop(self):
        self.stops += 1
        self.running = False

    def start(self):
        self.starts += 1
        self.running = True

    def wait_healthy(self):
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError('candidate failed')


class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.service = Service()
        self.app = manager.Installation(self.home, self.service, busy=lambda: False)
        for path in self.app.targets:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'old binary')
            path.chmod(0o755)
        self.app.settings.parent.mkdir(parents=True, exist_ok=True)
        self.app.settings.write_text('{"dns": true, "secret": "private-test-value"}')
        self.archive = self.home / 'update.tar.gz'
        with tarfile.open(self.archive, 'w:gz') as tar:
            data = b'\x7fELFnew binary'
            member = tarfile.TarInfo('release/ag_unlocker')
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))

    def test_unknown_candidate_requires_explicit_acceptance_without_stopping(self):
        with self.assertRaises(ValueError):
            self.app.update(self.archive)
        self.assertEqual(self.service.stops, 0)
        self.assertTrue(all(p.read_bytes() == b'old binary' for p in self.app.targets))

    def test_update_and_restore_all_files_and_settings(self):
        snapshot = self.app.update(self.archive, accept_risk=True)
        self.assertTrue(all(p.read_bytes() == b'\x7fELFnew binary' for p in self.app.targets))
        self.app.settings.write_text('{}')
        self.app.restore(snapshot)
        self.assertTrue(all(p.read_bytes() == b'old binary' for p in self.app.targets))
        self.assertIn('private-test-value', self.app.settings.read_text())
        self.assertTrue(self.service.running)

    def test_health_failure_rolls_back_before_returning_error(self):
        self.service.fail_next = True
        with self.assertRaisesRegex(RuntimeError, 'candidate failed'):
            self.app.update(self.archive, accept_risk=True)
        self.assertTrue(all(p.read_bytes() == b'old binary' for p in self.app.targets))
        self.assertTrue(self.service.running)
        self.assertEqual(self.service.starts, 2)
        self.assertFalse(self.app.pending.exists())

    def test_stopped_service_remains_stopped(self):
        self.service.running = False
        self.app.update(self.archive, accept_risk=True)
        self.assertFalse(self.service.running)
        self.assertEqual(self.service.starts, 0)

    def test_snapshot_is_private_and_detects_corrupted_backup(self):
        snapshot = self.app.snapshot()
        self.assertEqual(snapshot.stat().st_mode & 0o777, 0o700)
        manifest = json.loads((snapshot / 'manifest.json').read_text())
        self.assertNotIn('private-test-value', json.dumps(manifest))
        (snapshot / manifest['files'][0]['backup']).write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            self.app.restore(snapshot)
        self.assertEqual(self.service.stops, 0)

    def test_busy_installation_cannot_be_changed(self):
        self.app.busy = lambda: True
        with self.assertRaises(ValueError):
            self.app.update(self.archive, accept_risk=True)
        self.assertEqual(self.service.stops, 0)

    def test_snapshot_remembers_missing_settings(self):
        self.app.settings.unlink()
        snapshot = self.app.snapshot()
        self.app.settings.write_text('{}')
        self.app.restore(snapshot)
        self.assertFalse(self.app.settings.exists())

    def test_symlink_binary_in_archive_rejected(self):
        with tarfile.open(self.archive, 'w:gz') as tar:
            link = tarfile.TarInfo('release/ag_unlocker')
            link.type = tarfile.SYMTYPE
            link.linkname = '/bin/sh'
            tar.addfile(link)
        with self.assertRaises(ValueError):
            manager.candidate(self.archive)

    def test_path_traversal_in_archive_rejected(self):
        with tarfile.open(self.archive, 'w:gz') as tar:
            member = tarfile.TarInfo('../ag_unlocker')
            member.size = 4
            tar.addfile(member, io.BytesIO(b'\x7fELF'))
        with self.assertRaises(ValueError):
            manager.candidate(self.archive)

    def test_snapshot_cannot_redirect_restore_outside_targets(self):
        snapshot = self.app.snapshot()
        manifest_file = snapshot / 'manifest.json'
        manifest = json.loads(manifest_file.read_text())
        manifest['files'][0]['target'] = str(self.home / 'unrelated')
        manifest_file.write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            self.app.restore(snapshot)
        self.assertEqual(self.service.stops, 0)

    def test_pending_transaction_blocks_another_update(self):
        snapshot = self.app.snapshot()
        self.app.pending.write_text(str(snapshot))
        with self.assertRaises(ValueError):
            self.app.update(self.archive, accept_risk=True)
        self.assertEqual(self.service.stops, 0)

    def test_wrong_expected_hash_never_stops_service(self):
        with self.assertRaises(ValueError):
            self.app.update(self.archive, accept_risk=True, expected_sha256='0' * 64)
        self.assertEqual(self.service.stops, 0)

    def test_recover_restores_interrupted_update(self):
        snapshot = self.app.snapshot()
        self.app.targets[0].write_bytes(b'partial update')
        self.app.pending.write_text(json.dumps({'snapshot': str(snapshot)}))
        self.app.recover()
        self.assertTrue(all(p.read_bytes() == b'old binary' for p in self.app.targets))
        self.assertFalse(self.app.pending.exists())

    def test_failed_recovery_keeps_original_recovery_point(self):
        snapshot = self.app.snapshot()
        self.app.targets[0].write_bytes(b'partial update')
        self.app.pending.write_text(json.dumps({'snapshot': str(snapshot)}))
        self.service.fail_next = True
        with self.assertRaises(RuntimeError):
            self.app.recover()
        self.assertEqual(json.loads(self.app.pending.read_text())['snapshot'], str(snapshot))
        self.app.recover()
        self.assertTrue(all(p.read_bytes() == b'old binary' for p in self.app.targets))

    def test_pending_recovery_cannot_be_replaced_by_different_restore(self):
        first = self.app.snapshot()
        second = self.app.snapshot()
        self.app.pending.write_text(json.dumps({'snapshot': str(first)}))
        with self.assertRaises(ValueError):
            self.app.restore(second)
        self.assertEqual(self.service.stops, 0)

    def test_duplicate_binary_in_archive_rejected(self):
        with tarfile.open(self.archive, 'w:gz') as tar:
            for name in ('a/ag_unlocker', 'b/ag_unlocker'):
                row = tarfile.TarInfo(name)
                row.size = 4
                tar.addfile(row, io.BytesIO(b'\x7fELF'))
        with self.assertRaises(ValueError):
            manager.candidate(self.archive)

    def test_third_local_copy_is_also_updated(self):
        third = self.home / 'Apps/AG_2.43.0_linux/ag_unlocker'
        third.parent.mkdir(parents=True)
        third.write_bytes(b'old binary')
        self.app = manager.Installation(self.home, self.service, busy=lambda: False)
        self.app.update(self.archive, accept_risk=True)
        self.assertEqual(third.read_bytes(), b'\x7fELFnew binary')

    def test_parallel_operation_rejected(self):
        with self.app.locked():
            with self.assertRaises(ValueError):
                self.app.snapshot()

    def test_report_gives_specific_repair_hints_without_raw_settings(self):
        report = self.app.diagnose()
        report['proxy_active'] = False
        report['binary_copies_match'] = False
        text = manager.report_text(report)
        self.assertIn('systemctl --user start ag-unlocker-proxy.service', text)
        self.assertIn('различаются', text)
        self.assertNotIn('private-test-value', text)

    def test_proxy_health_requires_own_listening_socket(self):
        import socket
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.assertTrue(manager.listening(os.getpid(), port))
        self.assertFalse(manager.listening(os.getpid(), port))

    def test_partial_copy_failure_restores_every_binary(self):
        from unittest.mock import patch
        original = manager.atomic_copy
        failed = False
        def copy(source, target, mode):
            nonlocal failed
            if target == self.app.targets[1] and not failed:
                failed = True
                raise OSError('disk write failed')
            return original(source, target, mode)
        with patch.object(manager, 'atomic_copy', side_effect=copy):
            with self.assertRaisesRegex(RuntimeError, 'Предыдущая сборка восстановлена'):
                self.app.update(self.archive, accept_risk=True)
        self.assertTrue(all(p.read_bytes() == b'old binary' for p in self.app.targets))
        self.assertTrue(self.service.running)

    def test_known_upstream_features_show_regressions(self):
        result = manager.compatibility(manager.UPSTREAM_BINARY)
        self.assertFalse(result['compatible'])
        self.assertEqual(result['features']['linux_dns'], 'missing')
        self.assertEqual(result['features']['hub_launch'], 'at_risk')

    def test_diagnostics_does_not_include_settings_secrets(self):
        result = self.app.diagnose()
        self.assertNotIn('private-test-value', json.dumps(result))
        self.assertTrue(result['binary_copies_match'])
        self.assertTrue(result['dns_enabled'])


if __name__ == '__main__':
    unittest.main()
