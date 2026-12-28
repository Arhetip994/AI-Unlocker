"""Local diagnostics, archive compatibility and recoverable application updates."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

# Local imports also work when launched with python -I.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import doctor

FIXED_BINARY = '898ae95ca9501e6527b080091f71dc7ec30708c4cdd316444b0307b866a316c5'
UPSTREAM_BINARY = '51ac839ef7eae3f592a28515ffe1f5952ca211bb12d691b00cfe5304675a61e7'
MAX_BINARY = 100 * 1024 * 1024
UNIT = 'ag-unlocker-proxy.service'


def digest(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def command(args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=8)
        return result.returncode, result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return -1, ''


def compatibility(binary_hash):
    if binary_hash == FIXED_BINARY:
        return dict(version='2.43.0 local', compatible=True, features={
            'linux_dns': 'present', 'hub_launch': 'present', 'native_cli': 'present'})
    if binary_hash == UPSTREAM_BINARY:
        return dict(version='2.43.1.1 upstream', compatible=False, features={
            'linux_dns': 'missing', 'hub_launch': 'at_risk', 'native_cli': 'present'})
    return dict(version='unknown', compatible=False, features={
        'linux_dns': 'unknown', 'hub_launch': 'unknown', 'native_cli': 'unknown'})


def candidate(archive):
    """Read one regular ELF file without extracting paths or executing scripts."""
    with Path(archive).open('rb') as frozen:
        raw = frozen.read(MAX_BINARY * 2 + 1)
    if len(raw) > MAX_BINARY * 2:
        raise ValueError('Архив превышает 200 МиБ.')
    archive_hash = hashlib.sha256(raw).hexdigest()
    import io
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:*') as tar:
        matches = []
        total = 0
        for index, entry in enumerate(tar):
            total += entry.size
            if total > MAX_BINARY * 2:
                raise ValueError('Распакованный архив превышает 200 МиБ.')
            if index > 5000:
                raise ValueError('Слишком много файлов в архиве.')
            name = PurePosixPath(entry.name)
            if name.is_absolute() or '..' in name.parts:
                raise ValueError('Недопустимый путь в архиве.')
            if name.name == 'ag_unlocker':
                if not entry.isfile() or not 4 <= entry.size <= MAX_BINARY:
                    raise ValueError('Бинарник должен быть обычным файлом размером до 100 МиБ.')
                with tar.extractfile(entry) as stream:
                    data = stream.read(MAX_BINARY + 1)
                if len(data) != entry.size or not data.startswith(b'\x7fELF'):
                    raise ValueError('В архиве отсутствует подходящий ELF-бинарник.')
                matches.append(data)
        if len(matches) != 1:
            raise ValueError('Ожидается ровно один файл ag_unlocker в архиве.')
    data = matches[0]
    info = compatibility(hashlib.sha256(data).hexdigest())
    info['archive_sha256'] = archive_hash
    info['binary_sha256'] = hashlib.sha256(data).hexdigest()
    return info, data


def processes_busy():
    native = Path.home() / '.gemini/bin/.agy-agunlocker-original'
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if proc.stat().st_uid == os.getuid():
                if (proc / 'comm').read_text().strip() == 'antigravity-ide':
                    return True
                if (proc / 'exe').readlink() == native:
                    return True
        except OSError:
            continue
    return False


def listening(pid, port=53129):
    try:
        p = Path('/proc') / str(pid)
        inodes = set()
        for fd in (p / 'fd').iterdir():
            try:
                link = fd.readlink().as_posix()
                if link.startswith('socket:['):
                    inodes.add(link[8:-1])
            except OSError:
                pass
        for table in ('tcp', 'tcp6'):
            for line in (p / 'net' / table).read_text().splitlines()[1:]:
                row = line.split()
                if row[3] == '0A' and int(row[1].split(':')[1], 16) == port and row[9] in inodes:
                    return True
    except (OSError, IndexError, ValueError):
        pass
    return False


class SystemService:
    def active(self):
        return command(['systemctl', '--user', 'is-active', UNIT])[1] == 'active'

    def validate(self, executable):
        code, result = command(['systemctl', '--user', 'show', UNIT, '-p', 'ExecStart', '--value'])
        if code or f'path={executable} ;' not in result:
            raise ValueError('ExecStart службы отличается от пути обновляемого прокси.')

    def stop(self):
        if command(['systemctl', '--user', 'stop', UNIT])[0]:
            raise RuntimeError('Не удалось остановить службу прокси.')

    def start(self):
        if command(['systemctl', '--user', 'start', UNIT])[0]:
            raise RuntimeError('Не удалось запустить службу прокси.')

    def wait_healthy(self):
        consecutive = 0
        for _ in range(15):
            _, pid = command(['systemctl', '--user', 'show', UNIT, '-p', 'MainPID', '--value'])
            good = self.active() and pid.isdigit() and listening(int(pid))
            consecutive = consecutive + 1 if good else 0
            if consecutive == 3:
                return
            time.sleep(1)
        raise RuntimeError('Прокси не прошёл проверку службы и собственного порта 53129.')


def atomic_copy(source, target, mode):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.agu-', dir=target.parent)
    try:
        with os.fdopen(fd, 'wb') as out, Path(source).open('rb') as inp:
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
            os.fchmod(out.fileno(), mode)
        os.replace(name, target)
        directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class Installation:
    def __init__(self, home=None, service=None, busy=None):
        self.home = Path(home) if home else Path.home()
        self.targets = [self.home / '.local/share/ag-unlocker/ag_unlocker',
                        self.home / '.local/share/agunlocker/ag_proxy']
        package = self.home / 'Apps/AG_2.43.0_linux/ag_unlocker'
        if package.exists():
            self.targets.append(package)
        self.settings = self.home / '.local/share/agunlocker/settings.json'
        self.root = self.home / '.local/share/ai-unlocker-linux-tools'
        self.backups = self.root / 'backups'
        self.pending = self.root / 'pending.json'
        self.service = service if service is not None else SystemService()
        self.busy = busy if busy is not None else processes_busy

    @contextmanager
    def locked(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)
        with (self.root / 'lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError('Другая операция обновления уже выполняется.') from None
            yield

    def _check(self):
        if self.busy():
            raise ValueError('Сначала полностью закройте IDE и сессии CLI.')
        if hasattr(self.service, 'validate'):
            self.service.validate(self.targets[1])
        for path in self.targets:
            if path.is_symlink() or not path.is_file():
                raise ValueError('Одна из копий бинарника отсутствует или является ссылкой.')
        if self.settings.is_symlink():
            raise ValueError('Файл настроек является символической ссылкой.')

    def _snapshot(self):
        self.backups.mkdir(mode=0o700, exist_ok=True)
        ident = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid.uuid4().hex[:8]
        folder = self.backups / ident
        folder.mkdir(mode=0o700)
        manifest = {'schema': 1, 'service_active': self.service.active(), 'files': []}
        for index, target in enumerate([*self.targets, self.settings]):
            if target.is_symlink():
                raise ValueError('Снимок не поддерживает символические ссылки.')
            row = dict(target=str(target), exists=target.exists(), backup=f'{index}.bin')
            if row['exists']:
                atomic_copy(target, folder / row['backup'], 0o600)
                row.update(sha256=digest(folder / row['backup']), mode=target.stat().st_mode & 0o777)
            manifest['files'].append(row)
        self._write_json(folder / 'manifest.json', manifest)
        return folder

    @staticmethod
    def _write_json(path, value):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'data'
            source.write_text(json.dumps(value, ensure_ascii=False, indent=2))
            atomic_copy(source, path, 0o600)

    def snapshot(self):
        with self.locked():
            return self._snapshot()

    def _validate_snapshot(self, folder):
        folder = Path(folder)
        if folder.is_symlink() or folder.resolve().parent != self.backups.resolve():
            raise ValueError('Выберите снимок из локального каталога резервных копий.')
        manifest = json.loads((folder / 'manifest.json').read_text())
        if manifest.get('schema') != 1 or type(manifest.get('service_active')) is not bool:
            raise ValueError('Неизвестный формат снимка.')
        expected = [str(p) for p in [*self.targets, self.settings]]
        rows = manifest['files']
        if [r['target'] for r in rows] != expected:
            raise ValueError('Снимок относится к другой установке.')
        for index, row in enumerate(rows):
            if row.get('backup') != f'{index}.bin' or type(row.get('exists')) is not bool:
                raise ValueError('Повреждён список файлов снимка.')
            if row['exists']:
                source = folder / row['backup']
                if source.is_symlink() or digest(source) != row.get('sha256'):
                    raise ValueError('Контрольная сумма резервной копии не совпадает.')
                if type(row.get('mode')) is not int or not 0 <= row['mode'] <= 0o777:
                    raise ValueError('Недопустимые права доступа в снимке.')
        return manifest

    def _restore_files(self, folder, manifest):
        for row in manifest['files']:
            path = Path(row['target'])
            if row['exists']:
                atomic_copy(folder / row['backup'], path, row['mode'])
            elif path.exists() or path.is_symlink():
                path.unlink()

    def _resume(self, active):
        if active:
            self.service.start()
            self.service.wait_healthy()

    def restore(self, folder):
        with self.locked():
            folder = Path(folder)
            manifest = self._validate_snapshot(folder)
            recovering = self.pending.exists()
            if recovering and Path(json.loads(self.pending.read_text())['snapshot']).resolve() != folder.resolve():
                raise ValueError('Сначала восстановите незавершённую операцию командой recover.')
            self._check()
            # Preserve the current files too, so a manual restore can be undone.
            before = self._snapshot()
            if not recovering:
                self._write_json(self.pending, {'snapshot': str(before)})
            self.service.stop()
            try:
                if self.busy():
                    raise ValueError('Во время операции запустилась IDE или CLI.')
                self._restore_files(folder, manifest)
                self._resume(manifest['service_active'])
            except Exception:
                self.service.stop()
                self._restore_files(before, self._validate_snapshot(before))
                self._resume(json.loads((before / 'manifest.json').read_text())['service_active'])
                if not recovering:
                    self.pending.unlink()
                raise
            self.pending.unlink()
            return before

    def update(self, archive, accept_risk=False, expected_sha256=None):
        # Freeze validated candidate bytes before stopping any service.
        info, data = candidate(archive)
        if expected_sha256 and info['archive_sha256'].lower() != expected_sha256.lower():
            raise ValueError('Контрольная сумма архива не совпадает с ожидаемой.')
        if not info['compatible'] and not accept_risk:
            raise ValueError('Совместимость не подтверждена или будут потеряны исправления. Проверьте отчёт.')
        with self.locked():
            if self.pending.exists():
                raise ValueError('Есть незавершённая операция. Сначала выполните recover.')
            self._check()
            folder = self._snapshot()
            manifest = self._validate_snapshot(folder)
            self._write_json(self.pending, {'snapshot': str(folder)})
            self.service.stop()
            try:
                if self.busy():
                    raise ValueError('Во время операции запустилась IDE или CLI.')
                with tempfile.TemporaryDirectory() as tmp:
                    stage = Path(tmp) / 'binary'
                    stage.write_bytes(data)
                    for target in self.targets:
                        atomic_copy(stage, target, 0o755)
                self._resume(manifest['service_active'])
            except Exception as update_error:
                try:
                    self.service.stop()
                    self._restore_files(folder, manifest)
                    self._resume(manifest['service_active'])
                except Exception as restore_error:
                    raise RuntimeError(
                        f'Обновление не завершено. Требуется recover. Ошибка отката — {restore_error}'
                    ) from update_error
                self.pending.unlink()
                raise RuntimeError(f'{update_error} Предыдущая сборка восстановлена.') from update_error
            self.pending.unlink()
            return folder

    def recover(self):
        if not self.pending.exists():
            raise ValueError('Незавершённых операций нет.')
        return self.restore(Path(json.loads(self.pending.read_text())['snapshot']))

    def diagnose(self):
        hashes = []
        for path in self.targets:
            try:
                hashes.append(digest(path))
            except OSError:
                hashes.append(None)
        try:
            settings = json.loads(self.settings.read_text())
            valid_settings = isinstance(settings, dict)
            dns_enabled = settings.get('dns') is True if valid_settings else None
        except (OSError, ValueError):
            dns_enabled, valid_settings = None, False
        active = self.service.active()
        _, pid = command(['systemctl', '--user', 'show', UNIT, '-p', 'MainPID', '--value'])
        _, servers = command(['resolvectl', 'dns', 'ag-dns0'])
        _, domains = command(['resolvectl', 'domain', 'ag-dns0'])
        routes = []
        try:
            gate = json.loads((self.settings.parent / 'gate.json').read_text())
            for row in gate.get('routes', []):
                label = row.get('label', '')
                if label not in ('прокси из группы', 'свой прокси', 'встроенный выход', 'напрямую', 'через ваш VPN'):
                    label = 'Другой маршрут'
                routes.append({'label': label, 'usable': row.get('usable') is True})
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        return dict(proxy_active=active, proxy_listening=pid.isdigit() and listening(int(pid)),
                    binary_copies_match=bool(hashes) and None not in hashes and len(set(hashes)) == 1,
                    installed=compatibility(hashes[0]), settings_readable=valid_settings,
                    dns_enabled=dns_enabled, dns_rule_present='10.99.0.1:5335' in servers,
                    dns_domains_present=all('~' + host in domains.split() for host in (
                        'cloudcode-pa.googleapis.com', 'daily-cloudcode-pa.googleapis.com', 'aicode.googleapis.com')),
                    routes=routes,
                    hub_last_launch=doctor.last_launch(self.home / '.config/Antigravity IDE/logs'),
                    ide_or_cli_running=self.busy(), pending_recovery=self.pending.exists())


def report_text(report):
    yn = lambda value: 'да' if value else 'нет'
    lines = ['Локальная диагностика AI Unlocker', '',
             'Сборка — ' + report['installed']['version'],
             'Копии бинарника — ' + ('совпадают' if report['binary_copies_match'] else 'различаются или отсутствуют'),
             'Служба прокси активна — ' + yn(report['proxy_active']),
             'Служба слушает собственный порт 53129 — ' + yn(report['proxy_listening']),
             'Настройки читаются — ' + yn(report['settings_readable']),
             'DNS включён в настройках — ' + ('неизвестно' if report['dns_enabled'] is None else yn(report['dns_enabled'])),
             'DNS-сервер ag-dns0 настроен — ' + yn(report['dns_rule_present']),
             'Три домена DNS настроены — ' + yn(report['dns_domains_present']),
             'Последний запуск хаба в журнале — ' + {
                 'ready': 'был готов', 'conflict': 'конфликт --no-server и --hub',
                 'unknown': 'недостаточно данных'}[report['hub_last_launch']],
             'IDE или CLI запущены — ' + yn(report['ide_or_cli_running']),
             'Требуется восстановление — ' + yn(report['pending_recovery'])]
    if not report['proxy_active']:
        lines += ['', 'Для запуска прокси — systemctl --user start ag-unlocker-proxy.service']
    if not report['binary_copies_match']:
        lines += ['Копии различаются. Проверьте сохранённые снимки перед обновлением.']
    if report['dns_enabled'] and not (report['dns_rule_present'] and report['dns_domains_present']):
        lines += ['DNS включён, но правила неполные. Проверьте resolvectl status ag-dns0 и журнал службы.']
    if report['pending_recovery']:
        lines += ['В меню доступно восстановление прерванного обновления.']
    lines += ['', 'Маршруты из последнего сохранённого gate.json']
    lines += [f"{row['label']} — {'доступен' if row['usable'] else 'недоступен'}" for row in report['routes']] or ['Нет сохранённых сведений.']
    lines += ['', 'Это проверка локального состояния. Доступ к внешнему серверу и работа запроса в IDE требуют отдельной проверки.']
    return '\n'.join(lines)


def compatibility_text(info):
    labels = {'linux_dns': 'DNS Linux', 'hub_launch': 'Запуск IDE-хаба', 'native_cli': 'Обработка обёртки agy'}
    states = {'present': 'присутствует', 'missing': 'отсутствует', 'at_risk': 'есть риск конфликта', 'unknown': 'не проверено'}
    lines = ['Сборка — ' + info['version']]
    lines += [labels[key] + ' — ' + states[value] for key, value in info['features'].items()]
    lines += ['', 'Совместимость с нашими исправлениями — ' + ('подтверждена' if info['compatible'] else 'не подтверждена'),
              'SHA-256 архива — ' + info['archive_sha256'], 'SHA-256 бинарника — ' + info['binary_sha256'],
              'Исполняемый файл из архива не запускался. Изменённая сборка получит статус «не проверено».']
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    diag = commands.add_parser('diagnose')
    diag.add_argument('--json', action='store_true')
    check = commands.add_parser('compatibility')
    check.add_argument('archive', type=Path)
    check.add_argument('--json', action='store_true')
    commands.add_parser('snapshot')
    commands.add_parser('backups')
    commands.add_parser('recover')
    restore = commands.add_parser('restore')
    restore.add_argument('snapshot', type=Path)
    update = commands.add_parser('update')
    update.add_argument('archive', type=Path)
    update.add_argument('--sha256')
    update.add_argument('--accept-compatibility-risk', action='store_true')
    args = parser.parse_args(argv)
    app = Installation()
    try:
        if args.action == 'diagnose':
            result = app.diagnose()
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else report_text(result))
        elif args.action == 'compatibility':
            info = candidate(args.archive)[0]
            print(json.dumps(info, ensure_ascii=False, indent=2) if args.json else compatibility_text(info))
        elif args.action == 'backups':
            print('\n'.join(str(p) for p in sorted(app.backups.glob('*')) if (p / 'manifest.json').exists()) or 'Снимков нет.')
        elif args.action == 'snapshot':
            print(app.snapshot())
        elif args.action == 'restore':
            print('Восстановлено. Снимок перед восстановлением —', app.restore(args.snapshot))
        elif args.action == 'recover':
            print('Восстановлено. Снимок перед восстановлением —', app.recover())
        elif args.action == 'update':
            print('Обновлено. Резервная копия —', app.update(args.archive, args.accept_compatibility_risk, args.sha256))
        return 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, tarfile.TarError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
