# -*- coding: utf-8 -*-
"""
Системные действия:
- закрытие программ («закрой хром»);
- громкость на нужное число («громкость на пятьдесят», «громче на десять»);
- автозапуск вместе с Windows.
Всё выполняется в фоновом потоке, поэтому может занимать пару секунд.
"""

import re
import time
import subprocess

import psutil

from modules.config import CREATE_NO_WINDOW


# ---------------------------------------------------------------
# ЗАКРЫТИЕ ПРОГРАММ
# ---------------------------------------------------------------

# Закрываются только программы из этого списка. Так JARVIS не сможет
# случайно закрыть что-то системное (и самого себя).
# слово из команды -> (как назвать в ответе, имена процессов)
APP_PROCESSES = {
    "хром": ("Chrome", ["chrome.exe"]),
    "гугл хром": ("Chrome", ["chrome.exe"]),
    "chrome": ("Chrome", ["chrome.exe"]),
    "браузер": ("браузер", ["chrome.exe", "msedge.exe", "firefox.exe",
                          "browser.exe", "opera.exe"]),
    "эдж": ("Edge", ["msedge.exe"]),
    "edge": ("Edge", ["msedge.exe"]),
    "фаерфокс": ("Firefox", ["firefox.exe"]),
    "файрфокс": ("Firefox", ["firefox.exe"]),
    "firefox": ("Firefox", ["firefox.exe"]),
    "яндекс": ("Яндекс Браузер", ["browser.exe"]),
    "яндекс браузер": ("Яндекс Браузер", ["browser.exe"]),
    "опера": ("Opera", ["opera.exe"]),
    "opera": ("Opera", ["opera.exe"]),
    "калькулятор": (
        "Калькулятор",
        ["CalculatorApp.exe", "Calculator.exe", "calc.exe", "win32calc.exe"]
    ),
    "блокнот": ("Блокнот", ["notepad.exe"]),
    "notepad": ("Блокнот", ["notepad.exe"]),
    "пейнт": ("Paint", ["mspaint.exe"]),
    "paint": ("Paint", ["mspaint.exe"]),
    "дискорд": ("Discord", ["Discord.exe"]),
    "discord": ("Discord", ["Discord.exe"]),
    "телеграм": ("Telegram", ["Telegram.exe"]),
    "телеграмм": ("Telegram", ["Telegram.exe"]),
    "telegram": ("Telegram", ["Telegram.exe"]),
    "стим": ("Steam", ["steam.exe"]),
    "steam": ("Steam", ["steam.exe"]),
    "спотифай": ("Spotify", ["Spotify.exe"]),
    "spotify": ("Spotify", ["Spotify.exe"]),
    "ворд": ("Word", ["WINWORD.EXE"]),
    "word": ("Word", ["WINWORD.EXE"]),
    "эксель": ("Excel", ["EXCEL.EXE"]),
    "excel": ("Excel", ["EXCEL.EXE"]),
    "повер поинт": ("PowerPoint", ["POWERPNT.EXE"]),
    "powerpoint": ("PowerPoint", ["POWERPNT.EXE"]),
    "вс код": ("VS Code", ["Code.exe"]),
    "vs code": ("VS Code", ["Code.exe"]),
    "ватсап": ("WhatsApp", ["WhatsApp.exe"]),
    "whatsapp": ("WhatsApp", ["WhatsApp.exe"]),
    "диспетчер задач": ("Диспетчер задач", ["Taskmgr.exe"]),
}

# Слова, которые можно отбросить: «закрой программу калькулятор»
FILLER_WORDS = {"программу", "приложение", "окно", "пожалуйста", "мне"}


def normalize_app_name(text):
    text = str(text).lower().replace("ё", "е").strip(" .,!?")
    words = [w for w in text.split() if w not in FILLER_WORDS]
    return " ".join(words)


def close_app(argument):
    """Вежливо просит программу закрыться (как кнопка «крестик»)."""

    name = normalize_app_name(argument)

    if not name:
        return {
            "success": False,
            "response": "Какую программу закрыть? Например: закрой хром."
        }

    if name in ("проводник", "explorer"):
        return {
            "success": False,
            "response": (
                "Проводник я закрывать не буду: "
                "вместе с ним пропадёт панель задач."
            )
        }

    if name not in APP_PROCESSES:
        known = ", ".join(sorted({
            title for title, _ in APP_PROCESSES.values()
        }))
        return {
            "success": False,
            "response": (
                "Я не знаю такую программу. Могу закрыть: " + known + "."
            )
        }

    title, process_names = APP_PROCESSES[name]

    wanted = {item.lower() for item in process_names}
    running = set()

    for process in psutil.process_iter(["name"]):

        try:
            process_name = (process.info.get("name") or "").lower()
        except Exception:
            continue

        if process_name in wanted:
            running.add(process_name)

    if not running:
        return {
            "success": False,
            "response": f"{title} сейчас не запущен."
        }

    # taskkill без /F: программа получает обычную просьбу закрыться
    # и может спросить, сохранить ли несохранённое.
    for process_name in sorted(running):
        subprocess.run(
            ["taskkill", "/IM", process_name],
            capture_output=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW
        )

    return {"success": True, "response": f"Закрываю {title}."}


# ---------------------------------------------------------------
# ГРОМКОСТЬ
# ---------------------------------------------------------------

VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
KEYEVENTF_KEYUP = 0x0002

# Одно нажатие клавиши громкости в Windows меняет её на 2 процента.
PERCENT_PER_PRESS = 2

# Если сказано просто «громче» без числа.
DEFAULT_STEP = 10

NUMBER_WORDS = {
    "ноль": 0, "один": 1, "одна": 1, "одну": 1, "два": 2, "две": 2,
    "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7,
    "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11,
    "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
    "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17,
    "восемнадцать": 18, "девятнадцать": 19, "двадцать": 20,
    "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
    "семьдесят": 70, "восемьдесят": 80, "девяносто": 90, "сто": 100,
}

UP_WORDS = ("громче", "увеличь", "прибавь", "повысь")
DOWN_WORDS = ("тише", "уменьши", "убавь", "понизь")


def parse_level(text):
    """Число из фразы: «50», «пятьдесят», «двадцать пять», «половина»."""

    text = str(text).lower().replace("ё", "е")

    if re.search(r"максимум|полност|на всю", text):
        return 100

    if "минимум" in text:
        return 0

    if "половин" in text:
        return 50

    digits = re.search(r"\d+", text)

    if digits:
        return int(digits.group())

    total = None

    for word in re.findall(r"[а-я]+", text):

        if word in NUMBER_WORDS:
            total = (total or 0) + NUMBER_WORDS[word]

    return total


def press_volume_key(key, count, delay=0.012):
    import ctypes

    user32 = ctypes.windll.user32

    for _ in range(count):
        user32.keybd_event(key, 0, 0, 0)
        time.sleep(delay)
        user32.keybd_event(key, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(delay)


def volume_command(text):
    """«Громкость на 50», «громче на десять», «тише на 20»."""

    text = str(text).lower().replace("ё", "е")

    level = parse_level(text)

    is_change = any(w in text for w in UP_WORDS + DOWN_WORDS)

    if level is None and is_change:
        level = DEFAULT_STEP

    if level is None:
        return {
            "success": False,
            "response": (
                "Не понял, на сколько. Скажите, например: "
                "громкость на пятьдесят."
            )
        }

    level = max(0, min(100, level))

    try:
        if any(word in text for word in UP_WORDS):

            press_volume_key(
                VK_VOLUME_UP,
                max(1, round(level / PERCENT_PER_PRESS))
            )

            return {
                "success": True,
                "response": f"Сделал громче примерно на {level} процентов."
            }

        if any(word in text for word in DOWN_WORDS):

            press_volume_key(
                VK_VOLUME_DOWN,
                max(1, round(level / PERCENT_PER_PRESS))
            )

            return {
                "success": True,
                "response": f"Сделал тише примерно на {level} процентов."
            }

        # Точный уровень: сначала до нуля, затем вверх до нужного.
        press_volume_key(VK_VOLUME_DOWN, 50)

        presses = round(level / PERCENT_PER_PRESS)

        if presses:
            press_volume_key(VK_VOLUME_UP, presses)

        return {
            "success": True,
            "response": f"Поставил громкость примерно на {level} процентов."
        }

    except Exception as error:
        return {
            "success": False,
            "response": f"Не удалось изменить громкость: {error}"
        }


# ---------------------------------------------------------------
# АВТОЗАПУСК
# ---------------------------------------------------------------

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "JARVIS"


def build_autostart_command(script_path, hidden):
    """Команда запуска: pythonw.exe не открывает чёрное окно консоли."""

    import sys
    from pathlib import Path

    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")
    runner = windowless if windowless.exists() else exe

    if getattr(sys, "frozen", False):
        # Собрано в exe (PyInstaller): запускаем сам exe.
        command = f'"{sys.executable}"'
    else:
        command = f'"{runner}" "{script_path}"'

    if hidden:
        command += " --tray"

    return command


def is_autostart_enabled():
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY
        ) as key:
            winreg.QueryValueEx(key, RUN_VALUE)

        return True

    except Exception:
        return False


def set_autostart(enabled, hidden, script_path):
    """Включает или выключает автозапуск. Возвращает True при успехе."""

    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
            0,
            winreg.KEY_SET_VALUE
        ) as key:

            if enabled:
                winreg.SetValueEx(
                    key,
                    RUN_VALUE,
                    0,
                    winreg.REG_SZ,
                    build_autostart_command(script_path, hidden)
                )

            else:
                try:
                    winreg.DeleteValue(key, RUN_VALUE)
                except FileNotFoundError:
                    pass

        return True

    except Exception:
        return False
