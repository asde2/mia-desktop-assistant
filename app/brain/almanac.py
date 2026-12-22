"""Мия 3.2: календарь и небо — месяц, фаза луны, встреча в городах, восход и
закат, погодный совет и праздники месяца.

Публичный вход — общий для помощников Мии:

    handle(text, *, now=None, cfg=None) -> str | None

``text`` — исходная фраза после снятия обращения (регистр и пунктуация любые),
``now`` — наивное локальное ``datetime`` (``None`` → ``datetime.now()``),
``cfg`` — конфиг, dict или ``None``: из него берутся ``city`` (по умолчанию
«Москва») и ``weather_enabled``. Если фраза не наша — ``None``; наружу
``handle`` не бросает и не логирует текст пользователя.

Что умеет
---------
1. **Календарь месяца** — ``month_calendar(year, month, *, today=None)``:
   сетка Пн–Вс с номерами ISO-недель, заголовок «Декабрь 2026», сегодняшний
   день в квадратных скобках. Фразы: «покажи календарь на декабрь 2026»,
   «календарь на январь», «календарь на следующий месяц», «календарь на этот
   месяц». Месяц без года — ближайший будущий (в декабре 2026 «на январь» —
   это январь 2027). Год — 1900..2100; невалидный месяц/год → понятный текст.
   «Какое сегодня число» не перехватывается.
2. **Фаза луны** — ``moon_phase(dt) -> (phase_fraction, illumination, name)``.
   Расчёт **приблизительный (±1 день)**: средний синодический месяц
   29.530588853 суток от новолуния 2000-01-06 18:14 UTC, без учёта
   неравномерности движения Луны. ``phase_fraction`` ∈ [0, 1): 0 — новолуние,
   0.25 — первая четверть, 0.5 — полнолуние, 0.75 — последняя четверть;
   ``illumination`` — процент освещённости (0..100). Наивное время считается
   системным локальным. Названия: новолуние, растущий серп, первая четверть,
   растущая луна, полнолуние, убывающая луна, последняя четверть, убывающий
   серп. Для даты без времени берётся полдень. Команды: «какая сегодня луна?»,
   «фаза луны», «фаза луны 21 декабря 2026», «растущая или убывающая луна?».
3. **Время встречи** — ``city_time(source_city, time_text, target_city)`` и
   ``meeting_answer(...)``. Фиксированные стандартные смещения UTC из
   ``timefacts.CITIES`` (без перехода на летнее время и без zoneinfo!), поэтому
   зимой и летом разница одинаковая — это осознанное упрощение. Учитывается
   переход через сутки: «+1 день» / «-1 день». Фразы: «во сколько в Токио,
   если в Москве 15:00?», «который час будет в Нью-Йорке, когда в Москве
   18:00?», «если в Лондоне 10:00, сколько в Москве?», «во сколько позвонить
   в Токио, чтобы там было 10:00?» (время звонка — по городу из cfg).
4. **Восход, закат, долгота дня** — через ``weather.sun_times``/``sun_answer``
   (Open-Meteo, фейковая сеть в тестах). Фразы: «когда сегодня восход и закат
   в Москве?», «во сколько закат?», «долгота дня», «сколько сегодня световой
   день?». Город из фразы, иначе из ``cfg.city``.
5. **Погодный совет** — ``advice_from_weather(data, *, focus="general")``:
   2–3 коротких предложения без медицинских обещаний. Зонт — при вероятности
   осадков ≥ 40 % или «мокром» коде WMO; одежда — по ощущаемой температуре
   (≤ −10: пуховик, шапка, перчатки, тёплая обувь; −10..0: тёплая куртка и
   шапка; 0..10: куртка и свитер; 10..18: ветровка или лёгкий свитер;
   > 18: футболка и лёгкая одежда); ветер > 8 м/с — ветрозащита. Фразы:
   «нужен ли зонт?», «брать ли зонт?», «что надеть сегодня?», «как одеться
   по погоде?», «брать ли шапку?». Погода берётся из ``weather.get_weather``
   (в тестах подменяется), ошибки — дружелюбный текст.
6. **Праздники месяца** — из ``timefacts.HOLIDAYS``: «какие праздники в
   декабре?», «праздники на январь», «есть ли праздники в мае?». Ответ:
   «В декабре: 21 — День рождения Мии (3.1), 31 — Канун Нового года.»;
   если пусто — «В этом месяце праздников в моём календаре нет.». Вопросы
   «какой сегодня праздник?» остаются timefacts (здесь без месяца — ``None``).
"""
from __future__ import annotations

import calendar
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import weather
from .timefacts import CITIES, HOLIDAYS, find_city

try:  # предложные формы городов из общей таблицы; если нет — обойдёмся именем
    from .timefacts import _CITY_PREPOSITIONAL as _CITY_PREP
except Exception:  # pragma: no cover - защита от переименования приватного словаря
    _CITY_PREP = {}

log = logging.getLogger("almanac")

__all__ = [
    "AlmanacError",
    "handle",
    "month_calendar",
    "moon_phase",
    "MOON_PHASE_NAMES",
    "SYNODIC_MONTH",
    "city_time",
    "meeting_answer",
    "advice_from_weather",
    "holidays_in_month",
    "month_holidays_answer",
]


class AlmanacError(ValueError):
    """Понятная пользователю ошибка (русский текст, не трассировка)."""


# --------------------------------------------------------------------------- #
# месяцы, даты, нормализация
# --------------------------------------------------------------------------- #

_WEEKDAYS_SHORT = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
_MONTHS_NOM = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)
_MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
_MONTHS_PREP = (
    "январе", "феврале", "марте", "апреле", "мае", "июне",
    "июле", "августе", "сентябре", "октябре", "ноябре", "декабре",
)
_MONTH_FORMS: dict[str, int] = {}
for _index, _forms in enumerate(
    (
        ("январь", "января", "январе", "январю"),
        ("февраль", "февраля", "феврале", "февралю"),
        ("март", "марта", "марте", "марту"),
        ("апрель", "апреля", "апреле", "апрелю"),
        ("май", "мая", "мае", "маю"),
        ("июнь", "июня", "июне", "июню"),
        ("июль", "июля", "июле", "июлю"),
        ("август", "августа", "августе", "августу"),
        ("сентябрь", "сентября", "сентябре", "сентябрю"),
        ("октябрь", "октября", "октябре", "октябрю"),
        ("ноябрь", "ноября", "ноябре", "ноябрю"),
        ("декабрь", "декабря", "декабре", "декабрю"),
    ),
    start=1,
):
    for _form in _forms:
        _MONTH_FORMS[_form.replace("ё", "е")] = _index

_FILLER_RE = re.compile(
    r"^(?:пожалуйста|скажи|подскажи|покажи|слушай|мия|а|ну|и|давай|вот)\b[\s,]*"
)


def _normalize(text: str) -> str:
    """Нижний регистр, ё→е, без запятых и крайней пунктуации (двоеточие времени важно!)."""
    value = str(text).lower().replace("ё", "е")
    value = value.replace(",", " ")
    value = re.sub(r"[!?;]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value.strip(".…\"'«»()")


def _strip_fillers(text: str) -> str:
    value = text.strip()
    for _ in range(8):
        updated = _FILLER_RE.sub("", value, count=1).strip()
        if updated == value:
            break
        value = updated
    return re.sub(r"\s*,?\s*пожалуйста\s*$", "", value).strip()


def _with_period(text: str) -> str:
    value = str(text).strip()
    return value if value.endswith((".", "!", "?")) else value + "."


def _local_date(now: Any) -> date:
    if now is None:
        return datetime.now().date()
    if isinstance(now, datetime):
        if now.tzinfo is None:
            return now.date()
        return now.astimezone().date()
    if isinstance(now, date):
        return now
    return datetime.now().date()


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _int(value: Any) -> int | None:
    number = _num(value)
    return int(round(number)) if number is not None else None


def _fmt_deg(value: float) -> str:
    number = _num(value)
    if number is None:
        return ""
    if number >= 0:
        rounded = int(math.floor(number + 0.5))
    else:
        rounded = int(math.ceil(number - 0.5))
    return f"{rounded}°"


def _fmt_wind(value: float) -> str:
    number = _num(value)
    if number is None:
        return ""
    text = f"{number:.1f}".replace(".", ",")
    if text.endswith(",0"):
        text = text[:-2]
    return "0" if text == "-0" else text


def _fmt_date(day: date, *, with_year: bool = True) -> str:
    text = f"{day.day} {_MONTHS_GEN[day.month - 1]}"
    if with_year:
        text += f" {day.year} года"
    return text


def _make_date(day: int, month: int, year: int) -> date:
    if year < 1 or year > 9999:
        raise AlmanacError(f"Год {year} вне допустимого диапазона — проверь дату.")
    if not (1 <= month <= 12):
        raise AlmanacError("Такого месяца нет: месяц должен быть от 1 до 12.")
    try:
        return date(year, month, day)
    except ValueError:
        pass
    if month == 2 and day == 29:
        raise AlmanacError(
            f"Такой даты нет: 29 февраля {year} года — этот год не високосный."
        )
    raise AlmanacError(
        f"Такой даты нет: {day} {_MONTHS_GEN[month - 1]}"
        + (f" {year} года" if year else "")
        + ". Проверь день и месяц."
    )


_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_DMY_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?!\d)")
_WORD_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\s+([а-я]+)(?:\s+(\d{4}))?(?!\d)")
_REL_DATE_RE = re.compile(
    r"(?<![а-яa-z])(послезавтра|позавчера|сегодня|завтра|вчера)(?![а-яa-z])"
)
_REL_SHIFT = {"позавчера": -2, "вчера": -1, "сегодня": 0, "завтра": 1, "послезавтра": 2}


def _expand_year(token: str | None) -> int | None:
    if token is None:
        return None
    year = int(token)
    if len(token) == 2:
        year = 1900 + year if year >= 30 else 2000 + year
    return year


def _find_explicit_date(text: str, today: date) -> date | None:
    """Явная календарная дата (ISO, DD.MM[.YYYY], «21 декабря [2026]») или None."""
    candidates: list[tuple[int, date]] = []
    for match in _ISO_DATE_RE.finditer(text):
        day, month, year = int(match.group(3)), int(match.group(2)), int(match.group(1))
        candidates.append((match.start(), _make_date(day, month, year)))
    for match in _DMY_DATE_RE.finditer(text):
        day, month = int(match.group(1)), int(match.group(2))
        year = _expand_year(match.group(3))
        if year is None:
            year = today.year
        candidates.append((match.start(), _make_date(day, month, year)))
    for match in _WORD_DATE_RE.finditer(text):
        month = _MONTH_FORMS.get(match.group(2))
        if month is None:
            continue
        year = int(match.group(3)) if match.group(3) else today.year
        candidates.append((match.start(), _make_date(int(match.group(1)), month, year)))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _find_relative_date(text: str, today: date) -> date | None:
    match = _REL_DATE_RE.search(text)
    if match is None:
        return None
    return today + timedelta(days=_REL_SHIFT[match.group(1)])


# --------------------------------------------------------------------------- #
# 1. календарь месяца
# --------------------------------------------------------------------------- #


def month_calendar(year: int, month: int, *, today: date | None = None) -> str:
    """Компактная сетка месяца Пн–Вс с номерами ISO-недель.

    Заголовок — «Декабрь 2026». Сегодняшний день (если ``today`` в этом месяце)
    выделяется квадратными скобками: ``[21]``. Невалидные месяц/год →
    :class:`AlmanacError`.
    """
    if not isinstance(year, int) or isinstance(year, bool) or not (1900 <= year <= 2100):
        raise AlmanacError(
            f"Год {year} вне допустимого диапазона — выбери год от 1900 до 2100."
        )
    if not isinstance(month, int) or isinstance(month, bool) or not (1 <= month <= 12):
        raise AlmanacError(
            f"Такого месяца нет: {month}. Месяц должен быть от 1 до 12."
        )
    weeks = calendar.Calendar(firstweekday=0).monthdayscalendar(year, month)
    lines = [
        f"{_MONTHS_NOM[month - 1]} {year}",
        f"{'нед':>3} " + " ".join(f"{name:>4}" for name in _WEEKDAYS_SHORT),
    ]
    for week in weeks:
        numbers = [day for day in week if day]
        if not numbers:
            continue
        week_no = date(year, month, numbers[0]).isocalendar().week
        cells: list[str] = []
        for day in week:
            if day == 0:
                cells.append("    ")
            elif (
                today is not None
                and (year, month, day) == (today.year, today.month, today.day)
            ):
                cells.append(f"[{day:>2}]")
            else:
                cells.append(f"{day:>4}")
        lines.append((f"{week_no:>3} " + " ".join(cells)).rstrip())
    return "\n".join(lines)


def _year_from_numbers(numbers: list[str]) -> int | None:
    if not numbers:
        return None
    token = numbers[-1]
    if len(token) > 4 or int(token) < 1:
        raise AlmanacError(
            f"Год {token} вне допустимого диапазона — выбери год от 1900 до 2100."
        )
    year = int(token)
    if len(token) == 2:
        year = 2000 + year
    if not (1900 <= year <= 2100):
        raise AlmanacError(
            f"Год {year} вне допустимого диапазона — выбери год от 1900 до 2100."
        )
    return year


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _month_word(text: str) -> int | None:
    for match in re.finditer(r"[а-я]+", text):
        month = _MONTH_FORMS.get(match.group(0))
        if month is not None:
            return month
    return None


def _numeric_month(text: str) -> int | None:
    match = re.search(r"(?<!\d)(\d{1,2})(?:\s*-\s*[йя])?\s+месяц(?:а|е|ем|у)?", text)
    if match is None:
        return None
    return int(match.group(1))


def _calendar_month(text: str, today: date) -> tuple[int, int]:
    """Определить (год, месяц) для календаря из фразы; ошибки — AlmanacError."""
    if "следующ" in text and "месяц" in text:
        return _shift_month(today.year, today.month, 1)
    if ("прошл" in text or "предыдущ" in text) and "месяц" in text:
        return _shift_month(today.year, today.month, -1)
    if (
        any(stem in text for stem in ("этот", "этом", "эту", "текущ", "нынешн"))
        and "месяц" in text
    ):
        return today.year, today.month

    numbers = re.findall(r"(?<!\d)(\d{1,6})(?!\d)", text)
    month = _month_word(text)
    if month is None:
        numeric = _numeric_month(text)
        if numeric is not None:
            if not (1 <= numeric <= 12):
                raise AlmanacError(
                    f"Такого месяца нет: {numeric}. Месяц должен быть от 1 до 12."
                )
            month = numeric
    if month is not None and not (1 <= month <= 12):
        raise AlmanacError(
            f"Такого месяца нет: {month}. Месяц должен быть от 1 до 12."
        )

    explicit_year = _year_from_numbers(numbers)
    if month is None:
        if explicit_year is not None:
            return explicit_year, today.month
        if re.search(r"(?<![а-я])на\s+[а-я]+", text):
            raise AlmanacError(
                "Не поняла месяц — скажи, например: «календарь на декабрь 2026»."
            )
        return today.year, today.month
    if explicit_year is not None:
        return explicit_year, month
    # Без года: ближайший будущий месяц (текущий — этот год, прошедший — следующий).
    year = today.year + (1 if month < today.month else 0)
    return year, month


def _answer_calendar(text: str, today: date) -> str | None:
    if "календарь" not in text:
        return None
    year, month = _calendar_month(text, today)
    return month_calendar(year, month, today=today)


# --------------------------------------------------------------------------- #
# 2. фаза луны
# --------------------------------------------------------------------------- #

SYNODIC_MONTH = 29.530588853
REFERENCE_NEW_MOON = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)
MOON_PHASE_NAMES: tuple[str, ...] = (
    "новолуние",
    "растущий серп",
    "первая четверть",
    "растущая луна",
    "полнолуние",
    "убывающая луна",
    "последняя четверть",
    "убывающий серп",
)


def _moment_utc(moment: Any) -> datetime:
    if moment is None:
        current = datetime.now()
    elif isinstance(moment, datetime):
        current = moment
    elif isinstance(moment, date):
        current = datetime(moment.year, moment.month, moment.day, 12, 0)
    else:
        raise AlmanacError("Не поняла дату для фазы луны.")
    if current.tzinfo is None:
        current = current.astimezone()  # системное локальное → aware
    return current.astimezone(timezone.utc)


def moon_phase(moment: Any) -> tuple[float, float, str]:
    """Приблизительная фаза луны: ``(phase_fraction, illumination, name)``.

    Средний синодический месяц 29.530588853 суток от новолуния
    2000-01-06 18:14 UTC. Точность — примерно ±1 день: реальная Луна движется
    неравномерно, поэтому это не астрономический эфемеридный расчёт.
    ``phase_fraction`` ∈ [0, 1), ``illumination`` — проценты (0..100, 1 знак).
    """
    utc = _moment_utc(moment)
    days = (utc - REFERENCE_NEW_MOON).total_seconds() / 86400.0
    fraction = (days / SYNODIC_MONTH) % 1.0
    illumination = round((1.0 - math.cos(2.0 * math.pi * fraction)) / 2.0 * 100.0, 1)
    index = int(fraction * 8.0 + 0.5) % 8
    return fraction, illumination, MOON_PHASE_NAMES[index]


def _moon_direction_text(moment: Any) -> str:
    fraction, illumination, name = moon_phase(moment)
    if name == "новолуние":
        return (
            f"Сейчас новолуние, освещённость {illumination}%. "
            "После него луна начнёт расти."
        )
    if name == "полнолуние":
        return (
            f"Сейчас полнолуние, освещённость {illumination}%. "
            "После него луна начнёт убывать."
        )
    if fraction < 0.5:
        return f"Луна растущая: {name}, освещённость {illumination}%."
    return f"Луна убывающая: {name}, освещённость {illumination}%."


_MOON_ASK_RE = re.compile(
    r"(?:какая|какой|какую|что)\s+(?:(?:сегодня|сейчас|там)\s+)?(?:луна|луны|луну)(?![а-я])"
)


def _answer_moon(text: str, now: Any, today: date) -> str | None:
    if "лун" not in text:
        return None
    moment_now = now if isinstance(now, datetime) else datetime.now()
    if "растущ" in text and "убыва" in text:
        return _moon_direction_text(moment_now)
    phase_query = "фаза луны" in text or "фазу луны" in text or "фазы луны" in text
    asks_moon = bool(_MOON_ASK_RE.search(text)) or "луна сегодня" in text or "луна сейчас" in text
    if not (phase_query or asks_moon):
        return None

    explicit = _find_explicit_date(text, today)
    if explicit is not None:
        moment = datetime(explicit.year, explicit.month, explicit.day, 12, 0)
        _, illumination, name = moon_phase(moment)
        return f"{_fmt_date(explicit, with_year=True)} — {name}, освещённость {illumination}%."
    relative = _find_relative_date(text, today)
    if relative is not None and relative != today:
        moment = datetime(relative.year, relative.month, relative.day, 12, 0)
        _, illumination, name = moon_phase(moment)
        return f"{_fmt_date(relative, with_year=True)} — {name}, освещённость {illumination}%."
    _, illumination, name = moon_phase(moment_now)
    return f"Сейчас {name}, освещённость {illumination}%."


# --------------------------------------------------------------------------- #
# 3. время встречи между городами
# --------------------------------------------------------------------------- #

_TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.]([0-5]\d)(?!\d)")


def _fmt_offset(offset: float) -> str:
    minutes = int(round(abs(offset) * 60))
    sign = "+" if offset >= 0 else "-"
    hours, rest = divmod(minutes, 60)
    return f"{sign}{hours}:{rest:02d}" if rest else f"{sign}{hours}"


def _city_prep(name: str) -> str:
    return _CITY_PREP.get(name, name)


def city_time(source_city: str, time_text: str, target_city: str) -> tuple[str, int] | None:
    """Пересчитать время между городами: ``(ЧЧ:ММ в целевом, сдвиг суток)``.

    Смещения — фиксированные стандартные (без DST). ``time_text`` — «ЧЧ:ММ»
    (допускается «ЧЧ.ММ»). Сдвиг суток: -1, 0 или +1. ``None`` — неизвестный
    город или не разобрано время.
    """
    source = find_city(source_city) if isinstance(source_city, str) else None
    target = find_city(target_city) if isinstance(target_city, str) else None
    if source is None or target is None or not isinstance(time_text, str):
        return None
    match = _TIME_RE.search(time_text)
    if match is None:
        return None
    hours, minutes = int(match.group(1)), int(match.group(2))
    base = datetime(2000, 1, 1, hours, minutes)
    utc_moment = base - timedelta(hours=CITIES[source])
    target_moment = utc_moment + timedelta(hours=CITIES[target])
    shift = (target_moment.date() - base.date()).days
    return target_moment.strftime("%H:%M"), shift


def _shift_label(shift: int) -> str:
    if shift > 0:
        return f"+{shift} день"
    if shift < 0:
        return f"{shift} день"
    return ""


def meeting_answer(source_city: str, time_text: str, target_city: str) -> str | None:
    """«Если в Москве 15:00, то в Токио 21:00 (UTC+9).» или ``None``."""
    source = find_city(source_city) if isinstance(source_city, str) else None
    target = find_city(target_city) if isinstance(target_city, str) else None
    if source is None or target is None:
        return None
    result = city_time(source, time_text, target)
    if result is None:
        return None
    match = _TIME_RE.search(time_text)
    assert match is not None
    source_time = f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"
    target_time, shift = result
    shift_part = _shift_label(shift)
    suffix = f" ({shift_part}, UTC{_fmt_offset(CITIES[target])})" if shift_part else (
        f" (UTC{_fmt_offset(CITIES[target])})"
    )
    return (
        f"Если в {_city_prep(source)} {source_time}, то в {_city_prep(target)} "
        f"{target_time}{suffix}."
    )


def _cities_in_text(text: str) -> list[tuple[int, str]]:
    """Найти в тексте все известные города (именительный/предложный падеж)."""
    lowered = text.lower().replace("ё", "е")
    found: list[tuple[int, str]] = []
    for name in CITIES:
        forms = {name.lower().replace("ё", "е"), _city_prep(name).lower().replace("ё", "е")}
        best: int | None = None
        for form in forms:
            match = re.search(rf"(?<![а-яa-z]){re.escape(form)}(?![а-яa-z])", lowered)
            if match is not None and (best is None or match.start() < best):
                best = match.start()
        if best is not None:
            found.append((best, name))
    found.sort()
    return found


_MEETING_MARKERS = (
    "во сколько",
    "который час",
    "сколько времени",
    "сколько будет",
    "сколько в",
    "когда",
    "если",
    "чтобы",
)


def _answer_meeting(text: str, default_city: str) -> str | None:
    if not any(marker in text for marker in _MEETING_MARKERS):
        return None
    cities = _cities_in_text(text)
    if not cities:
        return None
    times = list(_TIME_RE.finditer(text))
    call_mode = (
        any(word in text for word in ("позвонить", "звонить", "набрать"))
        and "чтобы" in text
    )
    if call_mode:
        head, _, tail = text.partition("чтобы")
        target_names = [name for position, name in cities if position < len(head)]
        match = _TIME_RE.search(tail)
        if not target_names or match is None:
            if target_names and match is None:
                return (
                    "Не поняла время — назови его как ЧЧ:ММ, например: "
                    "«во сколько позвонить в Токио, чтобы там было 10:00?»"
                )
            return None
        target = target_names[-1]
        source = find_city(default_city) or find_city("Москва") or "Москва"
        desired = f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"
        if source == target:
            source_time, shift = desired, 0
        else:
            converted = city_time(target, desired, source)
            if converted is None:
                return None
            source_time, shift = converted
        shift_part = _shift_label(shift)
        suffix = (
            f" ({shift_part}, UTC{_fmt_offset(CITIES[source])})"
            if shift_part
            else f" (UTC{_fmt_offset(CITIES[source])})"
        )
        return (
            f"Чтобы в {_city_prep(target)} было {desired}, в {_city_prep(source)} "
            f"должно быть {source_time}{suffix}."
        )

    if not times:
        if len(cities) >= 2:
            return (
                "Не поняла время — назови его как ЧЧ:ММ, например: "
                "«если в Москве 15:00, сколько в Токио?»"
            )
        return None
    if len(cities) < 2:
        return None
    moment = times[0]
    source_position, source = min(
        cities, key=lambda item: abs(item[0] - moment.start())
    )
    target = next(name for _, name in cities if name != source)
    time_text = f"{int(moment.group(1)):02d}:{int(moment.group(2)):02d}"
    return meeting_answer(source, time_text, target)


# --------------------------------------------------------------------------- #
# 4. восход и закат (через weather.sun_answer)
# --------------------------------------------------------------------------- #

_SUN_MARKERS = (
    "восход",
    "закат",
    "рассвет",
    "долгота дня",
    "световой день",
    "светового дня",
    "длина дня",
    "длины дня",
    "светлое время",
)


def _weather_enabled(cfg: Any) -> bool:
    if cfg is None:
        return True
    if isinstance(cfg, dict):
        value = cfg.get("weather_enabled", True)
    else:
        value = getattr(cfg, "weather_enabled", True)
    return True if value is None else bool(value)


def _cfg_city(cfg: Any) -> str:
    value: Any = None
    if cfg is not None:
        if isinstance(cfg, dict):
            value = cfg.get("city")
            if not value and isinstance(cfg.get("weather"), dict):
                value = cfg["weather"].get("city")
        else:
            value = getattr(cfg, "city", None)
            if not value:
                try:
                    section = cfg.get("weather")
                except Exception:  # noqa: BLE001
                    section = None
                if isinstance(section, dict):
                    value = section.get("city")
    text = str(value or "").strip()
    return text or "Москва"


def _answer_sun(text: str, cfg: Any) -> str | None:
    if not any(marker in text for marker in _SUN_MARKERS):
        return None
    if not _weather_enabled(cfg):
        return "Погода сейчас отключена в настройках."
    city = find_city(text) or _cfg_city(cfg)
    try:
        reply = weather.sun_answer(city)
    except weather.WeatherError as exc:
        detail = str(exc).strip() or "сервис погоды временно недоступен"
        return _with_period(f"Не получилось узнать время восхода и заката: {detail}")
    except Exception as exc:  # noqa: BLE001
        log.warning("almanac: sun failed (%s)", type(exc).__name__)
        return "Не получилось узнать время восхода и заката — сервис погоды временно недоступен."
    return str(reply) if reply else None


# --------------------------------------------------------------------------- #
# 5. погодный совет
# --------------------------------------------------------------------------- #

_UMBRELLA_WORDS = (
    "нужен", "нужна", "нужно", "брать", "взять", "надо", "стоит", "пригодится", "зонт",
)
_HAT_WORDS = (
    "брать", "взять", "нужна", "нужен", "нужно", "надо", "стоит", "надеть", "пригодится", "шапк",
)


def _advice_focus(text: str) -> str | None:
    if "зонт" in text and any(word in text for word in _UMBRELLA_WORDS):
        return "umbrella"
    if "шапк" in text and any(word in text for word in _HAT_WORDS):
        return "hat"
    if "надеть" in text or "одеться" in text or "одежду" in text or "одеть" in text:
        return "general"
    return None


def _clothing_for(feels_like: float) -> str:
    if feels_like <= -10:
        return "пуховик, шапку, перчатки и тёплую обувь"
    if feels_like <= 0:
        return "тёплую куртку и шапку"
    if feels_like <= 10:
        return "куртку и свитер"
    if feels_like <= 18:
        return "ветровку или лёгкий свитер"
    return "футболку и лёгкую одежду"


def _umbrella_sentence(data: dict[str, Any]) -> str:
    current = data.get("current") if isinstance(data.get("current"), dict) else {}
    daily = data.get("daily") if isinstance(data.get("daily"), list) else []
    today = daily[0] if daily and isinstance(daily[0], dict) else {}
    code = _int(current.get("code"))
    description = str(current.get("description") or "").strip()
    probability = _int(today.get("precipitation_probability"))
    wet_code = code in weather.WET_WMO_CODES if code is not None else False
    if wet_code or (probability is not None and probability >= 40):
        reasons: list[str] = []
        if wet_code:
            if description and description.casefold() not in ("неизвестно",):
                reasons.append(f"ожидается {description}")
            else:
                reasons.append("возможны осадки")
        if probability is not None:
            reasons.append(f"вероятность осадков {max(0, min(100, probability))}%")
        reason = ", ".join(reasons) if reasons else "похоже, без зонта не обойтись"
        return f"Зонт сегодня пригодится: {reason}."
    if probability is not None:
        return f"Зонт, скорее всего, не понадобится: вероятность осадков {max(0, min(100, probability))}%."
    return "Зонт, скорее всего, не понадобится: явных осадков не ожидается."


def advice_from_weather(data: dict[str, Any], *, focus: str = "general") -> str:
    """Короткий (2–3 предложения) погодный совет по словарю ``get_weather``.

    ``focus``: ``general`` — контекст + зонт + одежда; ``umbrella`` — зонт и
    одежда; ``hat`` — шапка, зонт и одежда. Без медицинских рекомендаций и
    абсолютных гарантий («скорее всего», «советую», «пригодится»).
    """
    if not isinstance(data, dict):
        raise AlmanacError("Нет данных о погоде для совета.")
    current = data.get("current") if isinstance(data.get("current"), dict) else {}
    city = str(data.get("city") or "").strip()
    temperature = _num(current.get("temp"))
    raw_feels_like = _num(current.get("feels_like"))
    feels_like = raw_feels_like if raw_feels_like is not None else temperature
    wind_speed = _num(current.get("wind_speed"))
    description = str(current.get("description") or "").strip()
    umbrella = _umbrella_sentence(data)

    if feels_like is None:
        return umbrella
    clothes = _clothing_for(feels_like)
    wind_note = ""
    if wind_speed is not None and wind_speed > 8:
        wind_note = (
            f"; ветер {_fmt_wind(wind_speed)} м/с, так что не помешает ветрозащита"
        )
    clothes_sentence = f"По ощущениям {_fmt_deg(feels_like)} — советую {clothes}{wind_note}."

    if focus == "umbrella":
        return f"{umbrella} {clothes_sentence}"
    if focus == "hat":
        if feels_like <= 0:
            hat = f"Шапка сегодня пригодится: ощущается как {_fmt_deg(feels_like)}."
        else:
            hat = f"Шапка вряд ли понадобится: ощущается как {_fmt_deg(feels_like)}."
        return f"{hat} {umbrella} {clothes_sentence}"

    bits: list[str] = []
    if temperature is not None:
        bits.append(_fmt_deg(temperature))
    if temperature is not None and raw_feels_like is not None:
        bits.append(f"ощущается как {_fmt_deg(raw_feels_like)}")
    if description and description.casefold() != "неизвестно":
        bits.append(description)
    if bits:
        if city:
            prep = _CITY_PREP.get(find_city(city) or city)
            where = f"В {prep}" if prep else f"В городе {city}"
            context = f"{where} сейчас " + ", ".join(bits) + "."
        else:
            context = "Сейчас " + ", ".join(bits) + "."
    else:
        context = ""
    return " ".join(part for part in (context, umbrella, clothes_sentence) if part)


def _answer_advice(text: str, cfg: Any) -> str | None:
    focus = _advice_focus(text)
    if focus is None:
        return None
    if not _weather_enabled(cfg):
        return "Погода сейчас отключена в настройках."
    city = _cfg_city(cfg)
    try:
        data = weather.get_weather(city, days=1)
    except weather.WeatherError as exc:
        detail = str(exc).strip() or "сервис погоды временно недоступен"
        return _with_period(f"Не получилось узнать погоду для совета: {detail}")
    except Exception as exc:  # noqa: BLE001
        log.warning("almanac: weather advice failed (%s)", type(exc).__name__)
        return "Не получилось узнать погоду для совета — сервис погоды временно недоступен."
    return advice_from_weather(data, focus=focus)


# --------------------------------------------------------------------------- #
# 6. праздники месяца
# --------------------------------------------------------------------------- #


def holidays_in_month(month: int) -> list[tuple[int, tuple[str, ...]]]:
    """Все праздники указанного месяца по календарю timefacts (по возрастанию дня)."""
    if not (1 <= int(month) <= 12):
        raise AlmanacError("Такого месяца нет: месяц должен быть от 1 до 12.")
    return sorted(
        ((day, tuple(names)) for (mon, day), names in HOLIDAYS.items() if mon == int(month)),
        key=lambda item: item[0],
    )


def month_holidays_answer(month: int) -> str:
    """«В декабре: 21 — …, 31 — …» или «В этом месяце праздников … нет.»."""
    if not (1 <= int(month) <= 12):
        raise AlmanacError("Такого месяца нет: месяц должен быть от 1 до 12.")
    entries = holidays_in_month(month)
    if not entries:
        return "В этом месяце праздников в моём календаре нет."
    parts = [f"{day} — {', '.join(names)}" for day, names in entries]
    return f"В {_MONTHS_PREP[int(month) - 1]}: " + ", ".join(parts) + "."


def _answer_month_holidays(text: str, today: date) -> str | None:
    if "праздник" not in text:
        return None
    month = _month_word(text)
    if month is None and "месяц" in text:
        numeric = _numeric_month(text)
        if numeric is not None:
            month = numeric
        elif "следующ" in text or "будущ" in text:
            month = _shift_month(today.year, today.month, 1)[1]
        elif "прошл" in text or "предыдущ" in text:
            month = _shift_month(today.year, today.month, -1)[1]
        elif any(stem in text for stem in ("этот", "этом", "эту", "текущ", "нынешн")):
            month = today.month
    if month is None:
        return None
    if not (1 <= month <= 12):
        raise AlmanacError(
            f"Такого месяца нет: {month}. Месяц должен быть от 1 до 12."
        )
    return month_holidays_answer(month)


# --------------------------------------------------------------------------- #
# публичный вход
# --------------------------------------------------------------------------- #


def _handle(text: Any, now: Any, cfg: Any) -> str | None:
    if not isinstance(text, str):
        return None
    normalized = _normalize(text)
    if not normalized:
        return None
    normalized = _strip_fillers(normalized)
    if not normalized:
        return None
    today = _local_date(now)

    reply = _answer_calendar(normalized, today)
    if reply is not None:
        return reply
    reply = _answer_moon(normalized, now, today)
    if reply is not None:
        return reply
    reply = _answer_meeting(normalized, _cfg_city(cfg))
    if reply is not None:
        return reply
    reply = _answer_sun(normalized, cfg)
    if reply is not None:
        return reply
    reply = _answer_advice(normalized, cfg)
    if reply is not None:
        return reply
    reply = _answer_month_holidays(normalized, today)
    if reply is not None:
        return reply
    return None


def handle(text: str, *, now: datetime | None = None, cfg: Any = None) -> str | None:
    """Обработать фразу про календарь, луну, встречу в городах, небо или совет.

    Возвращает короткий русский ответ или ``None``, если фраза не наша.
    Никогда не бросает исключения наружу и не логирует текст пользователя.
    """
    try:
        return _handle(text, now, cfg)
    except AlmanacError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 — handle не должен ронять вызывающего
        log.warning("almanac: сбой обработки (%s)", type(exc).__name__)
        return None
