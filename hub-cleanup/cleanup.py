"""Reap idle Antigravity IDE hubs left with systemd after the IDE exits."""
from contextlib import ExitStack
import argparse
import os
from pathlib import Path
import select
import signal
import time

HOME = Path.home()
IDE_NAME = 'antigravity-ide'
NODE = Path('/usr/bin/node')
PROC = Path('/proc')
SIDECARS = {b'sidecars/citations_viewer/dist/mcp_entry.cjs',
            b'sidecars/curated_dataset_viewer/dist/mcp_entry.cjs'}


def owned_processes():
    for p in PROC.glob('[0-9]*'):
        try:
            if p.stat().st_uid == os.getuid():
                yield p
        except FileNotFoundError:
            continue


def ide_running():
    for p in owned_processes():
        try:
            if (p / 'comm').read_text(errors='replace').rstrip() == IDE_NAME:
                return True
        except FileNotFoundError:
            continue
    return False


def parent(p):
    return (p / 'stat').read_bytes().rsplit(b')', 1)[1].split()[1].decode()


def adopted(p):
    pid = parent(p)
    return pid == '1' or (PROC / pid / 'comm').read_bytes() == b'systemd\n'


def hub_port(p):
    """Require the installed CLI, IDE launch arguments and extension host origin."""
    cli = HOME / '.gemini/bin/agy'
    if (p / 'exe').readlink() not in (cli, cli.with_name('.agy-agunlocker-original')):
        return None
    args = (p / 'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
    if (len(args) != 4 or args[:2] != [bytes(cli), b'--hub'] or
            not args[2].startswith(b'--hub-port=') or args[3] != b'--app_data_dir=antigravity'):
        return None
    port = args[2].removeprefix(b'--hub-port=')
    if not port.isdigit() or not 0 < int(port) < 65536:
        return None
    env = (p / 'environ').read_bytes().split(b'\0')
    if b'VSCODE_ESM_ENTRYPOINT=vs/workbench/api/node/extensionHostProcess' not in env:
        return None
    owner = next((v[11:] for v in env if v.startswith(b'VSCODE_PID=')), b'')
    if not owner.isdigit() or (PROC / owner.decode()).exists() or not adopted(p):
        return None
    return int(port)


def idle(p):
    try:
        port = hub_port(p)
        if not port:
            return False
        # Check both address families in the hub's network namespace.
        for table in ('tcp', 'tcp6'):
            for row in (p / 'net' / table).read_text().splitlines()[1:]:
                fields = row.split()
                if int(fields[1].split(':')[1], 16) == port and fields[3] in ('01', '02', '03'):
                    return False
        return True
    except (OSError, IndexError, ValueError):
        return False


def is_sidecar(p):
    try:
        if (p / 'exe').readlink() != NODE or (p / 'cwd').readlink() != HOME / '.gemini/config/plugins/scientific-literature':
            return False
        args = (p / 'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
        return len(args) == 2 and args[1] in SIDECARS
    except OSError:
        return False


def pin(stack, p):
    # A pidfd cannot signal a different process if Linux reuses this PID.
    fd = os.pidfd_open(int(p.name))
    stack.callback(os.close, fd)
    return fd


def terminate(p, fd):
    signal.pidfd_send_signal(fd, signal.SIGTERM)
    print(f'Sent SIGTERM to PID {p.name}', flush=True)


def stop_hub(stack, hub, fd):
    children = []
    for p in owned_processes():
        try:
            if parent(p) == hub.name and is_sidecar(p):
                child_fd = pin(stack, p)
                if parent(p) == hub.name and is_sidecar(p):
                    children.append((p, child_fd))
        except OSError:
            continue
    if ide_running() or not idle(hub):
        return
    terminate(hub, fd)
    if not select.select([fd], [], [], 5)[0]:
        print(f'Hub {hub.name} still running, leaving its children alone')
        return
    if children:
        time.sleep(2)
    for p, child_fd in children:
        try:
            if is_sidecar(p) and adopted(p) and not ide_running():
                terminate(p, child_fd)
        except ProcessLookupError:
            continue


def run(grace=30):
    if ide_running():
        return
    with ExitStack() as stack:
        pending = []
        for p in owned_processes():
            if idle(p):
                try:
                    pending.append((p, pin(stack, p)))
                except ProcessLookupError:
                    continue
        deadline = time.monotonic() + grace
        while pending and (remaining := deadline - time.monotonic()) > 0:
            time.sleep(min(2, remaining))
            if ide_running():
                return
            pending = [(p, fd) for p, fd in pending if idle(p)]
        for p, fd in pending:
            try:
                stop_hub(stack, p, fd)
            except ProcessLookupError:
                continue


def preview():
    if ide_running():
        print('IDE запущена. Очистка отложена.')
        return
    candidates = [p.name for p in owned_processes() if idle(p)]
    print('Кандидаты на очистку (PID) —', ', '.join(candidates) or 'нет')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Send SIGTERM after the grace period')
    if parser.parse_args().apply:
        run()
    else:
        preview()
