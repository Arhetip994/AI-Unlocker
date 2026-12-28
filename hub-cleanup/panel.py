"""Native Zenity panel for the standalone Linux maintenance tools."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import manager

TITLE = 'AI Unlocker — обслуживание Linux'


def dialog(*args):
    result = subprocess.run(['zenity', '--title=' + TITLE, *map(str, args)],
                            text=True, capture_output=True)
    return result.stdout.strip() if result.returncode == 0 else None


def show(text):
    fd, name = tempfile.mkstemp(prefix='agu-report-', suffix='.txt')
    try:
        with os.fdopen(fd, 'w') as file:
            file.write(text)
        dialog('--text-info', '--filename=' + name, '--width=920', '--height=620', '--no-markup')
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def progress(text):
    child = subprocess.Popen(['zenity', '--title=' + TITLE, '--progress', '--pulsate',
                              '--auto-close', '--no-cancel', '--text=' + text],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             text=True)
    try:
        yield
    finally:
        try:
            child.communicate('100\n', timeout=3)
        except (BrokenPipeError, subprocess.TimeoutExpired):
            child.terminate()
            child.wait(timeout=3)


def confirm(text):
    return dialog('--question', '--no-markup', '--width=650', '--text=' + text,
                  '--ok-label=Продолжить', '--cancel-label=Отмена') is not None


def choose_archive():
    selected = dialog('--file-selection', '--file-filter=Архивы | *.tar.gz *.tgz *.tar',
                      '--filename=' + str(Path.home()) + '/')
    return Path(selected) if selected else None


def menu():
    return dialog('--list', '--radiolist', '--width=900', '--height=480', '--hide-column=2',
                  '--print-column=2', '--column=', '--column=Код', '--column=Действие',
                  '--text=Диагностика, совместимость и резервные копии локальной установки',
                  'TRUE', 'diagnose', 'Проверить состояние установки',
                  'FALSE', 'compatibility', 'Проверить архив обновления',
                  'FALSE', 'snapshot', 'Создать резервную копию',
                  'FALSE', 'update', 'Установить обновление из архива',
                  'FALSE', 'restore', 'Вернуть предыдущую версию',
                  'FALSE', 'recover', 'Восстановить прерванное обновление')


def main():
    if not shutil.which('zenity'):
        print('Для графической панели установите zenity. Команды manager.py доступны в терминале.', file=sys.stderr)
        return 1
    app = manager.Installation()
    while action := menu():
        try:
            if action == 'diagnose':
                with progress('Проверяем локальное состояние…'):
                    text = manager.report_text(app.diagnose())
                show(text)
            elif action in ('compatibility', 'update'):
                archive = choose_archive()
                if archive is None:
                    continue
                with progress('Читаем и проверяем архив…'):
                    info, _ = manager.candidate(archive)
                show(manager.compatibility_text(info))
                if action == 'update':
                    risk = not info['compatible']
                    warning = ('Есть риск потери DNS-исправлений и работоспособности хаба. ' if risk else '')
                    if not confirm(warning + 'Закройте IDE и CLI. Будет сохранена резервная копия бинарников и настроек, '
                                   'затем перезапущена служба прокси. Продолжить установку?'):
                        continue
                    with progress('Сохраняем копию, обновляем и проверяем запуск…'):
                        snapshot = app.update(archive, accept_risk=risk, expected_sha256=info['archive_sha256'])
                    show('Установка завершена.\n\nРезервная копия\n' + str(snapshot) +
                         '\n\nПроверен запуск прокси, если он работал до обновления. '
                         'Откройте IDE и проверьте запрос. Полная работа IDE этой проверкой не подтверждается.')
            elif action == 'snapshot':
                with progress('Сохраняем локальную резервную копию…'):
                    snapshot = app.snapshot()
                show('Резервная копия создана\n' + str(snapshot) +
                     '\n\nВ ней находятся приватные настройки и бинарники. Храните её локально.')
            elif action == 'restore':
                folders = sorted(p for p in app.backups.glob('*') if (p / 'manifest.json').is_file())
                if not folders:
                    show('Резервных копий пока нет.')
                    continue
                choice = dialog('--list', '--width=650', '--height=400', '--column=Снимок',
                                '--text=Выберите снимок. Время указано в UTC.', *[p.name for p in reversed(folders)])
                if not choice or choice not in [p.name for p in folders]:
                    continue
                if confirm('Будут восстановлены бинарники и настройки из снимка. Закройте IDE и CLI. Продолжить?'):
                    with progress('Восстанавливаем файлы и проверяем прокси…'):
                        before = app.restore(app.backups / choice)
                    show('Предыдущая версия восстановлена. Состояние перед восстановлением сохранено\n' + str(before))
            elif action == 'recover':
                if confirm('Будут восстановлены файлы, сохранённые перед прерванной операцией. Продолжить?'):
                    with progress('Восстанавливаем прерванную операцию…'):
                        app.recover()
                    show('Восстановление завершено.')
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, manager.tarfile.TarError) as error:
            show(str(error) + '\n\nПри незавершённой операции используйте пункт восстановления. Подробности доступны в диагностике.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
