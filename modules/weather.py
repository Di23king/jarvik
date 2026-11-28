# -*- coding: utf-8 -*-
"""
Погода через Open-Meteo (бесплатно, ключ не нужен).
Нужен интернет. Вызывать только из фонового потока.
"""

import re

import requests

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

TIMEOUT = 8

WEATHER_CODES = {
    0: "ясно", 1: "в основном ясно", 2: "переменная облачность",
    3: "пасмурно", 45: "туман", 48: "изморозь",
    51: "лёгкая морось", 53: "морось", 55: "сильная морось",
    56: "ледяная морось", 57: "ледяная морось",
    61: "небольшой дождь", 63: "дождь", 65: "сильный дождь",
    66: "ледяной дождь", 67: "ледяной дождь",
    71: "небольшой снег", 73: "снег", 75: "сильный снегопад",
    77: "снежная крупа", 80: "небольшие ливни", 81: "ливни",
    82: "сильные ливни", 85: "снежные заряды",
    86: "сильные снежные заряды", 95: "гроза",
    96: "гроза с градом", 99: "сильная гроза с градом",
}

IGNORED_WORDS = {
    "завтра", "сегодня", "сейчас", "на", "улице", "у", "нас", "там",
    "пожалуйста",
}


def parse_weather_request(argument):
    """Из фразы получает (город или '', нужен ли прогноз на завтра)."""

    text = str(argument).lower().replace("ё", "е")

    tomorrow = "завтра" in text

    tail = text.split("погод", 1)[-1]
    tail = re.sub(r"^[а-я]*\s*", "", tail, count=1)  # хвост слова «погода»

    words = [w for w in tail.split() if w not in IGNORED_WORDS]
    cleaned = " ".join(words)

    match = re.match(r"^(?:в|во)\s+(.+)$", cleaned)

    city = match.group(1).strip() if match else ""

    return city, tomorrow


def city_variants(name):
    """
    Названия города из падежа в именительный: Москве -> Москва.
    Сначала пробуем догадки, последним — слово как есть.
    """

    words = name.strip().split()

    if not words:
        return []

    last = words[-1]
    head = " ".join(words[:-1])

    heads = [head]

    if head:
        # «нижнем новгороде» -> «нижний новгород»
        for pattern, repl in (
            (r"ем\b", "ий"), (r"ом\b", "ый"),
            (r"ой\b", "ая"), (r"ей\b", "ая"),
        ):
            changed = re.sub(pattern, repl, head)

            if changed != head and changed not in heads:
                heads.append(changed)

    guesses = []

    if last.endswith("е"):
        guesses += [last[:-1] + "а", last[:-1] + "я", last[:-1], last[:-1] + "ь"]

    elif last.endswith("и"):
        guesses += [last[:-1] + "ь", last[:-1] + "я", last[:-1] + "а"]

    elif last.endswith("у"):
        guesses += [last[:-1] + "а"]

    guesses.append(last)

    result = []

    for prefix in heads:
        for item in guesses:
            variant = (prefix + " " + item).strip()

            if variant not in result:
                result.append(variant)

    return result[:8]


def find_city(name):
    """Возвращает (название, широта, долгота) или None."""

    for variant in city_variants(name):

        response = requests.get(
            GEO_URL,
            params={
                "name": variant,
                "count": 1,
                "language": "ru",
                "format": "json",
            },
            timeout=TIMEOUT
        )

        response.raise_for_status()

        results = response.json().get("results") or []

        if results:
            item = results[0]
            return item.get("name", variant), item["latitude"], item["longitude"]

    return None


def degrees_text(value):
    """5 -> «плюс 5 градусов», -3 -> «минус 3 градуса»."""

    number = int(round(value))
    absolute = abs(number)

    if absolute % 100 in (11, 12, 13, 14):
        word = "градусов"
    elif absolute % 10 == 1:
        word = "градус"
    elif absolute % 10 in (2, 3, 4):
        word = "градуса"
    else:
        word = "градусов"

    if number > 0:
        sign = "плюс "
    elif number < 0:
        sign = "минус "
    else:
        sign = ""

    return f"{sign}{absolute} {word}"


def get_weather(argument, default_city=""):
    """Текст с погодой для города из фразы или города по умолчанию."""

    city_name, tomorrow = parse_weather_request(argument)

    city_name = city_name or (default_city or "").strip()

    if not city_name:
        return {
            "success": False,
            "response": (
                "Скажите город: например, погода в Москве. "
                "Или задайте свой город в настройках, вкладка «Система»."
            )
        }

    try:
        found = find_city(city_name)

        if found is None:
            return {
                "success": False,
                "response": f"Не нашёл город «{city_name}»."
            }

        title, latitude, longitude = found

        response = requests.get(
            FORECAST_URL,
            params={
                "latitude": latitude,
                "longitude": longitude,
                "current": (
                    "temperature_2m,apparent_temperature,"
                    "weather_code,wind_speed_10m"
                ),
                "daily": (
                    "weather_code,temperature_2m_max,"
                    "temperature_2m_min,precipitation_probability_max"
                ),
                "wind_speed_unit": "ms",
                "timezone": "auto",
                "forecast_days": 2,
            },
            timeout=TIMEOUT
        )

        response.raise_for_status()
        data = response.json()

        daily = data["daily"]
        day = 1 if tomorrow else 0

        low = degrees_text(daily["temperature_2m_min"][day])
        high = degrees_text(daily["temperature_2m_max"][day])
        rain = daily.get("precipitation_probability_max", [None, None])[day]
        day_sky = WEATHER_CODES.get(daily["weather_code"][day], "")

        if tomorrow:
            text = f"{title}, завтра: {day_sky}, от {low} до {high}."

        else:
            current = data["current"]

            sky = WEATHER_CODES.get(current["weather_code"], "")

            text = (
                f"{title}, сейчас {degrees_text(current['temperature_2m'])}, "
                f"{sky}, ощущается как "
                f"{degrees_text(current['apparent_temperature'])}, "
                f"ветер {round(current['wind_speed_10m'])} метров в секунду. "
                f"Сегодня от {low} до {high}."
            )

        if rain is not None:
            text += f" Вероятность осадков {int(rain)} процентов."

        return {"success": True, "response": text}

    except requests.RequestException:
        return {
            "success": False,
            "response": "Не удалось узнать погоду: нет связи с интернетом."
        }

    except (KeyError, ValueError, IndexError) as error:
        return {
            "success": False,
            "response": f"Не удалось разобрать ответ сервиса погоды: {error}"
        }
