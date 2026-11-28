# -*- coding: utf-8 -*-
"""Скриншот всех экранов. Файл сохраняется на рабочий стол.
Нужна библиотека Pillow:  pip install pillow
"""

from datetime import datetime
from pathlib import Path


def desktop_dir():
    """Рабочий стол (в том числе перенесённый в OneDrive)."""

    home = Path.home()

    candidates = [home / "Desktop"]

    try:
        for onedrive in home.glob("OneDrive*"):
            candidates.append(onedrive / "Desktop")
            candidates.append(onedrive / "Рабочий стол")
    except OSError:
        pass

    for path in candidates:
        if path.is_dir():
            return path

    return home


def take_screenshot():
    try:
        from PIL import ImageGrab
    except ImportError:
        return {
            "success": False,
            "response": (
                "Для скриншотов нужна библиотека Pillow. "
                "Установите: pip install pillow."
            )
        }

    try:
        image = ImageGrab.grab(all_screens=True)

        name = datetime.now().strftime("Скриншот_%Y-%m-%d_%H-%M-%S.png")
        path = desktop_dir() / name

        image.save(path)

        return {
            "success": True,
            "response": f"Скриншот сохранён на рабочем столе: {name}."
        }

    except Exception as error:
        return {
            "success": False,
            "response": f"Не удалось сделать скриншот: {error}"
        }
