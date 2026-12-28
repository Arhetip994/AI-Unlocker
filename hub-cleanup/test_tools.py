import io
import hashlib
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
import doctor


class ToolsTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name)

    def test_check_streams_archive_and_detects_changes(self):
        file = self.home / 'release.tar.gz'
        file.write_bytes(b'test')
        expected = hashlib.sha256(b'test').hexdigest()
        self.assertTrue(doctor.matches(file, expected))
        file.write_bytes(b'test + more')
        self.assertFalse(doctor.matches(file, expected))

    def test_latest_launch_hides_sensitive_log_content(self):
        log = self.home / '20260101T120000/window1/exthost/output_logging_1/2-Antigravity.log'
        log.parent.mkdir(parents=True)
        log.write_text('[LAUNCH] Spawning agy --hub --hub-port=1\n'
                       'Error: --no-server cannot be used with --hub private\n'
                       '[LAUNCH] Spawning agy --hub --hub-port=2\n'
                       '[LAUNCH] Server at http://localhost:2/#t=private is READY after 4 attempts\n')
        self.assertEqual(doctor.last_launch(self.home), 'ready')
        with log.open('a') as out:
            out.write('[LAUNCH] Spawning agy --hub --hub-port=3\n'
                      'Error: --no-server cannot be used with --hub private\n')
        self.assertEqual(doctor.last_launch(self.home), 'conflict')

    def test_missing_logs_are_unknown(self):
        self.assertEqual(doctor.last_launch(self.home), 'unknown')

    def test_foreign_archive_returns_nonzero(self):
        file = self.home / 'wrong.tar.gz'
        file.write_text('wrong data')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(doctor.main([str(file)]), 1)
