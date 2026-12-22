"""Погода через открытые API Open-Meteo — без ключей и без регистрации.

Модуль даёт Мие компактный прогноз, пригодный для озвучки, и не тянет новых
зависимостей: только стандартная библиотека и уже установленный ``requests``.

Публичный контракт
------------------
* ``WeatherError(RuntimeError)`` — единственное исключение модуля: сеть, таймаут,
  HTTP-статус, битый JSON, пустой геокодинг и т.п. превращаются в понятный
  русский текст (сырые исключения наружу не выходят, исходник — в ``__cause__``).
* ``describe_code(code)`` / ``WMO_DESCRIPTIONS`` — русские описания кодов WMO.
* ``geocode_city(city, *, session=None, timeout=8.0)`` →
  ``{"name", "country", "latitude", "longitude", "timezone"}``.
* ``fetch_forecast(latitude, longitude, days=3, *, session=None, timeout=8.0)`` →
  ``{"current", "daily", "timezone", "updated"}`` (дни приводятся к 1..7).
* ``get_weather(city="", days=2, *, session=None, timeout=8.0,
  use_cache=True, now_fn=None)`` → ``{"city", "country", "current", "daily",
  "updated", "source"}``. Пустой город — «Москва», дни зажимаются в 1..7,
  ответы кэшируются в памяти на 600 секунд (TTL, потокобезопасно).
* ``format_weather(data)`` → короткий русский прогноз (2–5 предложений).
* ``weather_answer(city="", days=2, **kwargs)`` → ``get_weather`` + ``format_weather``.
* ``best_window(city="", *, hours=3, session=None, timeout=8.0, use_cache=True,
  now_fn=None)`` → ближайшее сухое светлое окно ``{"city", "start", "end",
  "hours", "description", "max_precipitation_probability"}`` или ``None``.
* ``window_answer(city="", hours=3, **kwargs)`` → готовая фраза про окно для
  прогулки (или «сухого окна … не нашлось»).
* ``sun_times(city="", *, session=None, timeout=8.0, use_cache=True,
  now_fn=None)`` → ``{"city", "date", "sunrise", "sunset",
  "daylight_seconds"}`` (сегодняшние восход/закат по Open-Meteo).
* ``sun_answer(city="", **kwargs)`` → короткая фраза про восход, закат и
  долготу дня.
* ``clear_cache()`` — сбросить кэш (тесты, смена настроек).

Кэш
---
Ключ — ``(city.casefold(), days)`` после нормализации (город по умолчанию,
clamp дней). ``use_cache=False`` полностью обходит кэш: не читает и не пишет.
``now_fn`` (вызываемый объект без аргументов) — часы для TTL; по умолчанию
``time.monotonic``. Он нужен, чтобы проверять истечение 600 секунд без сна.

Погодные окна
-------------
``best_window`` запрашивает у Open-Meteo почасовой прогноз
(``temperature_2m, precipitation_probability, precipitation, weather_code``)
на 3 дня с ``timezone=auto``. Сухой час — вероятность осадков строго меньше
40%, код WMO не из «мокрых» (51–67, 71–77, 80–86, 95–99) и осадки не больше
0.2 мм. Светлое время — с 08:00 до 21:00 по локальному времени прогноза
(простое правило, без sunrise/sunset). Окно — непрерывные ``hours`` часов
(1..8) подряд; берётся самое раннее, начиная с ближайшего полного часа.
Прошедшие часы отбрасываются по ``now_fn`` (по умолчанию ``time.time``,
секунды Unix epoch; для TTL кэша — те же часы). Если окна нет — ``None``;
сеть/статус/JSON ломаются так же, как у ``get_weather`` (``WeatherError``).
У окон свой кэш в памяти (TTL 600 с, ключ ``(city.casefold(), hours)``),
``clear_cache()`` чистит и его.

Приватность и логи
------------------
В логи попадают только этап («поиск города» / «прогноз») и тип ошибки или
HTTP-статус. Названия городов, координаты, параметры запросов, тела ответов и
тексты исключений не логируются. Ошибки для пользователя — по-русски.

Тесты используют только фейковую ``session`` с методом
``get(url, params, timeout) -> response``; реальная сеть не нужна.
"""
from __future__ import annotations

import copy
import logging
import math
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import requests

log = logging.getLogger("weather")

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
SOURCE = "open-meteo.com"
DEFAULT_CITY = "Москва"

CACHE_TTL = 600.0
MIN_DAYS = 1
MAX_DAYS = 7
DEFAULT_TIMEOUT = 8.0

UNKNOWN_DESCRIPTION = "неизвестно"

# Коды погоды WMO (https://open-meteo.com/en/docs — Weather variable documentation).
# Тексты короткие, в нижнем регистре и без точки: они вставляются в предложение
# как есть, например «облачно» или «небольшой снег».
WMO_DESCRIPTIONS: dict[int, str] = {
    0: "ясно",
    1: "преимущественно ясно",
    2: "переменная облачность",
    3: "облачно",
    45: "туман",
    48: "туман с изморозью",
    51: "слабая морось",
    53: "морось",
    55: "сильная морось",
    56: "слабая ледяная морось",
    57: "ледяная морось",
    61: "небольшой дождь",
    63: "дождь",
    65: "сильный дождь",
    66: "небольшой ледяной дождь",
    67: "сильный ледяной дождь",
    71: "небольшой снег",
    73: "снег",
    75: "сильный снег",
    77: "снежная крупа",
    80: "небольшой ливневый дождь",
    81: "ливневый дождь",
    82: "сильный ливневый дождь",
    85: "небольшой снегопад",
    86: "сильный снегопад",
    95: "гроза",
    96: "гроза с небольшим градом",
    99: "гроза с сильным градом",
}

# Поля, которые запрашиваем у Open-Meteo. Списки строковые — так их ждёт API.
_CURRENT_FIELDS = (
    "temperature_2m,apparent_temperature,relative_humidity_2m,"
    "wind_speed_10m,weather_code"
)
_DAILY_FIELDS = (
    "weather_code,temperature_2m_max,temperature_2m_min,"
    "precipitation_probability_max,sunrise,sunset"
)

_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})")

# --------------------------------------------------------------------------- #
# ошибки и логирование
# --------------------------------------------------------------------------- #


class WeatherError(RuntimeError):
    """Понятная пользователю ошибка получения погоды (текст — по-русски)."""


def _log_failure(what: str, detail: str) -> None:
    """В лог — только этап и тип ошибки/статус, без городов, координат и тел."""
    log.warning("weather: %s — %s", what, detail)


def _http_message(status: int) -> str:
    if status == 429:
        return "сервис погоды временно ограничил запросы (HTTP 429) — попробуй чуть позже"
    if status >= 500:
        return f"сервис погоды временно недоступен (HTTP {status}) — попробуй позже"
    return f"сервис погоды отклонил запрос (HTTP {status})"


def _client(session: Any) -> Any:
    """Сессия для запросов: переданная (в тестах — фейк) или модуль requests."""
    return session if session is not None else requests


def _request_json(
    client: Any,
    url: str,
    params: dict[str, Any],
    timeout: float,
    what: str,
) -> dict[str, Any]:
    """GET + JSON с русскими ошибками вместо сырых исключений.

    От response нужны только ``status_code`` и ``json()`` — этого достаточно
    и настоящему ``requests.Response``, и простым фейкам из тестов.
    """
    try:
        response = client.get(url, params=params, timeout=timeout)
    except (requests.RequestException, TimeoutError, OSError) as exc:
        _log_failure(what, f"сетевая ошибка ({type(exc).__name__})")
        raise WeatherError(
            f"не удалось связаться с сервисом погоды ({what}) — проверь интернет-соединение"
        ) from exc

    raw_status = getattr(response, "status_code", 200)
    try:
        status = int(raw_status)
    except (TypeError, ValueError):
        status = 200
    if status >= 400:
        _log_failure(what, f"HTTP {status}")
        raise WeatherError(_http_message(status))

    try:
        data = response.json()
    except (ValueError, TypeError, requests.RequestException) as exc:
        _log_failure(what, f"некорректный JSON ({type(exc).__name__})")
        raise WeatherError(
            "сервис погоды вернул некорректный ответ — попробуй позже"
        ) from exc
    if not isinstance(data, dict):
        _log_failure(what, f"неожиданный формат ответа ({type(data).__name__})")
        raise WeatherError("сервис погоды вернул ответ неожиданного формата")
    return data


# --------------------------------------------------------------------------- #
# маленькие нормализаторы значений
# --------------------------------------------------------------------------- #


def _as_float(value: Any) -> float | None:
    """Число из JSON или None; bool, NaN/∞ и мусор отбрасываются."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    if number is None:
        return None
    return int(round(number))


def _clamp_days(days: Any, default: int = 2) -> int:
    """Привести число дней к 1..7; нечисловое значение → default."""
    try:
        value = int(days)
    except (TypeError, ValueError):
        value = default
    return max(MIN_DAYS, min(MAX_DAYS, value))


def _clean_city(city: Any) -> str:
    """Убрать лишние пробелы и кавычки/знаки по краям названия города."""
    if city is None:
        return ""
    text = " ".join(str(city).split())
    return text.strip("«»\"'.,!?;:")


def _at(values: list[Any], index: int) -> Any:
    return values[index] if 0 <= index < len(values) else None


def _column(raw: dict[str, Any], key: str) -> list[Any]:
    value = raw.get(key)
    return value if isinstance(value, list) else []


def _iso_now() -> str:
    """Текущее местное время с часовым поясом в формате ISO 8601."""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# описания кодов WMO
# --------------------------------------------------------------------------- #


def describe_code(code: Any) -> str:
    """Русское описание кода погоды WMO; для неизвестного кода — «неизвестно»."""
    number = _as_float(code)
    if number is None:
        return UNKNOWN_DESCRIPTION
    return WMO_DESCRIPTIONS.get(int(round(number)), UNKNOWN_DESCRIPTION)


# --------------------------------------------------------------------------- #
# геокодинг
# --------------------------------------------------------------------------- #


def geocode_city(
    city: str,
    *,
    session: Any = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Найти город через geocoding-api.open-meteo.com.

    Возвращает ``{"name", "country", "latitude", "longitude", "timezone"}``.
    Пустое название и город без результатов — ``WeatherError`` по-русски.
    """
    query = _clean_city(city)
    if not query:
        raise WeatherError("не указан город для поиска")
    params = {"name": query, "count": 1, "language": "ru", "format": "json"}
    data = _request_json(_client(session), GEOCODING_URL, params, timeout, "поиск города")

    results = data.get("results")
    if not isinstance(results, list) or not results:
        log.info("weather: поиск города — результатов нет")
        shown = query if len(query) <= 60 else query[:57] + "…"
        raise WeatherError(f"город «{shown}» не найден — проверь название")
    first = results[0]
    if not isinstance(first, dict):
        _log_failure("поиск города", "неожиданный формат результата")
        raise WeatherError("сервис геокодинга вернул неполные данные — попробуй позже")

    latitude = _as_float(first.get("latitude"))
    longitude = _as_float(first.get("longitude"))
    if (
        latitude is None
        or longitude is None
        or not (-90.0 <= latitude <= 90.0)
        or not (-180.0 <= longitude <= 180.0)
    ):
        _log_failure("поиск города", "в результате нет корректных координат")
        raise WeatherError("сервис геокодинга вернул неполные данные — попробуй позже")

    name = str(first.get("name") or query).strip() or query
    country = str(first.get("country") or "").strip()
    timezone_name = str(first.get("timezone") or "auto").strip() or "auto"
    return {
        "name": name,
        "country": country,
        "latitude": latitude,
        "longitude": longitude,
        "timezone": timezone_name,
    }


# --------------------------------------------------------------------------- #
# прогноз по координатам
# --------------------------------------------------------------------------- #


def fetch_forecast(
    latitude: Any,
    longitude: Any,
    days: int = 3,
    *,
    session: Any = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Запросить прогноз Open-Meteo по координатам и нормализовать его.

    Возвращает ``{"current", "daily", "timezone", "updated"}``; элементы
    ``current`` и ``daily`` — ровно те же словари, что попадают в результат
    ``get_weather``. ``days`` зажимается в 1..7; если API вернул меньше дней,
    возвращается столько, сколько есть.
    """
    lat = _as_float(latitude)
    lon = _as_float(longitude)
    if (
        lat is None
        or lon is None
        or not (-90.0 <= lat <= 90.0)
        or not (-180.0 <= lon <= 180.0)
    ):
        raise WeatherError("некорректные координаты для прогноза погоды")
    day_count = _clamp_days(days, default=3)
    params: dict[str, Any] = {
        "latitude": lat,
        "longitude": lon,
        "current": _CURRENT_FIELDS,
        "daily": _DAILY_FIELDS,
        "timezone": "auto",
        "forecast_days": day_count,
        "wind_speed_unit": "ms",
    }
    data = _request_json(_client(session), FORECAST_URL, params, timeout, "прогноз")

    current_raw = data.get("current")
    if not isinstance(current_raw, dict):
        _log_failure("прогноз", "в ответе нет текущей погоды")
        raise WeatherError("сервис погоды вернул неполные данные — нет текущей погоды")
    daily_raw = data.get("daily")
    if not isinstance(daily_raw, dict):
        _log_failure("прогноз", "в ответе нет прогноза по дням")
        raise WeatherError("сервис погоды вернул неполные данные — нет прогноза по дням")
    times = daily_raw.get("time")
    if not isinstance(times, list) or not times:
        _log_failure("прогноз", "в ответе нет дат прогноза")
        raise WeatherError("сервис погоды вернул неполные данные — нет дат прогноза")

    codes = _column(daily_raw, "weather_code")
    tmaxs = _column(daily_raw, "temperature_2m_max")
    tmins = _column(daily_raw, "temperature_2m_min")
    probs = _column(daily_raw, "precipitation_probability_max")
    sunrises = _column(daily_raw, "sunrise")
    sunsets = _column(daily_raw, "sunset")

    daily: list[dict[str, Any]] = []
    for index, raw_date in enumerate(times[:day_count]):
        code = _as_int(_at(codes, index))
        daily.append(
            {
                "date": str(raw_date or ""),
                "description": describe_code(code),
                "code": code,
                "tmin": _as_float(_at(tmins, index)),
                "tmax": _as_float(_at(tmaxs, index)),
                "precipitation_probability": _as_int(_at(probs, index)),
                "sunrise": str(_at(sunrises, index) or ""),
                "sunset": str(_at(sunsets, index) or ""),
            }
        )
    if not daily:
        _log_failure("прогноз", "после ограничения дней список пуст")
        raise WeatherError("сервис погоды не вернул прогноз на запрошенные дни")

    current_code = _as_int(current_raw.get("weather_code"))
    current = {
        "temp": _as_float(current_raw.get("temperature_2m")),
        "feels_like": _as_float(current_raw.get("apparent_temperature")),
        "humidity": _as_int(current_raw.get("relative_humidity_2m")),
        "wind_speed": _as_float(current_raw.get("wind_speed_10m")),
        "description": describe_code(current_code),
        "code": current_code,
        "time": str(current_raw.get("time") or ""),
    }
    timezone_name = str(data.get("timezone") or "").strip()
    return {
        "current": current,
        "daily": daily,
        "timezone": timezone_name,
        "updated": _iso_now(),
    }


# --------------------------------------------------------------------------- #
# кэш и главная функция
# --------------------------------------------------------------------------- #

# (city.casefold(), days) -> (момент записи по часам TTL, снимок результата)
_CACHE: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}
# (city.casefold(), hours) -> (момент записи, результат окна или None)
_WINDOW_CACHE: dict[tuple[str, int], tuple[float, dict[str, Any] | None]] = {}
# city.casefold() -> (момент записи, восход/закат)
_SUN_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = threading.RLock()


def clear_cache() -> None:
    """Полностью очистить кэш прогнозов, погодных окон и солнца (тесты, настройки)."""
    with _CACHE_LOCK:
        _CACHE.clear()
        _WINDOW_CACHE.clear()
        _SUN_CACHE.clear()


def _prune_cache(now: float) -> None:
    """Убрать истёкшие записи; вызывается под ``_CACHE_LOCK``."""
    expired = [
        key for key, (stamp, _payload) in _CACHE.items() if now - stamp >= CACHE_TTL
    ]
    for key in expired:
        _CACHE.pop(key, None)


def _prune_window_cache(now: float) -> None:
    """Убрать истёкшие окна; вызывается под ``_CACHE_LOCK``."""
    expired = [
        key for key, (stamp, _payload) in _WINDOW_CACHE.items() if now - stamp >= CACHE_TTL
    ]
    for key in expired:
        _WINDOW_CACHE.pop(key, None)


def _prune_sun_cache(now: float) -> None:
    """Убрать истёкшие записи солнца; вызывается под ``_CACHE_LOCK``."""
    expired = [
        key for key, (stamp, _payload) in _SUN_CACHE.items() if now - stamp >= CACHE_TTL
    ]
    for key in expired:
        _SUN_CACHE.pop(key, None)


def get_weather(
    city: str = "",
    days: int = 2,
    *,
    session: Any = None,
    timeout: float = 8.0,
    use_cache: bool = True,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Собрать погоду: геокодинг → прогноз → нормализованный словарь.

    Пустой ``city`` → «Москва»; ``days`` зажимается в 1..7. Результат::

        {"city", "country",
         "current": {"temp", "feels_like", "humidity", "wind_speed",
                     "description", "code", "time"},
         "daily": [{"date", "description", "code", "tmin", "tmax",
                    "precipitation_probability", "sunrise", "sunset"}, ...],
         "updated", "source": "open-meteo.com"}

    Кэш в памяти живёт ``CACHE_TTL`` секунд; ключ — ``(city.casefold(), days)``
    после нормализации. ``use_cache=False`` не читает и не пишет кэш.
    ``now_fn`` подменяет часы TTL (по умолчанию ``time.monotonic``), чтобы
    проверять истечение без сна. Возвращаются копии, менять их безопасно.
    """
    city_name = _clean_city(city) or DEFAULT_CITY
    day_count = _clamp_days(days, default=2)
    key = (city_name.casefold(), day_count)
    clock = now_fn if now_fn is not None else time.monotonic

    if use_cache:
        now = float(clock())
        with _CACHE_LOCK:
            entry = _CACHE.get(key)
            if entry is not None:
                stored_at, cached = entry
                if now - stored_at < CACHE_TTL:
                    log.debug("weather: кэш — дней %s", day_count)
                    return copy.deepcopy(cached)
                _CACHE.pop(key, None)

    place = geocode_city(city_name, session=session, timeout=timeout)
    forecast = fetch_forecast(
        place["latitude"],
        place["longitude"],
        day_count,
        session=session,
        timeout=timeout,
    )
    data: dict[str, Any] = {
        "city": place["name"],
        "country": place["country"],
        "current": forecast["current"],
        "daily": forecast["daily"],
        "updated": _iso_now(),
        "source": SOURCE,
    }

    if use_cache:
        stored_now = float(clock())
        with _CACHE_LOCK:
            _prune_cache(stored_now)
            _CACHE[key] = (stored_now, copy.deepcopy(data))
    return copy.deepcopy(data)


# --------------------------------------------------------------------------- #
# человекочитаемый прогноз для озвучки
# --------------------------------------------------------------------------- #


def _round_half_away(value: float) -> int:
    """Округление половин от нуля (2.5 → 3, -2.5 → -3), без «-0»."""
    if value >= 0:
        number = int(math.floor(value + 0.5))
    else:
        number = int(math.ceil(value - 0.5))
    return number


def _fmt_deg(value: Any) -> str:
    """Температура целыми градусами: ``-4°``, ``0°``, ``12°``."""
    number = _as_float(value)
    if number is None:
        return ""
    rounded = _round_half_away(number)
    if rounded == 0:
        rounded = 0
    return f"{rounded}°"


def _fmt_wind(value: Any) -> str:
    """Скорость ветра по-русски: ``4,5 м/с``, ``5 м/с``."""
    number = _as_float(value)
    if number is None:
        return ""
    text = f"{number:.1f}".replace(".", ",")
    if text.endswith(",0"):
        text = text[:-2]
    if text == "-0":
        text = "0"
    return f"{text} м/с"


def _short_date(value: Any) -> str:
    """ISO-дата ``2026-12-21`` → ``21.12``; нераспознанное — как есть."""
    text = str(value or "").strip()
    match = _ISO_DATE_RE.match(text)
    if match:
        return f"{int(match.group(3)):02d}.{int(match.group(2)):02d}"
    return text


def _day_label(index: int, day: dict[str, Any]) -> str:
    short = _short_date(day.get("date"))
    if index == 0:
        return f"Сегодня, {short}" if short else "Сегодня"
    if index == 1:
        return f"Завтра, {short}" if short else "Завтра"
    return short or f"день {index + 1}"


def _entry_description(entry: dict[str, Any]) -> str:
    """Описание из словаря, иначе по коду; «неизвестно» не произносим."""
    text = str(entry.get("description") or "").strip()
    if not text or text.casefold() == UNKNOWN_DESCRIPTION:
        text = describe_code(entry.get("code"))
    if not text or text.casefold() == UNKNOWN_DESCRIPTION:
        return ""
    return text


def _temp_range(day: dict[str, Any]) -> str:
    low = _as_float(day.get("tmin"))
    high = _as_float(day.get("tmax"))
    if low is not None and high is not None:
        return f"от {_fmt_deg(low)} до {_fmt_deg(high)}"
    if high is not None:
        return f"до {_fmt_deg(high)}"
    if low is not None:
        return f"от {_fmt_deg(low)}"
    return ""


def _probability(day: dict[str, Any]) -> int | None:
    value = _as_int(day.get("precipitation_probability"))
    if value is None:
        return None
    return max(0, min(100, value))


def _format_day(index: int, day: dict[str, Any]) -> str:
    """Короткая строка дня: «Сегодня, 21.12: от -6° до -1°, облачно, …»."""
    parts: list[str] = []
    temperature = _temp_range(day)
    if temperature:
        parts.append(temperature)
    description = _entry_description(day)
    if description:
        parts.append(description)
    probability = _probability(day)
    if probability is not None:
        parts.append(f"вероятность осадков {probability}%")
    if not parts:
        return ""
    return f"{_day_label(index, day)}: " + ", ".join(parts)


def _format_later_day(index: int, day: dict[str, Any]) -> str:
    """День из хвоста прогноза: «23.12 — от -2° до 0°, дождь, осадки 60%»."""
    parts: list[str] = []
    temperature = _temp_range(day)
    if temperature:
        parts.append(temperature)
    description = _entry_description(day)
    if description:
        parts.append(description)
    probability = _probability(day)
    if probability is not None:
        parts.append(f"осадки {probability}%")
    if not parts:
        return ""
    label = _short_date(day.get("date")) or f"день {index + 1}"
    return f"{label} — " + ", ".join(parts)


def format_weather(data: dict[str, Any]) -> str:
    """Собрать компактный русский прогноз (2–5 предложений) для озвучки.

    Первое предложение — город, текущая температура, «ощущается как» и
    описание; второе — влажность и ветер; затем «Сегодня» (min…max,
    вероятность осадков), «Завтра» при наличии второго дня и одной фразой
    «Далее: …» остальные дни (если их больше двух). Даты — ``дд.мм``.
    Отсутствующие поля просто пропускаются, без ``None`` и «неизвестно».
    """
    if not isinstance(data, dict):
        raise WeatherError("нет данных о погоде")
    city = str(data.get("city") or "").strip()
    current_raw = data.get("current")
    current: dict[str, Any] = current_raw if isinstance(current_raw, dict) else {}
    daily_raw = data.get("daily")
    daily = (
        [item for item in daily_raw if isinstance(item, dict)]
        if isinstance(daily_raw, list)
        else []
    )

    sentences: list[str] = []
    city_spoken = False

    temperature = _as_float(current.get("temp"))
    feels_like = _as_float(current.get("feels_like"))
    description = _entry_description(current)
    now_bits: list[str] = []
    if temperature is not None:
        now_bits.append(_fmt_deg(temperature))
    if feels_like is not None:
        now_bits.append(f"ощущается как {_fmt_deg(feels_like)}")
    if description:
        now_bits.append(description)
    if now_bits:
        if city:
            sentences.append(f"{city}: сейчас " + ", ".join(now_bits) + ".")
            city_spoken = True
        else:
            sentences.append("Сейчас " + ", ".join(now_bits) + ".")

    humidity = _as_int(current.get("humidity"))
    wind_speed = _as_float(current.get("wind_speed"))
    comfort_bits: list[str] = []
    if humidity is not None:
        comfort_bits.append(f"влажность {max(0, min(100, humidity))}%")
    if wind_speed is not None:
        comfort_bits.append(f"ветер {_fmt_wind(wind_speed)}")
    if comfort_bits:
        phrase = ", ".join(comfort_bits)
        sentences.append(phrase[0].upper() + phrase[1:] + ".")

    today = _format_day(0, daily[0]) if daily else ""
    if today:
        sentences.append(today + ".")
    tomorrow = _format_day(1, daily[1]) if len(daily) >= 2 else ""
    if tomorrow:
        sentences.append(tomorrow + ".")
    later = [
        clause
        for clause in (_format_later_day(i, daily[i]) for i in range(2, len(daily)))
        if clause
    ]
    if later:
        sentences.append("Далее: " + "; ".join(later) + ".")

    if not sentences:
        raise WeatherError("нет данных о погоде")
    if city and not city_spoken:
        sentences.insert(0, f"Погода: {city}.")
    return " ".join(sentences)


def weather_answer(city: str = "", days: int = 2, **kwargs: Any) -> str:
    """Готовый ответ для голоса/чата: ``format_weather(get_weather(...))``.

    Все дополнительные аргументы (``session``, ``timeout``, ``use_cache``,
    ``now_fn``) уходят в ``get_weather``. Ошибки — ``WeatherError``.
    """
    return format_weather(get_weather(city, days, **kwargs))


# --------------------------------------------------------------------------- #
# погодные окна: когда лучше выйти гулять
# --------------------------------------------------------------------------- #

WET_WMO_CODES: frozenset[int] = frozenset(
    list(range(51, 68)) + list(range(71, 78)) + list(range(80, 87)) + list(range(95, 100))
)
DAYLIGHT_START_HOUR = 8
DAYLIGHT_END_HOUR = 21
DRY_PROBABILITY_LIMIT = 40          # вероятность осадков строго меньше 40 %
DRY_PRECIPITATION_LIMIT = 0.2       # мм за час; None в ответе не мешает
MIN_WINDOW_HOURS = 1
MAX_WINDOW_HOURS = 8
DEFAULT_WINDOW_HOURS = 3
_WINDOW_DAYS = 3
_HOURLY_FIELDS = "temperature_2m,precipitation_probability,precipitation,weather_code"


def _clamp_window_hours(value: Any, default: int = DEFAULT_WINDOW_HOURS) -> int:
    """Длина окна 1..8 часов; нечисловое значение → default."""
    try:
        hours = int(value)
    except (TypeError, ValueError):
        hours = default
    return max(MIN_WINDOW_HOURS, min(MAX_WINDOW_HOURS, hours))


def _plural_hours(number: int) -> str:
    value = abs(int(number))
    if value % 100 in (11, 12, 13, 14):
        return "часов"
    last = value % 10
    if last == 1:
        return "час"
    if last in (2, 3, 4):
        return "часа"
    return "часов"


def _hour_is_dry(probability: Any, precipitation: Any, code: Any) -> bool:
    """Сухой ли час: вероятность < 40 %, код не мокрый, осадки <= 0.2 мм."""
    prob = _as_float(probability)
    precip = _as_float(precipitation)
    weather_code = _as_int(code)
    if prob is None or prob >= DRY_PROBABILITY_LIMIT:
        return False
    if weather_code is None or weather_code in WET_WMO_CODES:
        return False
    if precip is not None and precip > DRY_PRECIPITATION_LIMIT:
        return False
    return True


def _fetch_hourly(
    latitude: float,
    longitude: float,
    *,
    session: Any,
    timeout: float,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "latitude": latitude,
        "longitude": longitude,
        "hourly": _HOURLY_FIELDS,
        "timezone": "auto",
        "forecast_days": _WINDOW_DAYS,
    }
    return _request_json(
        _client(session), FORECAST_URL, params, timeout, "почасовой прогноз"
    )


def _parse_hourly_rows(data: dict[str, Any]) -> list[tuple[datetime, Any, Any, Any]]:
    hourly = data.get("hourly")
    if not isinstance(hourly, dict):
        _log_failure("почасовой прогноз", "в ответе нет блока hourly")
        raise WeatherError("сервис погоды вернул неполные данные — нет почасового прогноза")
    times = hourly.get("time")
    if not isinstance(times, list) or not times:
        _log_failure("почасовой прогноз", "в ответе нет времени")
        raise WeatherError("сервис погоды вернул неполные данные — нет почасового прогноза")
    probabilities = _column(hourly, "precipitation_probability")
    precips = _column(hourly, "precipitation")
    codes = _column(hourly, "weather_code")
    rows: list[tuple[datetime, Any, Any, Any]] = []
    for index, raw_time in enumerate(times):
        try:
            moment = datetime.fromisoformat(str(raw_time))
        except (TypeError, ValueError):
            continue
        if moment.tzinfo is not None:
            moment = moment.replace(tzinfo=None)
        rows.append(
            (
                moment,
                _at(probabilities, index),
                _at(precips, index),
                _at(codes, index),
            )
        )
    return rows


def _find_dry_window(
    rows: list[tuple[datetime, Any, Any, Any]],
    *,
    hours: int,
    local_now: datetime,
) -> dict[str, Any] | None:
    """Самое раннее непрерывное сухое окно в светлое время (08:00–21:00)."""
    earliest = local_now.replace(minute=0, second=0, microsecond=0)
    if local_now > earliest:
        earliest += timedelta(hours=1)
    run: list[tuple[datetime, int, int]] = []
    previous: datetime | None = None
    for moment, probability, precipitation, code in rows:
        contiguous = previous is not None and moment - previous == timedelta(hours=1)
        previous = moment
        if not contiguous:
            run = []
        eligible = (
            contiguous
            and moment >= earliest
            and DAYLIGHT_START_HOUR <= moment.hour < DAYLIGHT_END_HOUR
            and _hour_is_dry(probability, precipitation, code)
        )
        if not eligible:
            run = []
            continue
        run.append((moment, int(round(float(probability))), int(_as_int(code) or 0)))
        if len(run) < hours:
            continue
        window = run[:hours]
        codes = [item[2] for item in window]
        counts = Counter(codes)
        # самый частый код; при равенстве — тот, что встретился раньше
        chosen = max(dict.fromkeys(codes), key=lambda value: counts[value])
        max_probability = max(item[1] for item in window)
        return {
            "start": window[0][0].strftime("%Y-%m-%dT%H:%M"),
            "end": (window[-1][0] + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
            "hours": hours,
            "description": describe_code(chosen),
            "max_precipitation_probability": max(0, min(100, max_probability)),
        }
    return None


def best_window(
    city: str = "",
    *,
    hours: int = 3,
    session: Any = None,
    timeout: float = 8.0,
    use_cache: bool = True,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any] | None:
    """Найти ближайшее сухое светлое окно для прогулки.

    Часы — 1..8 (clamp), пустой город → «Москва». Прогноз почасовой на 3 дня
    (Open-Meteo, ``timezone=auto``), правила сухости и светлого времени — в
    docstring модуля. Возвращает ``{"city", "start", "end", "hours",
    "description", "max_precipitation_probability"}`` или ``None``, если окна
    нет. ``start``/``end`` — локальное время прогноза ``YYYY-MM-DDTHH:MM``,
    ``end`` — исключающая граница (окно 14:00–17:00 — это 3 часа).

    Кэш в памяти (TTL 600 с), ключ ``(city.casefold(), hours)``; ``None`` тоже
    кэшируется. ``use_cache=False`` не читает и не пишет кэш. ``now_fn`` —
    часы в секундах Unix epoch (по умолчанию ``time.time``): по ним считается
    TTL и отбрасываются уже прошедшие часы (подставьте фиксированное число в
    тестах, чтобы не зависеть от реального времени суток).
    """
    city_name = _clean_city(city) or DEFAULT_CITY
    hour_count = _clamp_window_hours(hours)
    key = (city_name.casefold(), hour_count)
    clock = now_fn if now_fn is not None else time.time

    if use_cache:
        now = float(clock())
        with _CACHE_LOCK:
            entry = _WINDOW_CACHE.get(key)
            if entry is not None:
                stored_at, cached = entry
                if now - stored_at < CACHE_TTL:
                    log.debug("weather: кэш окна — часов %s", hour_count)
                    return copy.deepcopy(cached)
                _WINDOW_CACHE.pop(key, None)

    place = geocode_city(city_name, session=session, timeout=timeout)
    data = _fetch_hourly(
        place["latitude"], place["longitude"], session=session, timeout=timeout
    )
    rows = _parse_hourly_rows(data)

    current_epoch = float(clock())
    offset = _as_int(data.get("utc_offset_seconds"))
    if offset is None:
        local_now = datetime.fromtimestamp(current_epoch)
    else:
        local_now = (
            datetime.fromtimestamp(current_epoch, tz=timezone.utc)
            + timedelta(seconds=offset)
        ).replace(tzinfo=None)
    found = _find_dry_window(rows, hours=hour_count, local_now=local_now)
    result: dict[str, Any] | None = None
    if found is not None:
        result = {"city": place["name"], **found}

    if use_cache:
        stored_now = float(clock())
        with _CACHE_LOCK:
            _prune_window_cache(stored_now)
            _WINDOW_CACHE[key] = (stored_now, copy.deepcopy(result))
    return copy.deepcopy(result)


def _parse_iso_local(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if moment.tzinfo is not None:
        moment = moment.replace(tzinfo=None)
    return moment


def _relative_day_label(day: Any, today: Any) -> str:
    if day == today:
        return "сегодня"
    if day == today + timedelta(days=1):
        return "завтра"
    if day.year == today.year:
        return f"{day:%d.%m}"
    return f"{day:%d.%m.%Y}"


def _window_time_range(
    start: datetime | None,
    end: datetime | None,
    raw_start: Any,
    raw_end: Any,
) -> str:
    """«с 14:00 до 17:00», «завтра, 22.12, с 10:00 до 13:00», «25.12, с …»."""
    if start is None or end is None:
        return f"с {raw_start or '?'} до {raw_end or '?'}"
    today = datetime.now().astimezone().date()
    if start.date() == end.date():
        times = f"с {start:%H:%M} до {end:%H:%M}"
        if start.date() == today:
            return times
        if start.date() == today + timedelta(days=1):
            return f"завтра, {start:%d.%m}, {times}"
        label = f"{start:%d.%m}" if start.year == today.year else f"{start:%d.%m.%Y}"
        return f"{label}, {times}"
    return (
        f"с {start:%H:%M} {_relative_day_label(start.date(), today)} "
        f"до {end:%H:%M} {_relative_day_label(end.date(), today)}"
    )


def window_answer(city: str = "", hours: int = 3, **kwargs: Any) -> str:
    """Готовая фраза про погодное окно (ответ для голоса/чата).

    «В Москве лучшее окно для прогулки: с 14:00 до 17:00, облачно, вероятность
    осадков до 20%.» или «В ближайшие дни сухого окна на 3 часа не нашлось.».
    ``kwargs`` (``session``, ``timeout``, ``use_cache``, ``now_fn``) уходят в
    ``best_window``; ошибки сети — ``WeatherError``.
    """
    hour_count = _clamp_window_hours(hours)
    data = best_window(city, hours=hour_count, **kwargs)
    if not data:
        city_name = _clean_city(city) or DEFAULT_CITY
        if city_name == DEFAULT_CITY:
            return (
                f"В ближайшие дни сухого окна на {hour_count} "
                f"{_plural_hours(hour_count)} не нашлось."
            )
        return (
            f"В ближайшие дни в городе {city_name} сухого окна на {hour_count} "
            f"{_plural_hours(hour_count)} не нашлось."
        )
    city_name = str(data.get("city") or _clean_city(city) or DEFAULT_CITY).strip()
    prefix = "В Москве" if city_name == DEFAULT_CITY else f"В городе {city_name}"
    start_dt = _parse_iso_local(data.get("start"))
    end_dt = _parse_iso_local(data.get("end"))
    time_range = _window_time_range(
        start_dt, end_dt, data.get("start"), data.get("end")
    )
    details: list[str] = []
    description = str(data.get("description") or "").strip()
    if description and description.casefold() != UNKNOWN_DESCRIPTION:
        details.append(description)
    max_probability = _as_int(data.get("max_precipitation_probability"))
    if max_probability is not None:
        details.append(f"вероятность осадков до {max(0, min(100, max_probability))}%")
    text = f"{prefix} лучшее окно для прогулки: {time_range}"
    if details:
        text += ", " + ", ".join(details)
    return text + "."


# --------------------------------------------------------------------------- #
# восход, закат и долгота дня
# --------------------------------------------------------------------------- #

_SUN_DAILY_FIELDS = "sunrise,sunset,daylight_duration"


def sun_times(
    city: str = "",
    *,
    session: Any = None,
    timeout: float = 8.0,
    use_cache: bool = True,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Восход, закат и долгота дня на сегодня (Open-Meteo, ``timezone=auto``).

    Запрос: ``daily=sunrise,sunset,daylight_duration``, ``forecast_days=1``.
    Возвращает ``{"city", "date", "sunrise", "sunset", "daylight_seconds"}``:
    дата и локальное время — строки ISO как их отдаёт API
    (``2026-12-21`` / ``2026-12-21T08:57``), ``daylight_seconds`` — целые
    секунды. Пустой город → «Москва». Отдельный кэш в памяти (TTL 600 с,
    ключ — ``city.casefold()``); ``use_cache=False`` не читает и не пишет его;
    ``now_fn`` — часы TTL (по умолчанию ``time.monotonic``). Ошибки сети,
    статуса, JSON и неполные данные → :class:`WeatherError`.
    """
    city_name = _clean_city(city) or DEFAULT_CITY
    key = city_name.casefold()
    clock = now_fn if now_fn is not None else time.monotonic

    if use_cache:
        now = float(clock())
        with _CACHE_LOCK:
            entry = _SUN_CACHE.get(key)
            if entry is not None:
                stored_at, cached = entry
                if now - stored_at < CACHE_TTL:
                    log.debug("weather: кэш солнца")
                    return copy.deepcopy(cached)
                _SUN_CACHE.pop(key, None)

    place = geocode_city(city_name, session=session, timeout=timeout)
    params: dict[str, Any] = {
        "latitude": place["latitude"],
        "longitude": place["longitude"],
        "daily": _SUN_DAILY_FIELDS,
        "timezone": "auto",
        "forecast_days": 1,
    }
    data = _request_json(
        _client(session), FORECAST_URL, params, timeout, "восход и закат"
    )
    daily = data.get("daily")
    if not isinstance(daily, dict):
        _log_failure("восход и закат", "в ответе нет блока daily")
        raise WeatherError(
            "сервис погоды вернул неполные данные — нет времени восхода и заката"
        )
    dates = _column(daily, "time")
    sunrises = _column(daily, "sunrise")
    sunsets = _column(daily, "sunset")
    durations = _column(daily, "daylight_duration")
    date_text = str(_at(dates, 0) or "").strip()
    sunrise = str(_at(sunrises, 0) or "").strip()
    sunset = str(_at(sunsets, 0) or "").strip()
    daylight = _as_float(_at(durations, 0))
    if not (date_text and sunrise and sunset and daylight is not None):
        _log_failure("восход и закат", "неполные данные в daily")
        raise WeatherError(
            "сервис погоды вернул неполные данные — нет времени восхода и заката"
        )
    result: dict[str, Any] = {
        "city": place["name"],
        "date": date_text,
        "sunrise": sunrise,
        "sunset": sunset,
        "daylight_seconds": int(round(max(0.0, daylight))),
    }
    if use_cache:
        stored_now = float(clock())
        with _CACHE_LOCK:
            _prune_sun_cache(stored_now)
            _SUN_CACHE[key] = (stored_now, copy.deepcopy(result))
    return copy.deepcopy(result)


def _hmm_from_iso(value: Any) -> str:
    """«2026-12-21T08:57» → «08:57»; нераспознанное возвращаем как есть."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return datetime.fromisoformat(text).strftime("%H:%M")
    except ValueError:
        return text.split("T")[-1][:5] if "T" in text else text


def _format_daylight(seconds: Any) -> str:
    value = _as_float(seconds)
    if value is None:
        return ""
    hours, minutes = divmod(int(round(max(0.0, value) / 60.0)), 60)
    return f"{hours} ч {minutes} мин"


def _city_prepositional(city_name: str) -> str | None:
    try:
        from .timefacts import _CITY_PREPOSITIONAL, find_city

        canonical = find_city(city_name)
        if canonical and canonical in _CITY_PREPOSITIONAL:
            return _CITY_PREPOSITIONAL[canonical]
    except Exception:  # noqa: BLE001 — предложный падеж только для красоты фразы
        pass
    return None


def sun_answer(city: str = "", **kwargs: Any) -> str:
    """«В Москве сегодня восход в 08:57, закат в 15:57. Долгота дня — 7 ч 0 мин.»

    ``kwargs`` (``session``, ``timeout``, ``use_cache``, ``now_fn``) уходят в
    ``sun_times``; ошибки сети — :class:`WeatherError`.
    """
    data = sun_times(city, **kwargs)
    name = str(data.get("city") or _clean_city(city) or DEFAULT_CITY).strip()
    sunrise = _hmm_from_iso(data.get("sunrise"))
    sunset = _hmm_from_iso(data.get("sunset"))
    daylight = _format_daylight(data.get("daylight_seconds"))
    prep = _city_prepositional(name)
    head = f"В {prep}" if prep else f"В городе {name}"
    text = f"{head} сегодня восход в {sunrise}, закат в {sunset}."
    if daylight:
        text += f" Долгота дня — {daylight}."
    return text


__all__ = [
    "WeatherError",
    "WMO_DESCRIPTIONS",
    "describe_code",
    "geocode_city",
    "fetch_forecast",
    "get_weather",
    "format_weather",
    "weather_answer",
    "best_window",
    "window_answer",
    "sun_times",
    "sun_answer",
    "clear_cache",
    "GEOCODING_URL",
    "FORECAST_URL",
    "SOURCE",
    "DEFAULT_CITY",
    "CACHE_TTL",
    "MIN_DAYS",
    "MAX_DAYS",
    "DEFAULT_TIMEOUT",
    "WET_WMO_CODES",
    "DAYLIGHT_START_HOUR",
    "DAYLIGHT_END_HOUR",
    "DRY_PROBABILITY_LIMIT",
    "DRY_PRECIPITATION_LIMIT",
    "MIN_WINDOW_HOURS",
    "MAX_WINDOW_HOURS",
]
