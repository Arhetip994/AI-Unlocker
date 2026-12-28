"""Exercise the real panel process with a scripted dialog command."""
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


class PanelTest(unittest.TestCase):
    def test_read_checks_snapshot_and_cancel_without_real_desktop(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            archive = home / 'update.tar.gz'
            with tarfile.open(archive, 'w:gz') as tar:
                entry = tarfile.TarInfo('release/ag_unlocker')
                entry.size = 4
                tar.addfile(entry, io.BytesIO(b'\x7fELF'))
            settings = home / '.local/share/agunlocker/settings.json'
            settings.parent.mkdir(parents=True)
            settings.write_text('{"secret": "never-include-this"}')
            tools = home / 'bin'
            tools.mkdir()
            zenity = tools / 'zenity'
            zenity.write_text('''#!/usr/bin/python3
import os,sys
from pathlib import Path
home = Path.home()
a = sys.argv[1:]
if '--radiolist' in a:
    count = home / 'count'
    n = int(count.read_text()) if count.exists() else 0
    count.write_text(str(n + 1))
    if n >= 3: sys.exit(1)
    print(['diagnose', 'compatibility', 'snapshot'][n])
elif '--file-selection' in a:
    print(home / 'update.tar.gz')
elif '--text-info' in a:
    report = Path(next(x.split('=', 1)[1] for x in a if x.startswith('--filename=')))
    with (home / 'reports').open('a') as out: out.write(report.read_text())
elif '--progress' in a:
    sys.stdin.read()
''')
            zenity.chmod(0o755)
            env = dict(os.environ, HOME=tmp, PATH=str(tools) + os.pathsep + os.environ['PATH'])
            result = subprocess.run([sys.executable, '-I', '-B', str(Path(__file__).with_name('panel.py'))],
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = (home / 'reports').read_text()
            self.assertIn('Локальная диагностика', report)
            self.assertIn('Совместимость', report)
            self.assertIn('Резервная копия создана', report)
            self.assertNotIn('never-include-this', report)
            snapshots = list((home / '.local/share/ai-unlocker-linux-tools/backups').glob('*/manifest.json'))
            self.assertEqual(len(snapshots), 1)
            self.assertEqual(settings.read_text(), '{"secret": "never-include-this"}')


if __name__ == '__main__':
    unittest.main()
