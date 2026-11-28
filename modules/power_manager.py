import os
import subprocess

from modules.config import POWER_DELAY_SECONDS

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Коды ответа команды shutdown
ERROR_SHUTDOWN_IN_PROGRESS = 1115
ERROR_NO_SHUTDOWN_IN_PROGRESS = 1116
ERROR_SHUTDOWN_IS_SCHEDULED = 1190


def seconds_text(count):
    """Правильное окончание: 1 секунду, 2 секунды, 15 секунд."""

    if count % 100 in (11, 12, 13, 14):
        word = "секунд"
    elif count % 10 == 1:
        word = "секунду"
    elif count % 10 in (2, 3, 4):
        word = "секунды"
    else:
        word = "секунд"

    return f"{count} {word}"


def run_shutdown(arguments):
    return subprocess.run(
        ["shutdown", *arguments],
        capture_output=True,
        timeout=10,
        creationflags=CREATE_NO_WINDOW
    )


def schedule_power_action(flag, done_text):
    """Запускает shutdown с задержкой POWER_DELAY_SECONDS."""

    if os.name != "nt":
        return "Эта функция работает только в Windows."

    delay = int(POWER_DELAY_SECONDS)

    try:
        result = run_shutdown([flag, "/t", str(delay)])

    except Exception as error:
        return f"Ошибка выполнения команды: {error}"

    if result.returncode == 0:
        return (
            f"{done_text} через {seconds_text(delay)}. "
            "Чтобы отменить, скажите: отмени выключение."
        )

    if result.returncode in (
        ERROR_SHUTDOWN_IN_PROGRESS,
        ERROR_SHUTDOWN_IS_SCHEDULED
    ):
        return (
            "Выключение или перезагрузка уже запланированы. "
            "Скажите: отмени выключение, чтобы отменить."
        )

    return f"Не удалось выполнить команду (код {result.returncode})."


def lock_pc():
    try:
        if os.name != "nt":
            return "Эта функция работает только в Windows."

        subprocess.Popen(
            ["rundll32.exe", "user32.dll,LockWorkStation"],
            creationflags=CREATE_NO_WINDOW
        )
        return "Компьютер заблокирован."
    except Exception as error:
        return f"Ошибка блокировки: {error}"


def sleep_pc():
    try:
        if os.name != "nt":
            return "Эта функция работает только в Windows."

        subprocess.Popen(
            ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
            creationflags=CREATE_NO_WINDOW
        )
        return "Отправлена команда перехода в спящий режим."
    except Exception as error:
        return f"Ошибка перехода в спящий режим: {error}"


def shutdown_pc():
    return schedule_power_action("/s", "Компьютер выключится")


def restart_pc():
    return schedule_power_action("/r", "Компьютер перезагрузится")


def cancel_shutdown():
    """Отменяет запланированное выключение или перезагрузку."""

    if os.name != "nt":
        return "Эта функция работает только в Windows."

    try:
        result = run_shutdown(["/a"])

    except Exception as error:
        return f"Ошибка отмены: {error}"

    if result.returncode == 0:
        return "Выключение отменено."

    if result.returncode == ERROR_NO_SHUTDOWN_IN_PROGRESS:
        return "Сейчас нет запланированного выключения."

    return f"Не удалось отменить выключение (код {result.returncode})."
