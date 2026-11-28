import os
import re
import sys
import uuid
import math
import html
import shutil
import time
import wave
import threading
import tempfile
import subprocess
import traceback
import winsound

from pathlib import Path

from datetime import datetime
from string import Template

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QRectF, QSettings, QEvent
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPen,
    QRadialGradient,
    QFont,
    QFontMetrics,
    QKeySequence,
    QShortcut
)
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QFrame,
    QScrollArea,
    QMenu,
    QDialog,
    QTabWidget,
    QInputDialog,
    QMessageBox,
    QButtonGroup
)

import psutil

from modules.config import (
    SYSTEM_PROMPT,
    CREATE_NO_WINDOW,
    AI_HISTORY_MESSAGES
)
from modules.database import (
    DatabaseWorker,
    db_startup,
    db_create_chat,
    db_save_message,
    db_load_messages,
    db_delete_chat,
    db_add_fact,
    db_update_fact,
    db_delete_fact,
    db_clear_facts,
    make_chat_title,
    now_iso
)

from modules.memory import (
    parse_memory_command,
    find_facts_to_forget,
    guess_category,
    format_name,
    NAME_PREFIX
)

from modules.ai_client import send_message

try:
    from modules.ai_client import warm_up
except ImportError:
    # Старый ai_client.py без прогрева модели.
    def warm_up():
        return True

from modules.speech_recognition import SpeechWorker
from modules.speech_synthesis import synthesize_speech, play_audio
from modules.command_executor import execute_command, confirm_command
from modules.media_control import execute_media_command
from modules.task_manager import recognize_command, is_command
from modules.extra_commands import web_search, search_folders
from modules.power_manager import cancel_shutdown
from modules.help_text import get_help_text, HELP_VOICE
from modules.text_processing import (
    prepare_ai_response,
    prepare_voice_response
)


DEFAULT_CHAT_TITLE = "Новый чат"

# Сколько записей памяти попадает в системный промпт
MAX_PROMPT_FACTS = 30

# Слова-«мусор», которые распознавание речи часто вставляет в начало и конец
# фразы. Из них название чата не строится.
VOICE_FILLER_WORDS = {
    "ну", "эм", "эмм", "ээ", "эх", "ах", "ох", "ага", "угу", "вот", "так",
    "типа", "короче", "слушай", "ладно", "значит", "скип", "это", "да",
    "нет", "еще", "уж", "же", "ли", "бы", "там", "тут", "давай", "давайте",
    "пожалуйста", "джарвис"
}

TITLE_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9\-]*")


def is_junk_word(word):
    """Слово короче 3 символов, междометие или набор одинаковых букв."""

    normal = word.lower().replace("ё", "е")

    return (
        len(normal) < 3
        or normal in VOICE_FILLER_WORDS
        or len(set(normal)) < 2
    )


def clean_voice_title_source(text):
    """
    Очищает голосовую фразу для названия чата.
    Возвращает None, если из неё нельзя составить внятное название.
    """

    words = TITLE_WORD_RE.findall(text or "")

    while words and is_junk_word(words[0]):
        words.pop(0)

    while words and is_junk_word(words[-1]):
        words.pop()

    if not words:
        return None

    # Одно короткое слово («скип», «стоп») названием не считаем.
    if len(words) < 2 and len(words[0]) < 5:
        return None

    return " ".join(words)


def choose_chat_title(text, from_voice=False):
    """Название чата из первой фразы. None — пока не называть."""

    if not from_voice:
        return make_chat_title(text)

    source = clean_voice_title_source(text)

    return make_chat_title(source) if source else None


def ask_text(parent, title, label, value="", ok_text="Сохранить"):
    """Окно ввода текста с русскими кнопками. None — пользователь отменил."""

    dialog = QInputDialog(parent)
    dialog.setInputMode(QInputDialog.InputMode.TextInput)
    dialog.setWindowTitle(title)
    dialog.setLabelText(label)
    dialog.setTextValue(value)
    dialog.setOkButtonText(ok_text)
    dialog.setCancelButtonText("Отмена")
    dialog.resize(440, dialog.sizeHint().height())

    if not dialog.exec():
        return None

    return dialog.textValue().strip()


def confirm_dialog(parent, title, text, yes_text):
    """Окно подтверждения с русскими кнопками. По умолчанию — «Отмена»."""

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle(title)
    box.setText(text)

    yes_button = box.addButton(
        yes_text,
        QMessageBox.ButtonRole.DestructiveRole
    )
    cancel_button = box.addButton(
        "Отмена",
        QMessageBox.ButtonRole.RejectRole
    )

    box.setDefaultButton(cancel_button)
    box.exec()

    return box.clickedButton() is yes_button


def stop_audio():
    """Мгновенно останавливает играющий звук (winsound)."""

    try:
        winsound.PlaySound(None, winsound.SND_PURGE)
    except Exception:
        pass

    # Запасной вариант: на новых версиях Windows SND_PURGE может
    # ничего не делать, а так звук останавливается наверняка.
    try:
        winsound.PlaySound(None, 0)
    except Exception:
        pass

COLUMN_MAX_WIDTH = 780

# Быстрые команды на пустом экране: (подпись, команда)
SUGGESTIONS = [
    ("🧮  Калькулятор", "открой калькулятор"),
    ("💻  О системе", "информация о системе"),
    ("📊  Процессы", "список процессов"),
    ("🌐  Браузер", "открой браузер"),
]


# =====================================================================
# ФОНОВЫЕ ПОТОКИ
# =====================================================================

class AIWorker(QThread):
    finished_response = Signal(dict)

    def __init__(self, messages, system_prompt=None):
        super().__init__()
        self.messages = messages
        self.system_prompt = system_prompt or SYSTEM_PROMPT

    def run(self):
        try:
            result = send_message(
                self.messages,
                self.system_prompt
            )
            self.finished_response.emit(result)

        except Exception as error:
            self.finished_response.emit({
                "success": False,
                "response": str(error)
            })


class WarmupWorker(QThread):
    """Загружает модель в память при запуске, чтобы первый ответ был быстрым."""

    finished_warmup = Signal(bool)

    def run(self):
        try:
            self.finished_warmup.emit(bool(warm_up()))
        except Exception:
            self.finished_warmup.emit(False)


class SpeakWorker(QThread):
    """
    Озвучка в отдельном потоке: окно не зависает во время речи.
    Сначала синтез (Piper), затем проверка флага отмены, затем воспроизведение.
    cancel() прерывает речь в любой момент.
    """

    finished_speaking = Signal(dict)

    def __init__(self, text):
        super().__init__()
        self.text = text
        self._cancelled = threading.Event()

    def cancel(self):
        """Отменяет синтез и останавливает уже играющий звук."""

        self._cancelled.set()
        stop_audio()

    def play(self, wav_path):
        """
        Проигрывает файл и каждые 50 мс проверяет флаг отмены.
        Звук запускается асинхронно, поэтому остановить его можно сразу.
        """

        try:
            with wave.open(str(wav_path), "rb") as audio:
                duration = audio.getnframes() / float(audio.getframerate())

        except Exception:
            # Нестандартный файл: запасной вариант, без мгновенной отмены.
            return play_audio(wav_path)

        try:
            winsound.PlaySound(
                str(wav_path),
                winsound.SND_FILENAME | winsound.SND_ASYNC
            )

        except Exception:
            return False

        deadline = time.monotonic() + duration + 0.3

        while time.monotonic() < deadline:

            if self._cancelled.wait(0.05):
                stop_audio()
                break

        return True

    def run(self):
        # Свой временный файл: удаляем его всегда, даже при ошибке синтеза.
        wav_path = (
            Path(tempfile.gettempdir())
            / f"jarvis_speech_{uuid.uuid4().hex}.wav"
        )

        try:
            if self._cancelled.is_set():
                result = {"success": True, "cancelled": True}

            else:
                synth = synthesize_speech(self.text, wav_path)

                if not synth.get("success"):
                    result = synth

                elif self._cancelled.is_set():
                    result = {"success": True, "cancelled": True}

                elif self.play(wav_path):
                    result = {
                        "success": True,
                        "cancelled": self._cancelled.is_set()
                    }

                else:
                    result = {
                        "success": False,
                        "error": "Не удалось воспроизвести аудио"
                    }

        except Exception as error:
            result = {"success": False, "error": str(error)}

        finally:
            try:
                wav_path.unlink(missing_ok=True)
            except Exception:
                pass

        self.finished_speaking.emit(result)


class FolderSearchWorker(QThread):
    """Поиск папки на диске в фоне, чтобы окно не зависало."""

    finished_search = Signal(dict)

    def __init__(self, query):
        super().__init__()
        self.query = query

    def run(self):
        try:
            result = search_folders(self.query)

        except Exception as error:
            result = {
                "success": False,
                "response": f"Ошибка поиска папки: {error}"
            }

        self.finished_search.emit(result)


class StatsWorker(QThread):
    """Нагрузка CPU/RAM/GPU собирается вне интерфейсного потока."""

    updated = Signal(float, float, float)

    def __init__(self):
        super().__init__()
        self._running = True

    def stop(self):
        self._running = False

    def run(self):
        psutil.cpu_percent(interval=None)

        has_nvidia = shutil.which("nvidia-smi") is not None

        while self._running:
            try:
                cpu = psutil.cpu_percent(interval=None)
                ram = psutil.virtual_memory().percent
                gpu = -1.0

                if has_nvidia:
                    result = subprocess.run(
                        [
                            "nvidia-smi",
                            "--query-gpu=utilization.gpu",
                            "--format=csv,noheader,nounits"
                        ],
                        capture_output=True,
                        text=True,
                        timeout=2,
                        creationflags=CREATE_NO_WINDOW
                    )

                    if result.returncode == 0:
                        gpu = float(
                            result.stdout.strip().splitlines()[0]
                        )

                self.updated.emit(cpu, ram, gpu)

            except Exception:
                pass

            for _ in range(20):
                if not self._running:
                    return
                self.msleep(100)


# =====================================================================
# ТЕМЫ
# =====================================================================

THEMES = {
    # Тёмная: графитовая, спокойная
    "dark": {
        "bg": "#212121",
        "sidebar": "#171717",
        "text": "#ececec",
        "muted": "#9b9b9b",
        "border": "#2f2f2f",
        "hover": "#262626",
        "selected": "#2f2f2f",
        "bubble": "#2f2f2f",
        "input_bg": "#2a2a2a",
        "input_border": "#3a3a3a",
        "send_bg": "#ececec",
        "send_fg": "#171717",
        "send_hover": "#ffffff",
        "sel_bg": "#3b4a78",
        "ok": "#4cc9a0",
        "err": "#ff7b7b",
        "busy": "#f0b95a",
        "scroll": "#3a3a3a",
        "scroll_hover": "#4a4a4a",
        "menu_bg": "#2a2a2a",
        "bot_bg": "#2a2a2a",
        "bot_border": "#383838",
        "user_a": "#5b7cff",
        "user_b": "#8b5cf6",
        "user_text": "#ffffff",
        "bg_top": "#1a1b24"
    },

    # Светлая: тёплая бумажная
    "light": {
        "bg": "#faf9f5",
        "sidebar": "#f0eee6",
        "text": "#262522",
        "muted": "#7b786f",
        "border": "#e3e0d5",
        "hover": "#e8e5da",
        "selected": "#e0ddd0",
        "bubble": "#ece8dc",
        "input_bg": "#ffffff",
        "input_border": "#dad6c9",
        "send_bg": "#c96442",
        "send_fg": "#ffffff",
        "send_hover": "#b9573a",
        "sel_bg": "#f1cdbd",
        "ok": "#1f9d72",
        "err": "#d64545",
        "busy": "#b7791f",
        "scroll": "#d6d2c4",
        "scroll_hover": "#c4bfae",
        "menu_bg": "#ffffff",
        "bot_bg": "#ffffff",
        "bot_border": "#e3e0d5",
        "user_a": "#d4714f",
        "user_b": "#e8985f",
        "user_text": "#ffffff",
        "bg_top": "#f4f1e7"
    }
}


STYLE_TEMPLATE = Template("""
QWidget {
    background: transparent;
    color: $text;
}

QWidget#Root {
    background: $bg;
}

QToolTip, QMenu {
    background: $menu_bg;
    border: 1px solid $border;
    color: $text;
    padding: 4px;
}

QMenu::item {
    padding: 8px 18px;
    border-radius: 6px;
}

QMenu::item:selected {
    background: $hover;
}

/* ---------- Боковая панель ---------- */

QFrame#Sidebar {
    background: $sidebar;
    border-right: 1px solid $border;
}

QLabel#Brand {
    font-size: 15px;
    font-weight: 600;
    letter-spacing: 2px;
}

QLabel#BrandSub {
    color: $muted;
    font-size: 11px;
}

QPushButton#NewChat {
    background: transparent;
    border: 1px solid $border;
    border-radius: 10px;
    padding: 10px 12px;
    text-align: left;
    color: $text;
}

QPushButton#NewChat:hover {
    background: $hover;
}

QLabel#SectionLabel {
    color: $muted;
    font-size: 12px;
    font-weight: 600;
    padding-left: 4px;
}

QListWidget#ChatList {
    border: none;
    outline: 0;
    background: transparent;
}

QListWidget#ChatList::item {
    padding: 9px 10px;
    border-radius: 8px;
    color: $text;
    margin: 1px 0;
}

QListWidget#ChatList::item:hover {
    background: $hover;
}

QListWidget#ChatList::item:selected {
    background: $selected;
    color: $text;
}

QLabel#Footer {
    color: $muted;
    font-size: 11px;
    padding-left: 4px;
}

QPushButton#SettingsBtn {
    background: transparent;
    border: 1px solid $border;
    border-radius: 18px;
    min-width: 36px;
    max-width: 36px;
    min-height: 36px;
    max-height: 36px;
    font-size: 16px;
}

QPushButton#SettingsBtn:hover {
    background: $hover;
}

/* ---------- Основная область ---------- */

QFrame#Main {
    background: qlineargradient(
        x1: 0, y1: 0, x2: 0, y2: 1,
        stop: 0 $bg_top, stop: 0.45 $bg, stop: 1 $bg
    );
}

QLabel#ChatTitle {
    font-size: 15px;
    font-weight: 600;
}

QLabel#StatusText {
    color: $ok;
    font-size: 12px;
}

QLabel#StatusText[state="error"] {
    color: $err;
}

QLabel#StatusText[state="busy"] {
    color: $busy;
}

QLabel#GreetTitle {
    font-size: 30px;
    font-weight: 600;
}

QLabel#GreetSub {
    color: $muted;
    font-size: 16px;
}

/* ---------- Сообщения ---------- */

QFrame#UserBubble {
    background: qlineargradient(
        x1: 0, y1: 0, x2: 1, y2: 1,
        stop: 0 $user_a, stop: 1 $user_b
    );
    border-radius: 18px;
    border-bottom-right-radius: 6px;
}

QFrame#BotBubble {
    background: $bot_bg;
    border: 1px solid $bot_border;
    border-radius: 18px;
    border-bottom-left-radius: 6px;
}

QLabel#UserText {
    background: transparent;
    color: $user_text;
}

QLabel#BotText {
    background: transparent;
    color: $text;
}

QLabel#Avatar {
    background: qlineargradient(
        x1: 0, y1: 0, x2: 1, y2: 1,
        stop: 0 $user_a, stop: 1 $user_b
    );
    color: #ffffff;
    border-radius: 15px;
    font-size: 14px;
    font-weight: 700;
}

QPushButton#Chip {
    background: $input_bg;
    border: 1px solid $border;
    border-radius: 17px;
    padding: 8px 14px;
    color: $text;
    font-size: 13px;
}

QPushButton#Chip:hover {
    background: $hover;
    border-color: $muted;
}

QLabel#TypingText {
    color: $muted;
}

/* ---------- Ввод ---------- */

QFrame#InputBar {
    background: $input_bg;
    border: 1px solid $input_border;
    border-radius: 26px;
}

QLineEdit#Input {
    background: transparent;
    border: none;
    padding: 10px 6px;
    font-size: 15px;
    color: $text;
    selection-background-color: $sel_bg;
}

QPushButton#Send {
    background: $send_bg;
    color: $send_fg;
    border: none;
    border-radius: 18px;
    min-width: 36px;
    max-width: 36px;
    min-height: 36px;
    max-height: 36px;
    font-size: 18px;
    font-weight: 700;
}

QPushButton#Send:hover {
    background: $send_hover;
}

QPushButton#Send:disabled {
    background: $hover;
    color: $muted;
}

QPushButton#VoiceBtn {
    background: transparent;
    border: 1px solid $border;
    border-radius: 18px;
    min-width: 36px;
    max-width: 36px;
    min-height: 36px;
    max-height: 36px;
    font-size: 16px;
}

QPushButton#VoiceBtn:hover {
    border-color: $muted;
}

QPushButton#VoiceBtn[on="true"] {
    border-color: $ok;
}

/* ---------- Полосы прокрутки ---------- */

QScrollArea {
    border: none;
    background: transparent;
}

QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 4px 2px;
}

QScrollBar::handle:vertical {
    background: $scroll;
    border-radius: 3px;
    min-height: 30px;
}

QScrollBar::handle:vertical:hover {
    background: $scroll_hover;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0;
}

QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    background: transparent;
}

/* ---------- Диалоги и настройки ---------- */

QDialog {
    background: $bg;
}

QDialog QLabel#DialogTitle {
    font-size: 14px;
    font-weight: 600;
}

QDialog QLabel#DialogHint {
    color: $muted;
    font-size: 12px;
}

QDialog QLineEdit {
    background: $input_bg;
    border: 1px solid $input_border;
    border-radius: 10px;
    padding: 8px 10px;
    color: $text;
    selection-background-color: $sel_bg;
}

QDialog QPushButton {
    background: transparent;
    border: 1px solid $border;
    border-radius: 10px;
    padding: 8px 16px;
    color: $text;
}

QDialog QPushButton:hover {
    background: $hover;
}

QDialog QPushButton:checked {
    background: $hover;
    border-color: $ok;
}

QDialog QPushButton:disabled {
    color: $muted;
}

QDialog QPushButton#Primary {
    background: $send_bg;
    color: $send_fg;
    border: none;
}

QDialog QPushButton#Primary:hover {
    background: $send_hover;
}

QDialog QPushButton#Danger {
    color: $err;
}

QDialog QPushButton#Danger:hover {
    border-color: $err;
}

QListWidget#FactList {
    background: $input_bg;
    border: 1px solid $input_border;
    border-radius: 10px;
    padding: 4px;
    outline: 0;
}

QListWidget#FactList::item {
    padding: 8px 10px;
    border-radius: 6px;
    color: $text;
}

QListWidget#FactList::item:hover {
    background: $hover;
}

QListWidget#FactList::item:selected {
    background: $selected;
    color: $text;
}

QTabWidget::pane {
    border: none;
    border-top: 1px solid $border;
}

QTabBar::tab {
    background: transparent;
    color: $muted;
    padding: 9px 16px;
    margin-right: 4px;
    border: none;
    border-bottom: 2px solid transparent;
}

QTabBar::tab:hover {
    color: $text;
}

QTabBar::tab:selected {
    color: $text;
    border-bottom: 2px solid $ok;
}
""")


def build_style(theme_name):
    tokens = THEMES.get(theme_name, THEMES["dark"])
    return STYLE_TEMPLATE.safe_substitute(tokens)


# =====================================================================
# ВИДЖЕТЫ
# =====================================================================

class OrbWidget(QWidget):
    """Небольшой индикатор состояния: ожидание, обработка, речь."""

    COLORS = {
        "idle": "#7c9cff",
        "thinking": "#f5b84b",
        "speaking": "#3fd6b0"
    }

    SPEEDS = {
        "idle": 0.07,
        "thinking": 0.16,
        "speaking": 0.30
    }

    def __init__(self, size=34):
        super().__init__()

        self.state = "idle"
        self.phase = 0.0

        self.setFixedSize(size, size)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(40)

    def set_state(self, state):
        if state in self.COLORS:
            self.state = state
            self.update()

    def tick(self):
        self.phase = (
            self.phase + self.SPEEDS[self.state]
        ) % (2 * math.pi)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        color = QColor(self.COLORS[self.state])

        cx = self.width() / 2
        cy = self.height() / 2

        pulse = (math.sin(self.phase) + 1) / 2

        glow = QRadialGradient(cx, cy, self.width() / 2)
        glow_color = QColor(color)
        glow_color.setAlpha(int(50 + pulse * 70))
        glow.setColorAt(0, glow_color)
        glow.setColorAt(1, QColor(color.red(), color.green(), color.blue(), 0))

        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(
            QRectF(0, 0, self.width(), self.height())
        )

        ring_radius = self.width() * 0.34
        ring_color = QColor(color)
        ring_color.setAlpha(150)

        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(ring_color, 1.6))
        painter.drawEllipse(
            QRectF(
                cx - ring_radius,
                cy - ring_radius,
                ring_radius * 2,
                ring_radius * 2
            )
        )

        if self.state == "thinking":
            arc_pen = QPen(color, 2.4)
            arc_pen.setCapStyle(Qt.RoundCap)
            painter.setPen(arc_pen)

            start = int(-self.phase * 180 / math.pi * 16)

            painter.drawArc(
                QRectF(
                    cx - ring_radius,
                    cy - ring_radius,
                    ring_radius * 2,
                    ring_radius * 2
                ),
                start,
                100 * 16
            )

        core_radius = self.width() * 0.13
        core_radius += pulse * (
            self.width() * 0.05 if self.state == "speaking"
            else self.width() * 0.02
        )

        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(
            QRectF(
                cx - core_radius,
                cy - core_radius,
                core_radius * 2,
                core_radius * 2
            )
        )

        painter.end()


def message_html(text):
    safe = html.escape(str(text)).replace("\n", "<br>")

    return (
        '<p style="line-height:150%; margin:0;">'
        + safe
        + "</p>"
    )


def make_message_font():
    font = QFont()
    font.setPixelSize(15)
    return font


def make_avatar():
    avatar = QLabel("J")
    avatar.setObjectName("Avatar")
    avatar.setAlignment(Qt.AlignCenter)
    avatar.setFixedSize(30, 30)
    return avatar


class MessageRow(QWidget):
    """
    Сообщение пользователя - цветная плашка справа.
    Ответ JARVIS - плашка с рамкой и аватаром слева.
    """

    def __init__(self, role, text):
        super().__init__()

        self.role = role
        self.plain = str(text)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self.label = QLabel()
        self.label.setFont(make_message_font())
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.RichText)
        self.label.setText(message_html(self.plain))
        self.label.setTextInteractionFlags(
            Qt.TextSelectableByMouse
        )

        self.bubble = QFrame()

        inner = QVBoxLayout(self.bubble)
        inner.setContentsMargins(16, 10, 16, 11)
        inner.addWidget(self.label)

        if role == "user":
            self.label.setObjectName("UserText")
            self.bubble.setObjectName("UserBubble")

            layout.addStretch(1)
            layout.addWidget(self.bubble)

        else:
            self.label.setObjectName("BotText")
            self.bubble.setObjectName("BotBubble")

            layout.addWidget(make_avatar(), 0, Qt.AlignTop)
            layout.addWidget(self.bubble)
            layout.addStretch(1)

    def apply_width(self, column_width):
        """Ширина плашки подгоняется под текст."""

        avatar_space = 0 if self.role == "user" else 40

        inner_max = max(
            120,
            int((column_width - avatar_space) * 0.88) - 32
        )

        metrics = QFontMetrics(self.label.font())

        longest = max(
            (
                metrics.horizontalAdvance(line)
                for line in self.plain.split("\n")
            ),
            default=0
        )

        self.label.setFixedWidth(min(longest + 14, inner_max))


class TypingRow(QWidget):
    """Индикатор «Думаю…» в плашке JARVIS."""

    def __init__(self):
        super().__init__()

        self.step = 0

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self.bubble = QFrame()
        self.bubble.setObjectName("BotBubble")

        inner = QVBoxLayout(self.bubble)
        inner.setContentsMargins(16, 10, 16, 11)

        self.label = QLabel("Думаю")
        self.label.setObjectName("TypingText")
        self.label.setFont(make_message_font())

        # Фиксированная ширина, чтобы плашка не дёргалась при анимации.
        metrics = QFontMetrics(self.label.font())
        self.label.setFixedWidth(metrics.horizontalAdvance("Думаю...") + 6)

        inner.addWidget(self.label)

        layout.addWidget(make_avatar(), 0, Qt.AlignTop)
        layout.addWidget(self.bubble)
        layout.addStretch(1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(400)

    def tick(self):
        self.step = (self.step + 1) % 4
        self.label.setText("Думаю" + "." * self.step)

    def apply_width(self, column_width):
        pass


def centered_column(widget, max_width=COLUMN_MAX_WIDTH):
    """Оборачивает виджет в центрированную колонку ограниченной ширины."""

    widget.setMaximumWidth(max_width)

    wrapper = QWidget()

    layout = QHBoxLayout(wrapper)
    layout.setContentsMargins(0, 0, 0, 0)

    layout.addStretch(1)
    layout.addWidget(widget, 100)
    layout.addStretch(1)

    return wrapper


def greeting_text():
    hour = datetime.now().hour

    if hour < 6:
        return "Доброй ночи"

    if hour < 12:
        return "Доброе утро"

    if hour < 18:
        return "Добрый день"

    return "Добрый вечер"


class ChatView(QScrollArea):

    chip_clicked = Signal(str)

    def __init__(self):
        super().__init__()

        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self.rows = []
        self.typing_row = None

        self.container = QWidget()

        outer = QHBoxLayout(self.container)
        outer.setContentsMargins(24, 24, 24, 24)

        self.column = QWidget()
        self.column.setMaximumWidth(COLUMN_MAX_WIDTH)

        outer.addStretch(1)
        outer.addWidget(self.column, 100)
        outer.addStretch(1)

        self.content = QVBoxLayout(self.column)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.content.setSpacing(22)

        # Приветствие для пустого чата

        self.hint = QWidget()

        hint_layout = QVBoxLayout(self.hint)
        hint_layout.setContentsMargins(0, 110, 0, 0)
        hint_layout.setSpacing(8)

        self.greet_title = QLabel(greeting_text())
        self.greet_title.setObjectName("GreetTitle")
        self.greet_title.setAlignment(Qt.AlignCenter)

        greet_sub = QLabel("Чем могу помочь?")
        greet_sub.setObjectName("GreetSub")
        greet_sub.setAlignment(Qt.AlignCenter)

        hint_layout.addWidget(self.greet_title)
        hint_layout.addWidget(greet_sub)
        hint_layout.addSpacing(18)

        chips_row = QHBoxLayout()
        chips_row.setSpacing(8)
        chips_row.addStretch(1)

        for caption, command in SUGGESTIONS:
            chip = QPushButton(caption)
            chip.setObjectName("Chip")
            chip.setCursor(Qt.PointingHandCursor)
            chip.clicked.connect(
                lambda checked=False, c=command: self.chip_clicked.emit(c)
            )
            chips_row.addWidget(chip)

        chips_row.addStretch(1)

        hint_layout.addLayout(chips_row)

        self.content.addWidget(self.hint)
        self.content.addStretch(1)

        self.setWidget(self.container)

    def column_width(self):
        return max(
            300,
            min(COLUMN_MAX_WIDTH, self.viewport().width() - 48)
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)

        width = self.column_width()

        for row in self.rows:
            row.apply_width(width)

    def insert_row(self, row):
        # Последний элемент layout - растяжка, вставляем перед ней.
        self.content.insertWidget(self.content.count() - 1, row)

    def add_message(self, role, text):
        row = MessageRow(role, text)
        row.apply_width(self.column_width())

        self.hint.hide()
        self.insert_row(row)

        self.rows.append(row)

        self.scroll_to_bottom()

    def show_typing(self, visible):
        if visible and self.typing_row is None:
            self.typing_row = TypingRow()

            self.hint.hide()
            self.insert_row(self.typing_row)

            self.scroll_to_bottom()

        elif not visible and self.typing_row is not None:
            self.content.removeWidget(self.typing_row)
            self.typing_row.deleteLater()
            self.typing_row = None

            if not self.rows:
                self.show_hint()

    def show_hint(self):
        self.greet_title.setText(greeting_text())
        self.hint.show()

    def clear(self):
        self.show_typing(False)

        for row in self.rows:
            self.content.removeWidget(row)
            row.deleteLater()

        self.rows = []

        self.show_hint()

    def scroll_to_bottom(self):
        def go():
            bar = self.verticalScrollBar()
            bar.setValue(bar.maximum())

        # Раскладка досчитывается не мгновенно, поэтому два прохода.
        QTimer.singleShot(0, go)
        QTimer.singleShot(60, go)


# =====================================================================
# ГЛАВНОЕ ОКНО
# =====================================================================

class SettingsDialog(QDialog):
    """Окно настроек: память, оформление, голос."""

    def __init__(self, window):
        super().__init__(window)

        self.win = window

        self.setWindowTitle("Настройки")
        self.setModal(True)
        self.resize(580, 580)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        tabs = QTabWidget()
        tabs.addTab(self.build_memory_tab(), "Память")
        tabs.addTab(self.build_theme_tab(), "Оформление")
        tabs.addTab(self.build_voice_tab(), "Голос")

        layout.addWidget(tabs, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)

        footer.addWidget(
            self.make_button("Закрыть", self.accept, "Primary")
        )

        layout.addLayout(footer)

        self.refresh_facts()
        self.sync_name()

    # ---------- общие помощники ----------

    def make_button(self, text, slot, name=None):

        button = QPushButton(text)

        # Чтобы Enter в поле ввода не нажимал «Закрыть».
        button.setAutoDefault(False)
        button.setDefault(False)
        button.setCursor(Qt.PointingHandCursor)

        if name:
            button.setObjectName(name)

        button.clicked.connect(slot)

        return button

    def make_label(self, text, name=None):

        label = QLabel(text)
        label.setWordWrap(True)

        if name:
            label.setObjectName(name)

        return label

    # ---------- вкладка «Память» ----------

    def build_memory_tab(self):

        page = QWidget()

        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(8)

        layout.addWidget(self.make_label("Как вас зовут", "DialogTitle"))

        name_row = QHBoxLayout()
        name_row.setSpacing(8)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Например: Дима")
        self.name_edit.returnPressed.connect(self.save_name)

        name_row.addWidget(self.name_edit, 1)
        name_row.addWidget(self.make_button("Сохранить", self.save_name))

        layout.addLayout(name_row)
        layout.addSpacing(6)

        layout.addWidget(self.make_label("Что я о вас помню", "DialogTitle"))

        self.fact_list = QListWidget()
        self.fact_list.setObjectName("FactList")
        self.fact_list.setWordWrap(True)
        self.fact_list.itemDoubleClicked.connect(self.edit_fact)

        layout.addWidget(self.fact_list, 1)

        layout.addWidget(
            self.make_label(
                "Двойной клик по записи — изменить её.",
                "DialogHint"
            )
        )

        add_row = QHBoxLayout()
        add_row.setSpacing(8)

        self.fact_edit = QLineEdit()
        self.fact_edit.setPlaceholderText("Новая запись, например: Я люблю чай")
        self.fact_edit.returnPressed.connect(self.add_fact)

        add_row.addWidget(self.fact_edit, 1)
        add_row.addWidget(self.make_button("Добавить", self.add_fact))

        layout.addLayout(add_row)

        buttons_row = QHBoxLayout()
        buttons_row.setSpacing(8)

        buttons_row.addWidget(
            self.make_button(
                "Удалить выбранный",
                self.delete_selected,
                "Danger"
            )
        )

        buttons_row.addWidget(
            self.make_button("Очистить всё", self.clear_all, "Danger")
        )

        buttons_row.addStretch(1)

        layout.addLayout(buttons_row)

        self.memory_status = self.make_label("", "DialogHint")

        layout.addWidget(self.memory_status)

        return page

    def refresh_facts(self):

        self.fact_list.clear()

        for fact in self.win.facts:

            item = QListWidgetItem(fact["text"])
            item.setData(Qt.UserRole, fact["id"])
            item.setToolTip(f"Категория: {fact['category']}")

            self.fact_list.addItem(item)

    def sync_name(self):

        self.name_edit.setText(self.win.get_user_name())

    def save_name(self):

        name = self.win.normalize_name(self.name_edit.text())

        if name is None:
            self.memory_status.setText(
                "Введите имя: только буквы, до 30 символов."
            )
            return

        self.win.save_user_name(name)

        self.name_edit.setText(name)
        self.refresh_facts()

        self.memory_status.setText(f"Имя сохранено: {name}.")

    def add_fact(self):

        text = self.fact_edit.text().strip()

        if not text:
            self.memory_status.setText("Введите текст записи.")
            return

        if self.win.add_fact(text) is None:
            self.memory_status.setText("Такая запись уже есть.")
            return

        self.fact_edit.clear()
        self.refresh_facts()

        self.memory_status.setText("Запись добавлена.")

    def edit_fact(self, item):

        fact_id = item.data(Qt.UserRole)

        new_text = ask_text(
            self,
            "Изменить запись",
            "Текст записи:",
            item.text()
        )

        if not new_text:
            return

        if not self.win.update_fact(fact_id, new_text):
            self.memory_status.setText(
                "Не удалось изменить запись. Для имени используйте "
                "только буквы."
            )
            return

        self.refresh_facts()
        self.sync_name()

        self.memory_status.setText("Запись изменена.")

    def delete_selected(self):

        item = self.fact_list.currentItem()

        if item is None:
            self.memory_status.setText("Сначала выберите запись в списке.")
            return

        self.win.delete_facts([item.data(Qt.UserRole)])

        self.refresh_facts()
        self.sync_name()

        self.memory_status.setText("Запись удалена.")

    def clear_all(self):

        if not self.win.facts:
            self.memory_status.setText("Память уже пуста.")
            return

        if not confirm_dialog(
            self,
            "Очистить память",
            "Удалить все записи о вас? Это действие нельзя отменить.",
            "Да, очистить"
        ):
            return

        self.win.clear_facts()

        self.refresh_facts()
        self.sync_name()

        self.memory_status.setText("Память очищена.")

    # ---------- вкладка «Оформление» ----------

    def build_theme_tab(self):

        page = QWidget()

        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(10)

        layout.addWidget(self.make_label("Тема интерфейса", "DialogTitle"))

        row = QHBoxLayout()
        row.setSpacing(8)

        self.theme_dark_button = self.make_button(
            "Тёмная",
            lambda: self.set_theme("dark")
        )

        self.theme_light_button = self.make_button(
            "Светлая",
            lambda: self.set_theme("light")
        )

        group = QButtonGroup(self)
        group.setExclusive(True)

        for button in (self.theme_dark_button, self.theme_light_button):
            button.setCheckable(True)
            group.addButton(button)
            row.addWidget(button)

        row.addStretch(1)

        layout.addLayout(row)

        layout.addWidget(
            self.make_label(
                "Тема применяется сразу и запоминается.",
                "DialogHint"
            )
        )

        layout.addStretch(1)

        self.sync_theme()

        return page

    def sync_theme(self):

        self.theme_dark_button.setChecked(self.win.theme == "dark")
        self.theme_light_button.setChecked(self.win.theme == "light")

    def set_theme(self, theme):

        self.win.apply_theme(theme)

        self.sync_theme()

    # ---------- вкладка «Голос» ----------

    def build_voice_tab(self):

        page = QWidget()

        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(10)

        layout.addWidget(self.make_label("Озвучка ответов", "DialogTitle"))

        row = QHBoxLayout()

        self.voice_toggle = self.make_button("", self.toggle_voice)
        self.voice_toggle.setCheckable(True)

        row.addWidget(self.voice_toggle)
        row.addStretch(1)

        layout.addLayout(row)

        layout.addWidget(
            self.make_label(
                "Переключатель работает так же, как кнопка 🎤 в строке "
                "ввода: выключает и озвучку, и прослушивание микрофона.",
                "DialogHint"
            )
        )

        layout.addWidget(
            self.make_label(
                "Клавиша Esc прерывает речь JARVIS в любой момент.",
                "DialogHint"
            )
        )

        layout.addStretch(1)

        self.sync_voice()

        return page

    def sync_voice(self):

        enabled = self.win.voice_enabled

        self.voice_toggle.setChecked(enabled)
        self.voice_toggle.setText(
            "Озвучка включена" if enabled else "Озвучка выключена"
        )

    def toggle_voice(self):

        self.win.toggle_voice()

        self.sync_voice()


class JarvisWindow(QWidget):

    def __init__(self):
        super().__init__()

        self.setObjectName("Root")
        self.setWindowTitle("J.A.R.V.I.S.")
        self.resize(1240, 820)
        self.setMinimumSize(900, 600)

        self.db = DatabaseWorker()

        self.speech = None
        self.ai_worker = None
        self.warmup_worker = None
        self.speak_worker = None
        self.folder_worker = None

        self.chat_id = None
        self.history = []
        self.facts = []

        self.voice_enabled = True
        self.waiting_response = False
        self.pending_command = None

        self.speaking = False
        self.speak_queue = []

        self.status = ""

        self.settings = QSettings("JarvisV2", "Jarvis")
        self.theme = self.load_theme()

        self.init_ui()

        self.apply_theme(self.theme)

        # Esc прерывает речь при любом фокусе в главном окне.
        # Пока открыт диалог настроек, это окно неактивно, и Esc
        # спокойно закрывает диалог.
        self.esc_shortcut = QShortcut(QKeySequence("Esc"), self)
        self.esc_shortcut.setContext(Qt.WindowShortcut)
        self.esc_shortcut.setAutoRepeat(True)
        self.esc_shortcut.activated.connect(self.interrupt_speech)

        # Страховка: если сочетание клавиш перехватил другой элемент,
        # Esc всё равно будет пойман здесь.
        QApplication.instance().installEventFilter(self)

        self.db.failed.connect(self.database_error)

        self.stats_worker = StatsWorker()
        self.stats_worker.updated.connect(self.update_stats)
        self.stats_worker.start()

        self.db.call(
            db_startup,
            self.startup_finished
        )

    # ------------------------------------------------------------
    # ТЕМА
    # ------------------------------------------------------------

    def load_theme(self):
        try:
            value = self.settings.value("theme", "dark")
            return value if value in THEMES else "dark"
        except Exception:
            return "dark"

    def apply_theme(self, theme):

        self.theme = theme

        self.setStyleSheet(build_style(theme))

        try:
            self.settings.setValue("theme", theme)
        except Exception:
            pass

    def open_settings(self):

        dialog = SettingsDialog(self)
        dialog.exec()

    # ------------------------------------------------------------
    # ИНТЕРФЕЙС
    # ------------------------------------------------------------

    def init_ui(self):

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self.build_sidebar())
        root.addWidget(self.build_main(), 1)

    def build_sidebar(self):

        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(260)

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 16, 12, 12)
        layout.setSpacing(8)

        brand = QLabel("JARVIS")
        brand.setObjectName("Brand")

        brand_sub = QLabel("Личный ассистент")
        brand_sub.setObjectName("BrandSub")

        layout.addWidget(brand)
        layout.addWidget(brand_sub)
        layout.addSpacing(10)

        new_chat_button = QPushButton("+   Новый чат")
        new_chat_button.setObjectName("NewChat")
        new_chat_button.setCursor(Qt.PointingHandCursor)
        new_chat_button.clicked.connect(self.new_chat)

        layout.addWidget(new_chat_button)
        layout.addSpacing(10)

        chats_label = QLabel("Чаты")
        chats_label.setObjectName("SectionLabel")

        layout.addWidget(chats_label)

        self.chat_list = QListWidget()
        self.chat_list.setObjectName("ChatList")
        self.chat_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.chat_list.customContextMenuRequested.connect(
            self.chat_context_menu
        )
        self.chat_list.itemClicked.connect(self.select_chat)

        layout.addWidget(self.chat_list, 1)

        self.footer = QLabel("CPU —  ·  RAM —  ·  GPU —")
        self.footer.setObjectName("Footer")

        layout.addWidget(self.footer)

        return sidebar

    def build_main(self):

        main = QFrame()
        main.setObjectName("Main")

        layout = QVBoxLayout(main)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Шапка

        header = QWidget()
        header.setFixedHeight(60)

        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 0, 24, 0)
        header_layout.setSpacing(12)

        self.orb = OrbWidget(34)

        self.chat_title = QLabel(DEFAULT_CHAT_TITLE)
        self.chat_title.setObjectName("ChatTitle")

        self.status_text = QLabel("● Запуск")
        self.status_text.setObjectName("StatusText")
        self.status_text.setProperty("state", "busy")

        header_layout.addWidget(self.orb)
        header_layout.addWidget(self.chat_title)
        header_layout.addStretch(1)

        self.settings_button = QPushButton("⚙")
        self.settings_button.setObjectName("SettingsBtn")
        self.settings_button.setToolTip("Настройки")
        self.settings_button.setCursor(Qt.PointingHandCursor)
        self.settings_button.clicked.connect(self.open_settings)

        header_layout.addWidget(self.status_text)
        header_layout.addWidget(self.settings_button)

        layout.addWidget(header)

        # Сообщения

        self.chat_view = ChatView()
        self.chat_view.chip_clicked.connect(self.process_chip)

        layout.addWidget(self.chat_view, 1)

        # Ввод

        input_bar = QFrame()
        input_bar.setObjectName("InputBar")

        input_layout = QHBoxLayout(input_bar)
        input_layout.setContentsMargins(20, 7, 8, 7)
        input_layout.setSpacing(8)

        self.input = QLineEdit()
        self.input.setObjectName("Input")
        self.input.setPlaceholderText("Напишите сообщение…")
        self.input.returnPressed.connect(self.send_text)

        self.voice_button = QPushButton("🎤")
        self.voice_button.setObjectName("VoiceBtn")
        self.voice_button.setCursor(Qt.PointingHandCursor)
        self.voice_button.setProperty("on", True)
        self.voice_button.clicked.connect(self.toggle_voice)

        self.send_button = QPushButton("↑")
        self.send_button.setObjectName("Send")
        self.send_button.setCursor(Qt.PointingHandCursor)
        self.send_button.clicked.connect(self.send_text)

        input_layout.addWidget(self.input, 1)
        input_layout.addWidget(self.voice_button)
        input_layout.addWidget(self.send_button)

        input_wrap = centered_column(input_bar)
        input_wrap.layout().setContentsMargins(24, 8, 24, 22)

        layout.addWidget(input_wrap)

        return main

    # ------------------------------------------------------------
    # ЧАТЫ
    # ------------------------------------------------------------

    def find_item(self, chat_id):

        for index in range(self.chat_list.count()):
            item = self.chat_list.item(index)

            if item.data(Qt.UserRole) == chat_id:
                return item

        return None

    def chat_context_menu(self, position):

        item = self.chat_list.itemAt(position)

        if item is None:
            return

        menu = QMenu(self)
        rename_action = menu.addAction("Переименовать чат")
        delete_action = menu.addAction("Удалить чат")

        chosen = menu.exec(
            self.chat_list.viewport().mapToGlobal(position)
        )

        if chosen == rename_action:
            self.rename_chat(item)

        elif chosen == delete_action:
            self.delete_chat(item)

    def rename_chat(self, item):

        chat_id = item.data(Qt.UserRole)

        if not chat_id:
            return

        title = ask_text(
            self,
            "Переименовать чат",
            "Название чата:",
            item.text()
        )

        if not title:
            return

        title = re.sub(r"\s+", " ", title)[:60]

        item.setText(title)

        if chat_id == self.chat_id:
            self.chat_title.setText(title)

        def update(chat, mem):
            with chat:
                chat.execute(
                    "UPDATE chats SET title = ? WHERE id = ?",
                    (title, chat_id)
                )

        self.db.call(update)

    def delete_chat(self, item):

        chat_id = item.data(Qt.UserRole)

        if not chat_id:
            return

        self.db.call(
            lambda chat, mem: db_delete_chat(chat, chat_id)
        )

        self.chat_list.takeItem(self.chat_list.row(item))

        if chat_id != self.chat_id:
            return

        if self.chat_list.count():
            first = self.chat_list.item(0)
            self.chat_list.setCurrentItem(first)
            self.select_chat(first)
        else:
            self.new_chat()

    # ------------------------------------------------------------
    # БАЗА ДАННЫХ
    # ------------------------------------------------------------

    def startup_finished(self, data):

        self.facts = data.get("facts", [])

        self.chat_list.clear()

        for chat_data in data.get("chats", []):

            item = QListWidgetItem(chat_data["title"])
            item.setData(Qt.UserRole, chat_data["id"])

            self.chat_list.addItem(item)

        if data.get("last_id"):

            self.chat_id = data["last_id"]

            self.history = [
                {
                    "role": role,
                    "content": content
                }
                for role, content in data.get("messages", [])
            ]

            current = self.find_item(self.chat_id)

            if current:
                self.chat_list.setCurrentItem(current)
                self.chat_title.setText(current.text())

            self.render_history()

        else:
            self.new_chat()

        self.start_speech()
        self.start_warmup()

    def start_warmup(self):

        self.set_status("Загрузка модели…", "busy")

        self.warmup_worker = WarmupWorker()
        self.warmup_worker.finished_warmup.connect(
            self.warmup_finished
        )
        self.warmup_worker.start()

    def warmup_finished(self, ok):

        if ok:
            self.set_status("Система готова")
        else:
            self.set_status("Ошибка: Ollama не запущена")

    def save_message(self, role, content, from_voice=False):

        if not self.chat_id:
            return

        chat_id = self.chat_id

        self.db.call(
            lambda chat, mem: db_save_message(
                chat,
                chat_id,
                role,
                content
            )
        )

        # Название чата берём из первого сообщения пользователя.
        if role == "user":
            self.rename_chat_from_first_message(
                chat_id,
                content,
                from_voice
            )

    def rename_chat_from_first_message(
        self,
        chat_id,
        text,
        from_voice=False
    ):

        item = self.find_item(chat_id)

        if item is None or item.text() != DEFAULT_CHAT_TITLE:
            return

        title = choose_chat_title(text, from_voice)

        # Обрывок речи: оставляем «Новый чат», назовём по следующей фразе.
        if not title:
            return

        item.setText(title)

        if chat_id == self.chat_id:
            self.chat_title.setText(title)

        def update(chat, mem):
            with chat:
                chat.execute(
                    "UPDATE chats SET title = ? WHERE id = ?",
                    (title, chat_id)
                )

        self.db.call(update)

    def new_chat(self):

        self.chat_id = str(uuid.uuid4())

        self.history = []
        self.chat_view.clear()

        item = QListWidgetItem(DEFAULT_CHAT_TITLE)
        item.setData(Qt.UserRole, self.chat_id)

        self.chat_list.insertItem(0, item)
        self.chat_list.setCurrentItem(item)

        self.chat_title.setText(DEFAULT_CHAT_TITLE)

        chat_id = self.chat_id

        self.db.call(
            lambda chat, mem: db_create_chat(
                chat,
                chat_id,
                DEFAULT_CHAT_TITLE
            )
        )

        self.set_status("Создан новый чат")

        self.input.setFocus()

    def select_chat(self, item):

        chat_id = item.data(Qt.UserRole)

        if not chat_id:
            return

        if self.waiting_response:
            # Не переключаем чат, пока идёт ответ: он попал бы не туда.
            current = self.find_item(self.chat_id)

            if current:
                self.chat_list.setCurrentItem(current)

            self.set_status("Дождитесь ответа", "busy")
            return

        self.chat_title.setText(item.text())

        self.db.call(
            lambda chat, mem: db_load_messages(
                chat,
                chat_id
            ),
            lambda messages: self.chat_loaded(
                chat_id,
                messages
            )
        )

    def chat_loaded(self, chat_id, messages):

        self.chat_id = chat_id

        self.history = [
            {
                "role": role,
                "content": content
            }
            for role, content in messages
        ]

        self.render_history()

        self.set_status("История загружена")

    # ------------------------------------------------------------
    # ЧАТ
    # ------------------------------------------------------------

    def render_history(self):

        self.chat_view.clear()

        for message in self.history:

            if message["role"] == "user":
                self.add_message("ВЫ", message["content"])

            elif message["role"] == "assistant":
                self.add_message(
                    "J.A.R.V.I.S.",
                    message["content"]
                )

    def add_message(self, author, text):

        role = "user" if author == "ВЫ" else "assistant"

        self.chat_view.add_message(role, text)

    def process_chip(self, command):

        if self.waiting_response:
            return

        self.process_input(command)

    def send_text(self):

        text = self.input.text().strip()

        if not text:
            return

        self.input.clear()

        self.process_input(text)

    def process_input(self, text, from_voice=False):

        if self.waiting_response:
            return

        self.add_message("ВЫ", text)

        self.history.append({
            "role": "user",
            "content": text
        })

        self.save_message("user", text, from_voice)

        # CONFIRMATION

        if self.pending_command:

            answer = text.lower().strip()

            confirmed = answer in [
                "да",
                "подтверждаю",
                "подтвердить",
                "верно"
            ]

            result = confirm_command(
                self.pending_command,
                confirmed
            )

            self.pending_command = None

            self.show_response(
                result.get("response", "")
            )

            return

        # MEMORY COMMANDS

        memory_response = self.handle_memory_command(text)

        if memory_response is not None:

            self.show_response(memory_response)
            return

        # MEDIA COMMANDS

        media_result = execute_media_command(text)

        if media_result is not None:

            self.show_response(
                media_result.get(
                    "response",
                    "Команда выполнена"
                )
            )

            return

        # EXTRA COMMANDS (поиск в интернете, поиск папок, отмена выключения)

        if self.handle_extra_command(text):
            return

        # WINDOWS COMMANDS

        command = execute_command(text)

        # Команда распознана, но не выполнилась: показываем причину
        # и не отправляем запрос в нейросеть.
        failed = (
            command.get("action") == "error"
            or (
                command.get("success") is False
                and is_command(text)
            )
        )

        if failed:

            self.show_response(
                command.get("response")
                or "Не удалось выполнить команду."
            )
            return

        if command.get("action") == "completed":

            self.show_response(command["response"])
            return

        if command.get("action") == "confirmation_required":

            self.pending_command = command["command"]

            self.show_response(command["response"])
            return

        if command.get("action") == "stop":

            self.show_response(command["response"])
            return

        # AI

        self.ask_ai()

    # ------------------------------------------------------------
    # ПОСТОЯННАЯ ПАМЯТЬ
    # ------------------------------------------------------------

    def normalize_name(self, name):
        """Приводит имя к виду «Дима». None — имя не подходит."""

        name = re.sub(r"\s+", " ", str(name or "")).strip(" .,!?;:")

        if not 1 <= len(name) <= 30:
            return None

        if not re.fullmatch(r"[A-Za-zА-Яа-яЁё\- ]+", name):
            return None

        return " ".join(format_name(part) for part in name.split(" "))

    def get_user_name(self):

        for fact in self.facts:

            if fact.get("key") == "name":

                text = fact["text"]

                if text.startswith(NAME_PREFIX):
                    return text[len(NAME_PREFIX):].strip()

                return text.strip()

        return ""

    def save_user_name(self, name):
        """Сохраняет имя; прежнее имя заменяется, а не дублируется."""

        old_ids = [
            fact["id"]
            for fact in self.facts
            if fact.get("key") == "name"
        ]

        fact = {
            "id": str(uuid.uuid4()),
            "category": "личное",
            "key": "name",
            "text": NAME_PREFIX + name
        }

        self.facts = [
            item for item in self.facts
            if item.get("key") != "name"
        ] + [fact]

        stamp = now_iso()

        def operation(chat, mem):
            for fact_id in old_ids:
                db_delete_fact(mem, fact_id)

            db_add_fact(mem, fact, stamp)

        self.db.call(operation)

    def add_fact(self, text):
        """Добавляет запись. None — такая запись уже есть."""

        text = re.sub(r"\s+", " ", str(text)).strip()

        if not text:
            return None

        text = text[0].upper() + text[1:]

        def simple(value):
            return value.lower().replace("ё", "е").strip(" .!")

        if any(
            simple(item["text"]) == simple(text)
            for item in self.facts
        ):
            return None

        fact = {
            "id": str(uuid.uuid4()),
            "category": guess_category(text),
            "key": "",
            "text": text
        }

        self.facts.append(fact)

        stamp = now_iso()

        self.db.call(
            lambda chat, mem: db_add_fact(mem, fact, stamp)
        )

        return fact

    def update_fact(self, fact_id, text):
        """Меняет текст записи. False — текст не подходит."""

        fact = next(
            (item for item in self.facts if item["id"] == fact_id),
            None
        )

        text = re.sub(r"\s+", " ", str(text)).strip()

        if fact is None or not text:
            return False

        if fact.get("key") == "name":

            raw = text[len(NAME_PREFIX):] if text.startswith(NAME_PREFIX) else text
            name = self.normalize_name(raw)

            if name is None:
                return False

            text = NAME_PREFIX + name
            category = fact["category"]

        else:
            text = text[0].upper() + text[1:]
            category = guess_category(text)

        fact["text"] = text
        fact["category"] = category

        self.db.call(
            lambda chat, mem: db_update_fact(
                mem,
                fact_id,
                text,
                category
            )
        )

        return True

    def delete_facts(self, fact_ids):

        ids = set(fact_ids)

        self.facts = [
            fact for fact in self.facts
            if fact["id"] not in ids
        ]

        def operation(chat, mem):
            for fact_id in ids:
                db_delete_fact(mem, fact_id)

        self.db.call(operation)

    def clear_facts(self):

        self.facts = []

        self.db.call(lambda chat, mem: db_clear_facts(mem))

    def handle_memory_command(self, text):
        """
        Разбирает «запомни», «забудь», «меня зовут», «что ты обо мне знаешь».
        Возвращает текст ответа или None, если это не команда памяти.
        """

        command = parse_memory_command(text)

        if command is None:
            return None

        action = command.get("action")

        if action == "remember":

            fact_text = (command.get("text") or "").strip()

            if not fact_text:
                return "Что именно нужно запомнить?"

            # «Запомни, что меня зовут Дима» — это имя, а не обычный факт.
            nested = parse_memory_command(fact_text)

            if nested and nested.get("action") == "set_name":
                command = nested
                action = "set_name"

            else:
                fact = self.add_fact(fact_text)

                if fact is None:
                    return "Я уже это помню."

                return f"Запомнил: {fact['text']}."

        if action == "set_name":

            name = command["name"]

            self.save_user_name(name)

            return f"Хорошо, буду называть вас {name}."

        if action == "forget":

            target = (command.get("text") or "").strip()

            if not target:
                return "Что именно нужно забыть?"

            matches = find_facts_to_forget(self.facts, target)

            if not matches:
                return "Я не нашёл такой записи в памяти."

            self.delete_facts([fact["id"] for fact in matches])

            if len(matches) == 1:

                if matches[0].get("key") == "name":
                    return "Забыл ваше имя."

                return f"Забыл: {matches[0]['text'].rstrip('.!')}."

            return f"Забыл записей: {len(matches)}."

        if action == "ask_name":

            name = self.get_user_name()

            if name:
                return f"Вас зовут {name}."

            return (
                "Я пока не знаю, как вас зовут. "
                "Скажите: меня зовут, и своё имя."
            )

        if action == "recall":

            if not self.facts:
                return "Пока я ничего о вас не помню."

            parts = []

            name = self.get_user_name()

            if name:
                parts.append(f"Вас зовут {name}")

            others = [
                fact["text"].rstrip(".!")
                for fact in self.facts
                if fact.get("key") != "name"
            ]

            parts.extend(others[:10])

            answer = "Вот что я о вас помню. " + ". ".join(parts) + "."

            if len(others) > 10:
                answer += f" И ещё записей: {len(others) - 10}."

            return answer

        return None

    def build_system_prompt(self):
        """Системный промпт + блок с тем, что известно о пользователе."""

        if not self.facts:
            return SYSTEM_PROMPT

        # Имя идёт первым.
        ordered = sorted(
            self.facts,
            key=lambda fact: 0 if fact.get("key") == "name" else 1
        )

        lines = [
            "- " + fact["text"][:300]
            for fact in ordered[:MAX_PROMPT_FACTS]
        ]

        return (
            SYSTEM_PROMPT.rstrip()
            + "\n\nЧто ты знаешь о пользователе:\n"
            + "\n".join(lines)
            + "\n"
        )

    # ------------------------------------------------------------
    # ДОПОЛНИТЕЛЬНЫЕ КОМАНДЫ
    # ------------------------------------------------------------

    def handle_extra_command(self, text):
        """
        Поиск в интернете, поиск папок, отмена выключения.
        Возвращает True, если команда обработана.
        """

        parsed = recognize_command(text)

        command_type = parsed.get("type")
        argument = parsed.get("argument", "")

        if command_type == "cancel_shutdown":

            self.show_response(cancel_shutdown())
            return True

        if command_type == "help":

            self.show_response(get_help_text(), voice_text=HELP_VOICE)
            return True

        if command_type == "web_search":

            result = web_search(argument)

            self.show_response(result["response"])
            return True

        if command_type == "search_folders":

            self.start_folder_search(argument)
            return True

        return False

    def start_folder_search(self, query):

        if not query.strip():

            self.show_response(
                "Какую папку искать? Например: найди папку игры."
            )
            return

        self.waiting_response = True

        self.set_status("Ищу папку…", "busy")

        self.input.setEnabled(False)
        self.send_button.setEnabled(False)

        self.chat_view.show_typing(True)
        self.refresh_orb()

        self.folder_worker = FolderSearchWorker(query)

        self.folder_worker.finished_search.connect(
            self.folder_search_finished
        )

        self.folder_worker.start()

    def folder_search_finished(self, result):

        self.waiting_response = False

        self.input.setEnabled(True)
        self.send_button.setEnabled(True)

        self.chat_view.show_typing(False)
        self.refresh_orb()

        self.show_response(
            result.get("response", "Поиск завершён")
        )

        self.input.setFocus()

    def ask_ai(self):

        self.waiting_response = True

        self.set_status("JARVIS думает…", "busy")

        self.input.setEnabled(False)
        self.send_button.setEnabled(False)

        self.chat_view.show_typing(True)
        self.refresh_orb()

        messages = self.history[-AI_HISTORY_MESSAGES:]

        # Запрос не должен начинаться с ответа ассистента.
        while messages and messages[0].get("role") != "user":
            messages = messages[1:]

        self.ai_worker = AIWorker(
            messages,
            self.build_system_prompt()
        )

        self.ai_worker.finished_response.connect(
            self.ai_finished
        )

        self.ai_worker.start()

    def ai_finished(self, result):

        self.waiting_response = False

        self.input.setEnabled(True)
        self.send_button.setEnabled(True)

        self.chat_view.show_typing(False)
        self.refresh_orb()

        if not result.get("success"):

            self.show_response(
                result.get(
                    "response",
                    "Неизвестная ошибка AI"
                )
            )

            self.input.setFocus()

            return

        answer = prepare_ai_response(
            result["response"]
        )

        # show_response сам сохраняет ответ.
        # Повторно добавлять его в историю нельзя.

        self.show_response(answer)

        self.input.setFocus()

    def show_response(self, text, voice_text=None):

        self.add_message("J.A.R.V.I.S.", text)

        self.history.append({
            "role": "assistant",
            "content": text
        })

        self.save_message("assistant", text)

        self.set_status("Система готова")

        if self.voice_enabled:
            self.enqueue_speech(voice_text or text)

    # ------------------------------------------------------------
    # ОЗВУЧКА (в отдельном потоке)
    # ------------------------------------------------------------

    def enqueue_speech(self, text):

        voice_text = prepare_voice_response(text)

        if not voice_text:
            return

        self.speak_queue.append(voice_text)

        if not self.speaking:
            self.speak_next()

    def speak_next(self):

        if not self.speak_queue:
            self.speaking = False

            if self.speech and self.voice_enabled:
                self.speech.paused = False

            self.refresh_orb()
            return

        text = self.speak_queue.pop(0)

        self.speaking = True

        # Пока JARVIS говорит, микрофон не слушает.
        if self.speech:
            self.speech.paused = True

        self.refresh_orb()

        self.speak_worker = SpeakWorker(text)
        self.speak_worker.finished_speaking.connect(
            self.speak_finished
        )
        self.speak_worker.start()

    def speak_finished(self, result):

        # При отмене статус «Речь прервана» уже показан, ошибки нет.
        if (
            not result.get("success", True)
            and not result.get("cancelled")
        ):
            error = result.get("error", "неизвестная ошибка")
            self.set_status(f"Ошибка озвучки: {error}")

        self.speak_next()

    def stop_speaking(self):
        """Очищает очередь и останавливает речь (без статуса)."""

        self.speak_queue.clear()

        worker = self.speak_worker

        if worker is not None and worker.isRunning():
            worker.cancel()
        else:
            stop_audio()

    def eventFilter(self, obj, event):

        if (
            event.type() == QEvent.Type.KeyPress
            and event.key() == Qt.Key_Escape
            and QApplication.activeWindow() is self
        ):
            return self.interrupt_speech()

        return False

    def interrupt_speech(self):
        """
        Esc: JARVIS сразу замолкает, микрофон снова слушает.
        Возвращает True, если речь действительно была прервана.
        """

        print(
            f"[Esc] нажата: говорит={self.speaking}, "
            f"в очереди={len(self.speak_queue)}"
        )

        # Пока открыт диалог, Esc принадлежит ему.
        if QApplication.activeModalWidget() is not None:
            return False

        if not (self.speaking or self.speak_queue):
            return False

        self.stop_speaking()

        if self.speech and self.voice_enabled:
            self.speech.paused = False

        self.set_status("Речь прервана")

        return True

    # ------------------------------------------------------------
    # ГОЛОСОВОЙ ВВОД
    # ------------------------------------------------------------

    def start_speech(self):

        if not self.voice_enabled:
            return

        try:

            self.speech = SpeechWorker()

            self.speech.recognized.connect(
                self.voice_recognized
            )

            self.speech.status_changed.connect(
                self.set_status
            )

            self.speech.stop_heard.connect(
                self.voice_stop
            )

            self.speech.start()

            self.update_voice_button()

            self.set_status("Слушаю…")

        except Exception as error:

            self.set_status(
                f"Ошибка микрофона: {error}"
            )

    def voice_recognized(self, text):

        if self.waiting_response:
            return

        if not self.voice_enabled:
            return

        self.process_input(text, from_voice=True)

    def voice_stop(self, text):

        self.set_status("Команда остановлена")

        if self.speech:
            self.speech.paused = True

    def toggle_voice(self):

        self.voice_enabled = not self.voice_enabled

        if self.voice_enabled:

            if self.speech is None:
                self.start_speech()
            else:
                self.speech.paused = False

        else:

            self.stop_speaking()

            if self.speech:
                self.speech.paused = True

        self.update_voice_button()

    def update_voice_button(self):

        self.voice_button.setText(
            "🎤" if self.voice_enabled else "🔇"
        )

        self.voice_button.setToolTip(
            "Голос включён. Нажмите, чтобы выключить"
            if self.voice_enabled
            else "Голос выключен. Нажмите, чтобы включить"
        )

        self.voice_button.setProperty("on", self.voice_enabled)

        self.repolish(self.voice_button)

    # ------------------------------------------------------------
    # СИСТЕМНЫЙ МОНИТОР
    # ------------------------------------------------------------

    def update_stats(self, cpu, ram, gpu):

        gpu_text = f"{gpu:.0f}%" if gpu >= 0 else "н/д"

        self.footer.setText(
            f"CPU {cpu:.0f}%  ·  RAM {ram:.0f}%  ·  GPU {gpu_text}"
        )

    # ------------------------------------------------------------
    # СТАТУС
    # ------------------------------------------------------------

    def repolish(self, widget):

        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()

    def refresh_orb(self):

        if self.waiting_response:
            self.orb.set_state("thinking")

        elif self.speaking:
            self.orb.set_state("speaking")

        else:
            self.orb.set_state("idle")

    def set_status(self, text, state=None):

        self.status = text

        if state is None:
            state = (
                "error" if "ошибка" in text.lower()
                else "ok"
            )

        self.status_text.setText(f"● {text}")
        self.status_text.setProperty("state", state)

        self.repolish(self.status_text)

    def database_error(self, error):

        self.set_status("Ошибка базы данных")

        print("[DATABASE ERROR]", error)

    # ------------------------------------------------------------
    # ЗАКРЫТИЕ
    # ------------------------------------------------------------

    def stop_thread(self, thread, timeout=3000):

        if thread is None:
            return

        if thread.isRunning() and not thread.wait(timeout):
            thread.terminate()
            thread.wait(1000)

    def closeEvent(self, event):

        self.voice_enabled = False

        self.stop_speaking()

        self.stats_worker.stop()

        if self.speech:
            self.speech.stop_listening()
            self.stop_thread(self.speech)

        self.stop_thread(self.stats_worker)
        self.stop_thread(self.ai_worker)
        self.stop_thread(self.warmup_worker)
        self.stop_thread(self.speak_worker)
        self.stop_thread(self.folder_worker)

        self.db.close()

        event.accept()


def main():

    app = QApplication(sys.argv)

    font = QFont("Segoe UI")
    font.setPixelSize(14)
    app.setFont(font)

    window = JarvisWindow()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":

    try:
        main()

    except Exception:

        traceback.print_exc()

        input("Нажми Enter для выхода...")
