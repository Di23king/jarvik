# -*- coding: utf-8 -*-
"""
Дополнительные команды:
- поиск в интернете («найди в гугле / яндексе / интернете ...»);
- поиск папок («найди папку ...»).
"""

import os
import time

import webbrowser

from collections import deque
from pathlib import Path
from urllib.parse import quote_plus


# ключ поисковика: (как сказать «в ...», начало адреса поиска)
SEARCH_ENGINES = {
    "google": ("в Google", "https://www.google.com/search?q="),
    "yandex": ("в Яндексе", "https://yandex.ru/search/?text="),
}

# слово из команды -> поисковик (интернет по умолчанию — Google)
ENGINE_WORDS = {
    "гугле": "google",
    "гугл": "google",
    "google": "google",
    "яндексе": "yandex",
    "яндекс": "yandex",
    "yandex": "yandex",
    "интернете": "google",
    "интернет": "google",
    "сети": "google",
}


def parse_search_request(argument):
    """Из «гугле кошки» получает ("google", "кошки")."""

    text = (argument or "").strip().strip(" .,!?;:")
    parts = text.split(None, 1)

    if parts and parts[0].lower() in ENGINE_WORDS:
        engine = ENGINE_WORDS[parts[0].lower()]
        query = parts[1].strip() if len(parts) > 1 else ""
        return engine, query

    return "google", text


def web_search(argument):
    """Открывает поиск в браузере по умолчанию."""

    engine, query = parse_search_request(argument)

    if not query:
        return {
            "success": False,
            "response": (
                "Что именно искать? Например: "
                "найди в гугле погоду на завтра."
            )
        }

    where, base_url = SEARCH_ENGINES[engine]

    url = base_url + quote_plus(query)

    try:
        opened = webbrowser.open(url)

    except Exception as error:
        return {
            "success": False,
            "response": f"Не удалось открыть браузер: {error}"
        }

    if not opened:
        return {
            "success": False,
            "response": "Не удалось открыть браузер по умолчанию."
        }

    return {
        "success": True,
        "response": f"Ищу {where}: {query}."
    }


# ---------------------------------------------------------------
# ПОИСК ПАПОК
# ---------------------------------------------------------------

SEARCH_TIME_LIMIT = 10.0
MAX_FOLDER_RESULTS = 20

# Служебные папки, в которые заходить не нужно
SKIP_NAMES = {
    "$recycle.bin",
    "system volume information",
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "appdata",
    "node_modules",
    "__pycache__",
}


def normalize_name(text):
    return str(text).lower().replace("ё", "е")


def get_search_roots():
    """Где искать: (папка, максимальная глубина)."""

    roots = []
    seen = set()

    def add(path, depth):
        key = os.path.normcase(str(path))

        if key not in seen and path.is_dir():
            seen.add(key)
            roots.append((path, depth))

    home = Path.home()

    standard = ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music")

    for name in standard:
        add(home / name, 5)

    # Если «Документы» и «Рабочий стол» перенесены в OneDrive
    try:
        for onedrive in home.glob("OneDrive*"):
            for name in standard:
                add(onedrive / name, 5)
    except OSError:
        pass

    # Остальные диски (D:, E: ...): только верхние уровни
    for letter in "DEFGH":
        try:
            add(Path(f"{letter}:\\"), 3)
        except OSError:
            pass

    return roots


def find_folders(query, max_results=MAX_FOLDER_RESULTS, time_limit=SEARCH_TIME_LIMIT):
    """
    Ищет папки, в названии которых есть все слова запроса.
    Возвращает (список путей, True если поиск остановлен по времени).
    """

    words = [word for word in normalize_name(query).split() if word]

    if not words:
        return [], False

    deadline = time.monotonic() + time_limit

    found = []
    seen = set()
    timed_out = False

    for root, max_depth in get_search_roots():

        queue = deque([(root, 0)])

        while queue:

            if time.monotonic() > deadline:
                timed_out = True
                break

            current, depth = queue.popleft()

            try:
                entries = list(os.scandir(current))
            except OSError:
                continue

            for entry in entries:

                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue

                name = normalize_name(entry.name)

                if name in SKIP_NAMES or entry.name.startswith("."):
                    continue

                if all(word in name for word in words):

                    key = os.path.normcase(entry.path)

                    if key not in seen:
                        seen.add(key)
                        found.append((depth, entry.path))

                if depth + 1 < max_depth:
                    queue.append((Path(entry.path), depth + 1))

            if len(found) >= max_results:
                break

        if timed_out or len(found) >= max_results:
            break

    # Сначала те, что ближе к корню, затем с коротким путём
    found.sort(key=lambda item: (item[0], len(item[1])))

    return [path for depth, path in found], timed_out


def search_folders(argument):
    """Ищет папку и открывает первую найденную в Проводнике."""

    query = (argument or "").strip(" .,!?;:")

    if not query:
        return {
            "success": False,
            "response": "Какую папку искать? Например: найди папку игры."
        }

    found, timed_out = find_folders(query)

    if not found:

        text = f"Не нашёл папку «{query}»."

        if timed_out:
            text += " Поиск остановлен по времени."

        return {"success": False, "response": text}

    first = found[0]

    try:
        os.startfile(first)

    except (OSError, AttributeError) as error:
        return {
            "success": False,
            "response": f"Нашёл папку, но не смог открыть: {error}"
        }

    text = f"Нашёл папок: {len(found)}. Открываю: {first}."

    others = found[1:4]

    if others:
        text += " Ещё: " + "; ".join(others) + "."

    return {"success": True, "response": text}
