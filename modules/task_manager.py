import re

# Порядок важен: берётся первое совпавшее правило.
# Специальные «открой ...» стоят выше общего open_app,
# иначе «открой список процессов» запустит программу.
COMMAND_PATTERNS = {
    "processes": [
        r"^(?:список процессов|какие процессы запущены|покажи процессы|открой список процессов)$",
    ],
    "system_info": [
        r"^(?:информация о системе|характеристики компьютера|состояние компьютера|информация о компьютере)$",
    ],
    "open_website": [
        r"^(?:открой сайт|зайди на сайт|перейди на сайт)\s+(.+)$",
    ],
    "web_search": [
        r"^(?:найди|поищи|ищи|загугли|погугли)\s+(?:в\s+)?((?:гугле|гугл|google|яндексе|яндекс|yandex|интернете|интернет|сети)(?:\s+.*)?)$",
        r"^(?:загугли|погугли)\s+(.+)$",
    ],
    "search_files": [
        r"^(?:найди файл|найди файлы|поищи файл|поищи файлы)\s*(.*)$",
    ],
    "search_folders": [
        r"^(?:найди папку|найди папки|найди каталог|поищи папку|поищи папки)\s*(.*)$",
    ],
    "lock_pc": [
        r"^(?:заблокируй компьютер|заблокируй пк|заблокируй систему)$",
    ],
    "sleep_pc": [
        r"^(?:переведи компьютер в сон|усыпи компьютер|режим сна)$",
    ],
    "shutdown_pc": [
        r"^(?:выключи компьютер|выключи пк|заверши работу компьютера)$",
    ],
    "restart_pc": [
        r"^(?:перезагрузи компьютер|перезагрузи пк|перезапусти компьютер)$",
    ],
    "cancel_shutdown": [
        r"^(?:отмени|отмена|прекрати|останови)\s+(?:выключение|выключения|перезагрузку|перезагрузки|завершение работы)(?:\s+компьютера)?$",
        r"^не\s+выключай\s+(?:компьютер|пк)$",
    ],
    "stop": [
        r"^(?:стоп|отмена|отмени)$",
    ],
    "help": [
        r"^(?:(?:скажи|покажи|расскажи|напомни)\s+)?какие\s+(?:у\s+тебя\s+)?команды(?:\s+ты)?(?:\s+(?:умеешь|знаешь|можешь|понимаешь))?(?:\s+выполнять)?$",
        r"^(?:(?:скажи|покажи|расскажи)\s+)?(?:список\s+команд|справка|помощь|help)$",
        r"^(?:а\s+)?что\s+ты\s+(?:умеешь|можешь)(?:\s+делать)?$",
        r"^команды$",
    ],
    # Новые команды. «закрой окно/вкладку» сюда не попадают:
    # их обрабатывают window_manager и browser_control.
    "close_app": [
        r"^(?:закрой|закрыть)\s+(?!(?:окно|вкладку|это окно|текущее окно)$)(.+)$",
    ],
    "volume_set": [
        r"^((?:(?:сделай|поставь|установи)\s+)?(?:громкость|звук)\s+(?:на\s+|до\s+)?.+)$",
        r"^((?:(?:сделай|прибавь|убавь)\s+)?(?:громче|тише)\s+на\s+.+)$",
        r"^((?:увеличь|уменьши|прибавь|убавь)\s+громкость\s+на\s+.+)$",
    ],
    "screenshot": [
        r"^(?:(?:сделай|сними|сделать)\s+)?(?:скриншот|скрин|снимок экрана)(?:\s+экрана)?$",
    ],
    "weather": [
        r"^((?:(?:какая|скажи|покажи|узнай|расскажи)\s+)?(?:мне\s+)?(?:сегодня\s+|завтра\s+|сейчас\s+)?погод\w*(?:\s.*)?)$",
    ],
    # Общее правило «открой/запусти/включи ...» — самым последним.
    "open_app": [
        r"^(?:открой|запусти|включи)\s+(.+)$",
    ],
}

def normalize_command(text):
    if not isinstance(text, str):
        return ""

    text = text.lower().strip()
    text = text.replace("ё", "е")
    text = re.sub(r"\s+", " ", text)

    return text

def extract_argument(text, pattern):
    match = re.search(pattern, text, re.IGNORECASE)

    if not match:
        return ""

    if match.lastindex:
        return match.group(1).strip()

    return ""

def recognize_command(text):
    normalized = normalize_command(text)

    if not normalized:
        return {
            "type": "empty",
            "argument": "",
            "recognized": False,
        }

    for command_type, patterns in COMMAND_PATTERNS.items():
        for pattern in patterns:
            argument = extract_argument(normalized, pattern)

            if re.match(pattern, normalized, re.IGNORECASE):
                return {
                    "type": command_type,
                    "argument": argument,
                    "recognized": True,
                }

    return {
        "type": "chat",
        "argument": normalized,
        "recognized": False,
    }

def is_command(text):
    result = recognize_command(text)
    return result["recognized"]

def get_command_type(text):
    return recognize_command(text)["type"]

def get_command_argument(text):
    return recognize_command(text)["argument"]

def format_command_result(result):
    if not isinstance(result, dict):
        return str(result)

    if result.get("success"):
        return result.get("response", "Команда выполнена")

    return result.get("response", "Не удалось выполнить команду")
