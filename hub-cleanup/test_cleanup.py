"""Linux integration tests using disposable stand-ins and real pidfds."""
import os
from pathlib import Path
import select
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest

import cleanup


class CleanupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.home = Path(tmp.name)
        cls.cli = cls.home / '.gemini/bin/agy'
        cls.cli.parent.mkdir(parents=True)
        cls.native = cls.cli.with_name('.agy-agunlocker-original')
        cls.ide = cls.home / 'test-ag-ide'
        cls.node = cls.home / 'node'
        cls.plugin = cls.home / '.gemini/config/plugins/scientific-literature'
        cls.plugin.mkdir(parents=True)
        subprocess.run(['cc', '-x', 'c', '-', '-o', cls.native], check=True, text=True, input=r'''
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
int main(void) {
    if (getenv("TEST_SIDECAR") && !fork()) {
        unsetenv("TEST_SIDECAR");
        execl(getenv("TEST_NODE"), "node", "sidecars/citations_viewer/dist/mcp_entry.cjs", NULL);
        _exit(1);
    }
    for (;;) pause();
}''')
        for target in (cls.ide, cls.node):
            shutil.copy(cls.native, target)
        for key, value in dict(HOME=cls.home, IDE_NAME=cls.ide.name, NODE=cls.node).items():
            cls.addClassCleanup(setattr, cleanup, key, getattr(cleanup, key))
            setattr(cleanup, key, value)

    def setUp(self):
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        self.listener = listener
        self.args = [str(self.cli), '--hub', '--hub-port=%d' % listener.getsockname()[1],
                     '--app_data_dir=antigravity']
        self.env = dict(VSCODE_PID='4194305', VSCODE_ESM_ENTRYPOINT='vs/workbench/api/node/extensionHostProcess')

    def track(self, pid):
        fd = os.pidfd_open(pid)
        self.addCleanup(os.close, fd)
        def stop():
            if not self.exited(fd):
                signal.pidfd_send_signal(fd, signal.SIGKILL)
        self.addCleanup(stop)
        return fd

    def exited(self, fd, timeout=0):
        return bool(select.select([fd], [], [], timeout)[0])

    def orphan(self):
        cmd = ['python3', '-c', 'import subprocess,sys; print(subprocess.Popen(sys.argv[2:], executable=sys.argv[1], stdout=subprocess.DEVNULL).pid)', self.native, *self.args]
        pid = int(subprocess.check_output(cmd, env=self.env, cwd=self.plugin, text=True))
        self.pid = pid
        return self.track(pid)

    def test_orphan_and_known_sidecar_exit(self):
        self.env.update(TEST_SIDECAR='1', TEST_NODE=str(self.node))
        hub = self.orphan()
        children = Path(f'/proc/{self.pid}/task/{self.pid}/children')
        for _ in range(100):
            if children.read_text().strip():
                break
            time.sleep(.01)
        node = self.track(int(children.read_text()))
        cleanup.run(.1)
        self.assertTrue(self.exited(hub, 1))
        self.assertTrue(self.exited(node, 1))

    def test_preview_leaves_candidate_running(self):
        import io
        import contextlib
        hub = self.orphan()
        report = io.StringIO()
        with contextlib.redirect_stdout(report):
            cleanup.preview()
        self.assertIn(str(self.pid), report.getvalue())
        self.assertFalse(self.exited(hub))

    def test_malformed_port_survives(self):
        self.args[2] += '=invalid'
        hub = self.orphan()
        cleanup.run(.1)
        self.assertFalse(self.exited(hub))

    def test_independent_hub_survives(self):
        self.env.clear()
        hub = self.orphan()
        cleanup.run(.1)
        self.assertFalse(self.exited(hub))

    def test_manual_hub_with_only_vscode_pid_survives(self):
        del self.env['VSCODE_ESM_ENTRYPOINT']
        hub = self.orphan()
        cleanup.run(.1)
        self.assertFalse(self.exited(hub))

    def test_other_node_session_survives(self):
        with subprocess.Popen(['node', 'sidecars/citations_viewer/dist/mcp_entry.cjs'],
                              executable=self.node, cwd=self.plugin) as node:
            try:
                hub = self.orphan()
                cleanup.run(.1)
                self.assertTrue(self.exited(hub, 1))
                self.assertIsNone(node.poll())
            finally:
                node.terminate()

    def test_live_owner_survives(self):
        self.env['VSCODE_PID'] = str(os.getpid())
        hub = self.orphan()
        cleanup.run(.1)
        self.assertFalse(self.exited(hub))

    def test_attached_hub_survives(self):
        with subprocess.Popen(self.args, executable=self.native, env=self.env) as proc:
            try:
                cleanup.run(.1)
                self.assertIsNone(proc.poll())
            finally:
                proc.terminate()

    def test_connected_client_delays_cleanup(self):
        hub = self.orphan()
        with socket.create_connection(self.listener.getsockname()) as client, self.listener.accept()[0]:
            cleanup.run(.1)
            self.assertFalse(self.exited(hub))
        cleanup.run(.1)
        self.assertTrue(self.exited(hub, 1))

    def test_reopening_ide_during_grace_cancels_cleanup(self):
        hub = self.orphan()
        with subprocess.Popen(['sh', '-c', 'sleep .1; exec "$1"', 'sh', self.ide]) as ide:
            try:
                cleanup.run(.4)
                self.assertFalse(self.exited(hub))
            finally:
                ide.terminate()

    def test_non_hub_cli_survives(self):
        self.args[1] = '--hub-other'
        hub = self.orphan()
        cleanup.run(.1)
        self.assertFalse(self.exited(hub))


if __name__ == '__main__':
    unittest.main()
