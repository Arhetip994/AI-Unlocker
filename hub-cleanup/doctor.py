"""Read-only checks for the Linux archive and the most recent IDE hub launch."""
import argparse
import hashlib
from pathlib import Path


SHA256 = 'cd99c65a856438dadcb7559b1073b398b7a2ed4bcf98d4e077a4acebfc8ac09b'


def matches(path, expected):
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest() == expected


def last_launch(root):
    """Keep launch status only. Never return paths, URLs or raw log lines."""
    pattern = '*/window*/exthost/output_logging_*/*-Antigravity.log'
    try:
        logs = sorted(root.glob(pattern), key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for log in logs:
            status = None
            with log.open(errors='replace') as handle:
                for line in handle:
                    if '[LAUNCH] Spawning ' in line and '--hub' in line.split():
                        status = 'unknown'
                    elif status and '--no-server cannot be used with --hub' in line:
                        status = 'conflict'
                    elif status and '[LAUNCH] Server at ' in line and ' is READY' in line:
                        status = 'ready'
            if status:
                return status
    except OSError:
        return 'unknown'
    return 'unknown'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, nargs='?', help='AG_2.43.1.1_linux.tar.gz')
    args = parser.parse_args(argv)
    result = 0
    if args.archive:
        try:
            ok = matches(args.archive, SHA256)
        except OSError:
            print('Не удалось прочитать архив.')
            return 2
        print('SHA-256 архива Linux v2.43.1.1 —', 'совпадает' if ok else 'не совпадает')
        if not ok:
            result = 1
    status = last_launch(Path.home() / '.config/Antigravity IDE/logs')
    print('Последний запуск хаба в журналах IDE —', {
        'ready': 'сервер сообщил о готовности',
        'conflict': 'конфликт --no-server и --hub',
        'unknown': 'недостаточно данных',
    }[status])
    return result or (3 if status == 'conflict' else 0)


if __name__ == '__main__':
    raise SystemExit(main())
