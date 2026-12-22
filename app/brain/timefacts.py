"""Мия 3.1: калькулятор дат, мировое время, календарь праздников и погодные окна.

Модуль полностью офлайновый, кроме погодных окон: они делегируются
``app.brain.weather.window_answer`` (Open-Meteo). Публичный вход — один:

    handle(text, *, now=None, cfg=None) -> str | None

``text`` — исходная фраза после снятия обращения (регистр/пунктуация любые).
``now`` — наивное локальное ``datetime`` (``None`` → ``datetime.now()``);
для мирового времени принимается и aware-``datetime`` (например, UTC).
``cfg`` — конфиг, dict или ``None``: из него берутся ``city`` (по умолчанию
«Москва») и ``weather_enabled``. Если фраза не наша — возвращается ``None``;
исключения наружу не выходят, текст пользователя не логируется.

Правила дат (важно для неоднозначных фраз без года)
---------------------------------------------------
* «до …» / «через …» — ближайшее будущее (сегодня — это 0 дней вперёд, а не
  следующая дата); «прошло …» / «… назад» — самое свежее прошедшее (сегодня —
  0 дней). Если в текущем году такой даты нет (29 февраля), берётся ближайший
  подходящий год вперёд/назад.
* «между A и B», если годы не указаны: обе даты в текущем году; если B раньше A
  по месяцу/дню, B переносится на следующий год. Если год указан у одной даты,
  вторая получает тот же год и при необходимости сдвигается на ±1 год, чтобы
  не нарушать порядок. Если обе даты с годами — берётся модуль разницы, а в
  ответе даты идут по возрастанию.
* «какой день недели …» без года: «был/была/было» → свежее прошедшее,
  «будет» → ближайшее будущее, без подсказки → текущий год.
* Возраст — полных лет: год рождения обязателен; день рождения 29 февраля в
  невисокосный год засчитывается 1 марта. Дата рождения в будущем — понятное
  сообщение, а не отрицательный возраст.
* Невалидные даты (31 февраля, 29.02.2027, 32.01 и т.п.) дают короткий русский
  ответ «Такой даты нет: …», а не трассировку.

Мировое время
-------------
В окружении нет ``zoneinfo``/``tzdata``, поэтому часовые пояса — это
фиксированные смещения от UTC из таблицы ``CITIES`` (стандартное время, БЕЗ
перехода на летнее время). Для Лондона зимой и летом будет UTC+0, для Нью-Йорка
всегда UTC-5 и т.д. — это осознанное упрощение, а не ошибка расчёта.
Наивный ``now`` считается системным локальным временем, aware — приводится к
UTC. Ответ: «В Токио сейчас 03:00 (UTC+9).».

Праздники
---------
Фиксированный список ``HOLIDAYS`` (государственные даты и весёлые дни).
«Ближайший праздник» включает сегодняшний день, «следующий» — строго после
сегодня. «На этой неделе» — ближайшие 7 дней, включая сегодня.

Погодные окна
-------------
Фразы вроде «когда лучше выйти гулять», «есть ли сухое окно», «погодное окно»
вызывают ``weather.window_answer(city, hours=…)``; часы можно уточнить в
фразе («на 4 часа»), иначе 3. ``WeatherError`` превращается в дружелюбный
русский ответ, сеть в тестах подменяется фейковой session.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

log = logging.getLogger("timefacts")

__all__ = [
    "handle",
    "HOLIDAYS",
    "holidays_on",
    "upcoming_holidays",
    "next_holiday",
    "CITIES",
    "find_city",
    "world_time",
]


# --------------------------------------------------------------------------- #
# общие помощники
# --------------------------------------------------------------------------- #


_WEEKDAYS = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)
_MONTHS_GEN = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)
_DAYS_FORMS = ("день", "дня", "дней")
_YEARS_FORMS = ("год", "года", "лет")
_HOURS_FORMS = ("час", "часа", "часов")


def _plural_ru(number: int, forms: tuple[str, str, str]) -> str:
    """Русская форма после числа: 1 день / 2 дня / 5 дней / 11 дней."""
    value = abs(int(number))
    if value % 100 in (11, 12, 13, 14):
        return forms[2]
    last = value % 10
    if last == 1:
        return forms[0]
    if last in (2, 3, 4):
        return forms[1]
    return forms[2]


def _fmt_date(day: date, *, with_year: bool = True) -> str:
    """«14 марта 1990 года» или «14 марта»."""
    text = f"{day.day} {_MONTHS_GEN[day.month - 1]}"
    if with_year:
        text += f" {day.year} года"
    return text


def _with_period(text: str) -> str:
    text = str(text).strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def _local_date(now: Any) -> date:
    """Локальная дата из now (naive local, aware → системная локальная) или сегодня."""
    if now is None:
        return datetime.now().date()
    if isinstance(now, datetime):
        if now.tzinfo is None:
            return now.date()
        return now.astimezone().date()
    if isinstance(now, date):
        return now
    return datetime.now().date()


def _normalize(text: str) -> str:
    """Нижний регистр, ё→е, без запятых и лишних пробелов/крайней пунктуации."""
    value = str(text).lower().replace("ё", "е")
    value = value.replace(",", " ")
    value = re.sub(r"[!?;:]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value.strip(".…\"'«»()")


_FILLER_RE = re.compile(
    r"^(?:пожалуйста|скажи|подскажи|слушай|слышь|мия|а|ну|и|давай|вот|интересно)\b[\s,]*"
)


def _strip_fillers(text: str) -> str:
    """Убрать вежливые/вводные слова в начале («скажи, пожалуйста, …»)."""
    value = text.strip()
    for _ in range(8):
        updated = _FILLER_RE.sub("", value, count=1).strip()
        if updated == value:
            break
        value = updated
    value = re.sub(r"\s*,?\s*пожалуйста\s*$", "", value).strip()
    return value


# --------------------------------------------------------------------------- #
# разбор дат
# --------------------------------------------------------------------------- #


class _DateProblem(Exception):
    """Внутренняя ошибка с готовым русским текстом для пользователя."""


@dataclass(frozen=True)
class _DateSpec:
    day: int
    month: int
    year: int | None = None
    raw: str = ""
    fixed: date | None = None

    @property
    def has_year(self) -> bool:
        return self.year is not None or self.fixed is not None


_MONTH_FORMS: dict[str, int] = {}
for _number, _forms in enumerate(
    (
        ("январь", "января", "январе", "январю", "январем", "январём"),
        ("февраль", "февраля", "феврале", "февралю", "февралем", "февралём"),
        ("март", "марта", "марте", "марту", "мартом"),
        ("апрель", "апреля", "апреле", "апрелю", "апрелем"),
        ("май", "мая", "мае", "маю", "маем"),
        ("июнь", "июня", "июне", "июню", "июнем"),
        ("июль", "июля", "июле", "июлю", "июлем"),
        ("август", "августа", "августе", "августу", "августом"),
        ("сентябрь", "сентября", "сентябре", "сентябрю", "сентябрем"),
        ("октябрь", "октября", "октябре", "октябрю", "октябрем"),
        ("ноябрь", "ноября", "ноябре", "ноябрю", "ноябрем"),
        ("декабрь", "декабря", "декабре", "декабрю", "декабрем"),
    ),
    start=1,
):
    for _form in _forms:
        _MONTH_FORMS[_form.replace("ё", "е")] = _number

_REL_WORDS: dict[str, int] = {
    "позавчера": -2,
    "вчера": -1,
    "сегодня": 0,
    "завтра": 1,
    "послезавтра": 2,
}

_ISO_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_DMY_DOT_RE = re.compile(r"(?<!\d)(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?!\d)")
_DMY_DASH_RE = re.compile(r"(?<!\d)(\d{1,2})-(\d{1,2})-(\d{2,4})(?!\d)")
_WORD_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\s+([а-я]+)(?:\s+(\d{4}))?(?!\d)")
_REL_RE = re.compile(
    r"(?<![а-яa-z])(послезавтра|позавчера|сегодня|завтра|вчера)(?![а-яa-z])"
)


def _expand_year(token: str | None) -> int | None:
    if token is None:
        return None
    year = int(token)
    if len(token) == 2:
        year = 1900 + year if year >= 30 else 2000 + year
    return year


def _make_date(day: int, month: int, year: int) -> date:
    """Создать дату или бросить _DateProblem с русским объяснением."""
    if year < 1 or year > 9999:
        raise _DateProblem(f"Год {year} вне допустимого диапазона — проверь дату.")
    if not (1 <= month <= 12):
        raise _DateProblem(
            f"Такой даты нет: {day:02d}.{month:02d}"
            + (f".{year:04d}" if year else "")
            + ". Месяц должен быть от 1 до 12."
        )
    try:
        return date(year, month, day)
    except ValueError:
        pass
    if month == 2 and day == 29:
        raise _DateProblem(
            f"Такой даты нет: 29 февраля {year} года — этот год не високосный."
        )
    raise _DateProblem(
        f"Такой даты нет: {day} {_MONTHS_GEN[month - 1]}"
        + (f" {year} года" if year else "")
        + ". Проверь день и месяц."
    )


def _extract_dates(text: str, today: date | None = None) -> list[_DateSpec]:
    """Найти даты в тексте: DD.MM[.YYYY], YYYY-MM-DD, «8 марта [2027]», «завтра»."""
    if today is None:
        today = date.today()
    candidates: list[tuple[int, int, _DateSpec]] = []

    for match in _ISO_RE.finditer(text):
        candidates.append(
            (
                match.start(),
                match.end(),
                _DateSpec(int(match.group(3)), int(match.group(2)), int(match.group(1)), match.group(0)),
            )
        )
    for match in _DMY_DOT_RE.finditer(text):
        candidates.append(
            (
                match.start(),
                match.end(),
                _DateSpec(
                    int(match.group(1)),
                    int(match.group(2)),
                    _expand_year(match.group(3)),
                    match.group(0),
                ),
            )
        )
    for match in _DMY_DASH_RE.finditer(text):
        candidates.append(
            (
                match.start(),
                match.end(),
                _DateSpec(
                    int(match.group(1)),
                    int(match.group(2)),
                    _expand_year(match.group(3)),
                    match.group(0),
                ),
            )
        )
    for match in _WORD_DATE_RE.finditer(text):
        month = _MONTH_FORMS.get(match.group(2))
        if month is None:
            continue
        year = int(match.group(3)) if match.group(3) else None
        candidates.append(
            (
                match.start(),
                match.end(),
                _DateSpec(int(match.group(1)), month, year, match.group(0)),
            )
        )
    for match in _REL_RE.finditer(text):
        moment = today + timedelta(days=_REL_WORDS[match.group(1)])
        candidates.append(
            (
                match.start(),
                match.end(),
                _DateSpec(moment.day, moment.month, moment.year, match.group(0), fixed=moment),
            )
        )

    # Длинное совпадение с тем же началом важнее короткого; перекрытия отбрасываем.
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    result: list[_DateSpec] = []
    last_end = -1
    for start, end, spec in candidates:
        if start < last_end:
            continue
        result.append(spec)
        last_end = end
    return result


def _resolve(spec: _DateSpec, mode: str, today: date) -> date:
    """Превратить спецификацию в дату.

    mode: ``future`` — ближайшее будущее (сегодня подходит), ``past`` — свежее
    прошедшее (сегодня подходит), ``current`` — текущий год для дат без года.
    """
    if spec.fixed is not None:
        return spec.fixed
    if spec.year is not None:
        return _make_date(spec.day, spec.month, spec.year)
    if mode == "current":
        return _make_date(spec.day, spec.month, today.year)
    step = 1 if mode == "future" else -1
    last_error: _DateProblem | None = None
    for delta in range(0, 9):
        year = today.year + step * delta
        if year < 1 or year > 9999:
            break
        try:
            candidate = _make_date(spec.day, spec.month, year)
        except _DateProblem as exc:
            last_error = exc
            continue
        if mode == "future" and candidate >= today:
            return candidate
        if mode == "past" and candidate <= today:
            return candidate
    if last_error is not None:
        raise last_error
    raise _DateProblem("Не получилось подобрать подходящий год для этой даты.")


def _known_date(spec: _DateSpec) -> date | None:
    if spec.fixed is not None:
        return spec.fixed
    if spec.year is None:
        return None
    return _make_date(spec.day, spec.month, spec.year)


def _pair_dates(first: _DateSpec, second: _DateSpec, today: date) -> tuple[date, date]:
    """Даты для «между A и B» по правилам из docstring модуля (A <= B)."""
    left = _known_date(first)
    right = _known_date(second)
    if left is not None and right is not None:
        return left, right
    if left is None and right is None:
        base_year = today.year
        last_error: _DateProblem | None = None
        start: date | None = None
        for delta in range(0, 9):
            try:
                start = _make_date(first.day, first.month, base_year + delta)
                break
            except _DateProblem as exc:
                last_error = exc
        if start is None:
            raise last_error or _DateProblem("Не получилось подобрать год для первой даты.")
        for delta in range(0, 9):
            try:
                candidate = _make_date(second.day, second.month, start.year + delta)
            except _DateProblem as exc:
                last_error = exc
                continue
            if candidate >= start:
                return start, candidate
        raise last_error or _DateProblem("Не получилось подобрать год для второй даты.")
    if left is not None:  # вторая без года: тот же год или следующий
        last_error = None
        for delta in range(0, 9):
            try:
                candidate = _make_date(second.day, second.month, left.year + delta)
            except _DateProblem as exc:
                last_error = exc
                continue
            if candidate >= left:
                return left, candidate
        raise last_error or _DateProblem("Не получилось подобрать год для второй даты.")
    # первая без года, вторая с годом: тот же год или предыдущий
    assert right is not None
    last_error = None
    for delta in range(0, 9):
        try:
            candidate = _make_date(first.day, first.month, right.year - delta)
        except _DateProblem as exc:
            last_error = exc
            continue
        if candidate <= right:
            return candidate, right
    raise last_error or _DateProblem("Не получилось подобрать год для первой даты.")


def _extract_count(text: str) -> int | None:
    """Число из «5», «десять», «какая дата была пять» (цифры или слова)."""
    value = text.strip(" ,")
    filler = re.compile(
        r"^(?:какая|какое|какого|что|за|дата|число|числа|была|было|был|будет|"
        r"ровно|еще|тоже|это|а|и|мне)\b[\s,]*"
    )
    for _ in range(10):
        updated = filler.sub("", value, count=1).strip()
        if updated == value:
            break
        value = updated
    value = value.strip(" ,")
    if not value:
        return None
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    try:
        from .calc import words_to_number

        parsed = words_to_number(value)
    except Exception:  # noqa: BLE001 — числительные только как бонус
        parsed = None
    return int(parsed) if parsed is not None else None


# --------------------------------------------------------------------------- #
# калькулятор дат
# --------------------------------------------------------------------------- #


def _is_age_question(text: str) -> bool:
    if "сколько" not in text or "лет" not in text:
        return False
    return any(stem in text for stem in ("родил", "родив", "рожд"))


def _answer_age(text: str, today: date) -> str | None:
    specs = _extract_dates(text, today)
    if not specs:
        return None
    spec = next((item for item in specs if item.year is not None), specs[0])
    if spec.year is None:
        return "Чтобы посчитать возраст, нужен год рождения — например, 14 марта 1990."
    birth = _make_date(spec.day, spec.month, spec.year)
    if birth > today:
        return "Дата рождения в будущем — проверь год."
    years = today.year - birth.year - (
        (today.month, today.day) < (birth.month, birth.day)
    )
    form = _plural_ru(years, _YEARS_FORMS)
    if re.search(r"(?<![а-я])мне(?![а-я])", text):
        return f"Тебе {years} {form}."
    return f"Человеку, родившемуся {_fmt_date(birth, with_year=True)}, — {years} {form}."


def _answer_weekday(text: str, today: date) -> str | None:
    specs = _extract_dates(text, today)
    if not specs:
        return None
    spec = specs[0]
    if spec.has_year:
        target = _resolve(spec, "current", today)
    elif re.search(r"(?<![а-я])был(?:а|о|и)?(?![а-я])", text):
        target = _resolve(spec, "past", today)
    elif re.search(r"(?<![а-я])будет(?![а-я])", text):
        target = _resolve(spec, "future", today)
    else:
        target = _resolve(spec, "current", today)
    return f"{_fmt_date(target, with_year=True)} — {_WEEKDAYS[target.weekday()]}."


def _answer_between(first_text: str, second_text: str, today: date) -> str | None:
    first_specs = _extract_dates(first_text, today)
    second_specs = _extract_dates(second_text, today)
    if not first_specs or not second_specs:
        return None
    first, second = first_specs[0], second_specs[0]
    left, right = _pair_dates(first, second, today)
    if left > right:
        left, right = right, left
    days = (right - left).days
    show_year = (
        first.has_year
        or second.has_year
        or left.year != today.year
        or right.year != today.year
    )
    return (
        f"Между {_fmt_date(left, with_year=show_year)} и {_fmt_date(right, with_year=show_year)}"
        f" — {days} {_plural_ru(days, _DAYS_FORMS)}."
    )


_NEW_YEAR_RE = re.compile(r"нов(?:ый|ого|ому|ым|ом)?\s+год(?:а|у|ом)?")


def _answer_countdown(tail: str, today: date) -> str | None:
    if _NEW_YEAR_RE.search(tail):
        target = date(today.year, 1, 1)
        if target < today:
            target = date(today.year + 1, 1, 1)
        days = (target - today).days
        reply = f"До Нового года — {days} {_plural_ru(days, _DAYS_FORMS)}."
        if days == 0:
            reply += " Это уже сегодня."
        return reply
    specs = _extract_dates(tail, today)
    if not specs:
        return None
    spec = specs[0]
    target = _resolve(spec, "future", today)
    days = (target - today).days
    label = _fmt_date(target, with_year=spec.has_year or target.year != today.year)
    if days < 0:
        return (
            f"Эта дата уже прошла: {_fmt_date(target, with_year=True)} было "
            f"{abs(days)} {_plural_ru(days, _DAYS_FORMS)} назад."
        )
    if days == 0:
        return f"До {label} — 0 дней: это уже сегодня."
    return f"До {label} — {days} {_plural_ru(days, _DAYS_FORMS)}."


def _answer_since(tail: str, today: date) -> str | None:
    specs = _extract_dates(tail, today)
    if not specs:
        return None
    spec = specs[0]
    target = _resolve(spec, "past", today)
    days = (today - target).days
    label = _fmt_date(target, with_year=spec.has_year or target.year != today.year)
    if days < 0:
        return (
            f"Эта дата ещё впереди: до {label} — {abs(days)} "
            f"{_plural_ru(days, _DAYS_FORMS)}."
        )
    if days == 0:
        return f"{label} — это сегодня: 0 дней."
    plural = _plural_ru(days, _DAYS_FORMS)
    verb = "прошёл" if plural == "день" else "прошло"
    return f"С {label} {verb} {days} {plural}."


def _answer_days_ago(tail: str, today: date) -> str | None:
    """«сколько дней назад было 1 сентября» → самое свежее прошедшее."""
    specs = _extract_dates(tail, today)
    if not specs:
        return None
    spec = specs[0]
    target = _resolve(spec, "past", today)
    days = (today - target).days
    label = _fmt_date(target, with_year=spec.has_year or target.year != today.year)
    if days < 0:
        return (
            f"Эта дата ещё впереди: до {label} — {abs(days)} "
            f"{_plural_ru(days, _DAYS_FORMS)}."
        )
    if days == 0:
        return f"{label} — это сегодня: 0 дней."
    return f"{label} было {days} {_plural_ru(days, _DAYS_FORMS)} назад."


def _asks_for_date(text: str) -> bool:
    return any(
        marker in text
        for marker in (
            "какая дата",
            "какое число",
            "какого числа",
            "что за дата",
            "что за число",
        )
    )


_UNIT_RE = r"(день|дня|дней|суток|сутки|неделю|недели|недель|неделя)"


def _answer_date_shift(text: str, today: date, *, future: bool) -> str | None:
    if future:
        match = re.search(r"через\s+(.+?)\s*" + _UNIT_RE + r"(?![а-я])", text)
        if match is not None:
            count = _extract_count(match.group(1))
            unit = match.group(2)
        else:
            bare = re.search(r"через\s+(неделю|недели|недель|неделя)(?![а-я])", text)
            if bare is None:
                return None
            count, unit = 1, bare.group(1)
        if count is None or count < 0:
            return None
        days = count * (7 if unit.startswith("недел") else 1)
        target = today + timedelta(days=days)
        return (
            f"Через {days} {_plural_ru(days, _DAYS_FORMS)} будет "
            f"{_fmt_date(target, with_year=True)}, {_WEEKDAYS[target.weekday()]}."
        )
    match = re.search(r"(.+?)\s*" + _UNIT_RE + r"\s+назад(?![а-я])", text)
    if match is None:
        return None
    count = _extract_count(match.group(1))
    unit = match.group(2)
    if count is None or count < 0:
        return None
    days = count * (7 if unit.startswith("недел") else 1)
    target = today - timedelta(days=days)
    return (
        f"{days} {_plural_ru(days, _DAYS_FORMS)} назад было "
        f"{_fmt_date(target, with_year=True)}, {_WEEKDAYS[target.weekday()]}."
    )


def _answer_dates(text: str, today: date) -> str | None:
    if _is_age_question(text):
        return _answer_age(text, today)

    if "день недели" in text:
        return _answer_weekday(text, today)

    match = re.search(r"(?<![а-я])между\s+(.+?)\s+и\s+(.+)$", text)
    if match is None:
        match = re.search(r"(?<![а-я])от\s+(.+?)\s+до\s+(.+)$", text)
    if match is not None and any(
        marker in text for marker in ("сколько", "дней", "дня", "день", "суток", "разница")
    ):
        reply = _answer_between(match.group(1), match.group(2), today)
        if reply is not None:
            return reply

    match = re.match(
        r"^сколько\s+(?:(?:дней|дня|день|суток)\s+)?(?:осталось|остается)?\s*до\s+(.+)$",
        text,
    )
    if match is not None:
        reply = _answer_countdown(match.group(1), today)
        if reply is not None:
            return reply

    match = re.match(
        r"^сколько\s+(?:дней|дня|день|суток)\s+назад\s+(?:было|был|была|были)?\s*(.+)$",
        text,
    )
    if match is not None:
        reply = _answer_days_ago(match.group(1), today)
        if reply is not None:
            return reply

    if "через" in text and _asks_for_date(text):
        reply = _answer_date_shift(text, today, future=True)
        if reply is not None:
            return reply
    if "назад" in text and _asks_for_date(text):
        reply = _answer_date_shift(text, today, future=False)
        if reply is not None:
            return reply

    match = re.match(
        r"^сколько\s+(?:(?:дней|дня|день|суток)\s+)?"
        r"(?:прошло|прошел|прошла|минуло)\s+(?:с|со|после|от)\s+(.+)$",
        text,
    )
    if match is None:
        match = re.match(
            r"^сколько\s+(?:дней|дня|день|суток)\s+(?:с|со|после)\s+(.+)$", text
        )
    if match is not None:
        reply = _answer_since(match.group(1), today)
        if reply is not None:
            return reply
    return None


# --------------------------------------------------------------------------- #
# мировое время: фиксированные смещения (без DST и без zoneinfo)
# --------------------------------------------------------------------------- #


# (имя в именительном падеже, «в …» предложный, смещение UTC в часах, доп. алиасы)
_CITY_ROWS: tuple[tuple[str, str, float, tuple[str, ...]], ...] = (
    ("Москва", "Москве", 3.0, ("москву", "moscow")),
    (
        "Санкт-Петербург",
        "Санкт-Петербурге",
        3.0,
        ("санкт петербург", "санкт петербурге", "петербург", "петербурге",
         "питер", "питере", "st petersburg", "saint petersburg"),
    ),
    ("Казань", "Казани", 3.0, ()),
    ("Нижний Новгород", "Нижнем Новгороде", 3.0, ("нижнем новгороде",)),
    ("Ростов-на-Дону", "Ростове-на-Дону", 3.0, ("ростов на дону", "ростове на дону")),
    ("Сочи", "Сочи", 3.0, ()),
    ("Калининград", "Калининграде", 2.0, ()),
    ("Самара", "Самаре", 4.0, ()),
    ("Екатеринбург", "Екатеринбурге", 5.0, ()),
    ("Уфа", "Уфе", 5.0, ()),
    ("Пермь", "Перми", 5.0, ("перми",)),
    ("Челябинск", "Челябинске", 5.0, ()),
    ("Омск", "Омске", 6.0, ()),
    ("Новосибирск", "Новосибирске", 7.0, ()),
    ("Красноярск", "Красноярске", 7.0, ()),
    ("Иркутск", "Иркутске", 8.0, ()),
    ("Владивосток", "Владивостоке", 10.0, ()),
    ("Хабаровск", "Хабаровске", 10.0, ()),
    ("Лондон", "Лондоне", 0.0, ("london",)),
    ("Лиссабон", "Лиссабоне", 0.0, ("lisbon",)),
    ("Париж", "Париже", 1.0, ("paris",)),
    ("Берлин", "Берлине", 1.0, ("berlin",)),
    ("Рим", "Риме", 1.0, ("rome",)),
    ("Мадрид", "Мадриде", 1.0, ("madrid",)),
    ("Амстердам", "Амстердаме", 1.0, ("amsterdam",)),
    ("Брюссель", "Брюсселе", 1.0, ("brussels",)),
    ("Вена", "Вене", 1.0, ("vienna",)),
    ("Прага", "Праге", 1.0, ("prague",)),
    ("Варшава", "Варшаве", 1.0, ("warsaw",)),
    ("Стокгольм", "Стокгольме", 1.0, ("stockholm",)),
    ("Осло", "Осло", 1.0, ()),
    ("Цюрих", "Цюрихе", 1.0, ("zurich",)),
    ("Хельсинки", "Хельсинки", 2.0, ("helsinki",)),
    ("Киев", "Киеве", 2.0, ("kyiv", "kiev")),
    ("Афины", "Афинах", 2.0, ("athens",)),
    ("Бухарест", "Бухаресте", 2.0, ("bucharest",)),
    ("Каир", "Каире", 2.0, ("cairo",)),
    ("Тель-Авив", "Тель-Авиве", 2.0, ("тель авив", "тель авиве", "tel aviv")),
    ("Минск", "Минске", 3.0, ("minsk",)),
    ("Стамбул", "Стамбуле", 3.0, ("istanbul",)),
    ("Доха", "Дохе", 3.0, ("doha",)),
    ("Эр-Рияд", "Эр-Рияде", 3.0, ("эр рияд", "эр рияде", "riyadh")),
    ("Дубай", "Дубае", 4.0, ("dubai",)),
    ("Тбилиси", "Тбилиси", 4.0, ("tbilisi",)),
    ("Ереван", "Ереване", 4.0, ("yerevan",)),
    ("Баку", "Баку", 4.0, ("baku",)),
    ("Тегеран", "Тегеране", 3.5, ("tehran",)),
    ("Алматы", "Алматы", 5.0, ("алма-ата", "almaty")),
    ("Ташкент", "Ташкенте", 5.0, ("tashkent",)),
    ("Астана", "Астане", 5.0, ("astana",)),
    ("Карачи", "Карачи", 5.0, ("karachi",)),
    ("Дели", "Дели", 5.5, ("delhi",)),
    ("Бишкек", "Бишкеке", 6.0, ("bishkek",)),
    ("Дакка", "Дакке", 6.0, ("dhaka",)),
    ("Бангкок", "Бангкоке", 7.0, ("bangkok",)),
    ("Джакарта", "Джакарте", 7.0, ("jakarta",)),
    ("Ханой", "Ханое", 7.0, ("hanoi",)),
    ("Пекин", "Пекине", 8.0, ("beijing",)),
    ("Шанхай", "Шанхае", 8.0, ("shanghai",)),
    ("Сингапур", "Сингапуре", 8.0, ("singapore",)),
    ("Гонконг", "Гонконге", 8.0, ("hong kong",)),
    ("Тайбэй", "Тайбэе", 8.0, ("taipei",)),
    ("Манила", "Маниле", 8.0, ("manila",)),
    ("Куала-Лумпур", "Куала-Лумпуре", 8.0, ("куала лумпур", "куала лумпуре", "kuala lumpur")),
    ("Перт", "Перте", 8.0, ("perth",)),
    ("Токио", "Токио", 9.0, ("tokyo",)),
    ("Сеул", "Сеуле", 9.0, ("seoul",)),
    ("Аделаида", "Аделаиде", 9.5, ("adelaide",)),
    ("Сидней", "Сиднее", 10.0, ("sydney",)),
    ("Мельбурн", "Мельбурне", 10.0, ("melbourne",)),
    ("Брисбен", "Брисбене", 10.0, ("brisbane",)),
    ("Окленд", "Окленде", 12.0, ("auckland",)),
    ("Веллингтон", "Веллингтоне", 12.0, ("wellington",)),
    ("Нью-Йорк", "Нью-Йорке", -5.0, ("нью йорк", "нью йорке", "new york", "new-york")),
    ("Вашингтон", "Вашингтоне", -5.0, ("washington",)),
    ("Бостон", "Бостоне", -5.0, ("boston",)),
    ("Майами", "Майами", -5.0, ("miami",)),
    ("Торонто", "Торонто", -5.0, ("toronto",)),
    ("Монреаль", "Монреале", -5.0, ("montreal",)),
    ("Гавана", "Гаване", -5.0, ("havana",)),
    ("Чикаго", "Чикаго", -6.0, ("chicago",)),
    ("Хьюстон", "Хьюстоне", -6.0, ("houston",)),
    ("Мехико", "Мехико", -6.0, ("mexico city",)),
    ("Денвер", "Денвере", -7.0, ("denver",)),
    ("Лос-Анджелес", "Лос-Анджелесе", -8.0, ("лос анджелес", "лос анджелесе", "los angeles")),
    ("Сан-Франциско", "Сан-Франциско", -8.0, ("сан франциско", "san francisco")),
    ("Сиэтл", "Сиэтле", -8.0, ("seattle",)),
    ("Ванкувер", "Ванкувере", -8.0, ("vancouver",)),
    ("Анкоридж", "Анкоридже", -9.0, ("anchorage",)),
    ("Гонолулу", "Гонолулу", -10.0, ("honolulu",)),
    ("Рио-де-Жанейро", "Рио-де-Жанейро", -3.0, ("рио де жанейро", "рио", "rio de janeiro")),
    ("Сан-Паулу", "Сан-Паулу", -3.0, ("сан паулу", "сан-пауло", "sao paulo")),
    ("Буэнос-Айрес", "Буэнос-Айресе", -3.0, ("буэнос айрес", "буэнос айресе", "buenos aires")),
)

CITIES: dict[str, float] = {}
_CITY_PREPOSITIONAL: dict[str, str] = {}
_CITY_ALIASES: dict[str, str] = {}
for _name, _prep, _offset, _extra in _CITY_ROWS:
    CITIES[_name] = _offset
    _CITY_PREPOSITIONAL[_name] = _prep
    for _alias in (_name, _prep, *_extra):
        _CITY_ALIASES[_alias.lower().replace("ё", "е")] = _name
_ALIASES_BY_LENGTH = sorted(_CITY_ALIASES, key=len, reverse=True)


def find_city(text: Any) -> str | None:
    """Каноническое имя города из названия/алиаса/фразы («в Нью-Йорке» → «Нью-Йорк»)."""
    if not isinstance(text, str):
        return None
    value = text.lower().replace("ё", "е").strip(" ?!.,;:\"'«»()")
    value = re.sub(r"\s+", " ", value)
    if not value:
        return None
    direct = _CITY_ALIASES.get(value)
    if direct is not None:
        return direct
    for alias in _ALIASES_BY_LENGTH:
        if re.search(rf"(?<![а-яa-z]){re.escape(alias)}(?![а-яa-z])", value):
            return _CITY_ALIASES[alias]
    return None


def _format_offset(offset: float) -> str:
    minutes = int(round(abs(offset) * 60))
    sign = "+" if offset >= 0 else "-"
    hours, rest = divmod(minutes, 60)
    if rest:
        return f"{sign}{hours}:{rest:02d}"
    return f"{sign}{hours}"


def _to_utc(now: Any) -> datetime:
    current = now if isinstance(now, datetime) else datetime.now()
    if current.tzinfo is None:
        current = current.astimezone()  # считается системным локальным временем
    return current.astimezone(timezone.utc)


def world_time(city: Any, *, now: datetime | None = None) -> str | None:
    """Время в городе по фиксированному стандартному смещению UTC (без DST)."""
    canonical = find_city(city)
    if canonical is None:
        return None
    offset = CITIES[canonical]
    local_moment = _to_utc(now) + timedelta(hours=offset)
    return (
        f"В {_CITY_PREPOSITIONAL[canonical]} сейчас {local_moment.strftime('%H:%M')} "
        f"(UTC{_format_offset(offset)})."
    )


_WORLD_TIME_RE = re.compile(
    r"^(?:"
    r"который\s+(?:(?:сейчас|теперь)\s+)?час(?:\s+(?:сейчас|теперь))?"
    r"|сколько\s+(?:(?:сейчас|теперь)\s+)?времени(?:\s+(?:сейчас|теперь))?"
    r"|время(?:\s+(?:сейчас|теперь))?"
    r")\s+в\s+(?:городе\s+)?(.+)$"
)


def _answer_world_time(text: str, now: datetime | None) -> str | None:
    match = _WORLD_TIME_RE.match(text)
    if match is None:
        return None
    tail = re.sub(r"\s+(?:сейчас|теперь)$", "", match.group(1).strip()).strip()
    canonical = find_city(tail)
    if canonical is None:
        return None
    return world_time(canonical, now=now)


# --------------------------------------------------------------------------- #
# календарь праздников
# --------------------------------------------------------------------------- #


HOLIDAYS: dict[tuple[int, int], tuple[str, ...]] = {
    (1, 1): ("Новый год",),
    (1, 7): ("Рождество",),
    (2, 23): ("День защитника Отечества",),
    (3, 1): ("Всемирный день кошек",),
    (3, 8): ("Международный женский день",),
    (5, 1): ("Праздник Весны и Труда",),
    (5, 9): ("День Победы",),
    (6, 12): ("День России",),
    (10, 1): ("Международный день музыки",),
    (10, 4): ("Всемирный день животных",),
    (11, 4): ("День народного единства",),
    (11, 20): ("Всемирный день ребёнка",),
    (12, 21): ("День рождения Мии (3.1)",),
    (12, 31): ("Канун Нового года",),
}


def holidays_on(day: Any) -> list[str]:
    """Названия праздников на конкретную дату (пусто — если их нет)."""
    if isinstance(day, datetime):
        day = day.date()
    return list(HOLIDAYS.get((day.month, day.day), ()))


def upcoming_holidays(start: Any, days: int = 7) -> list[tuple[date, list[str]]]:
    """Праздники в окне [start, start + days - 1] (включительно)."""
    if isinstance(start, datetime):
        start = start.date()
    length = max(1, int(days))
    result: list[tuple[date, list[str]]] = []
    for offset in range(length):
        moment = start + timedelta(days=offset)
        names = holidays_on(moment)
        if names:
            result.append((moment, names))
    return result


def next_holiday(start: Any, *, include_today: bool = True) -> tuple[date, list[str]] | None:
    """Ближайший праздник: начиная с start (или строго после него)."""
    if isinstance(start, datetime):
        start = start.date()
    begin = start if include_today else start + timedelta(days=1)
    for offset in range(0, 367):
        moment = begin + timedelta(days=offset)
        names = holidays_on(moment)
        if names:
            return moment, names
    return None


def _next_holiday_sentence(after: date, today: date, prefix: str) -> str:
    """«Ближайший — 1 января 2027 года: Новый год (через 11 дней).»"""
    found = next_holiday(after, include_today=False)
    if found is None:
        return f"{prefix} праздник в календаре не найден."
    moment, names = found
    days = (moment - today).days
    return (
        f"{prefix} — {_fmt_date(moment, with_year=True)}: {', '.join(names)} "
        f"(через {days} {_plural_ru(days, _DAYS_FORMS)})."
    )


def _holiday_today(today: date) -> str:
    names = holidays_on(today)
    if names:
        return f"Сегодня, {_fmt_date(today, with_year=False)}: {', '.join(names)}."
    return (
        "Сегодня в моём календаре праздников нет. "
        + _next_holiday_sentence(today, today, "Ближайший")
    )


def _holiday_day(day: date, today: date, word: str) -> str:
    label = _fmt_date(day, with_year=day.year != today.year)
    names = holidays_on(day)
    if names:
        return f"{word}, {label}: {', '.join(names)}."
    return (
        f"{word}, {label}, в моём календаре праздников нет. "
        + _next_holiday_sentence(day, today, "Ближайший")
    )


def _holiday_week(today: date) -> str:
    events = upcoming_holidays(today, 7)
    if events:
        parts = [
            f"{_fmt_date(moment, with_year=moment.year != today.year)} — {', '.join(names)}"
            for moment, names in events
        ]
        return "На этой неделе: " + "; ".join(parts) + "."
    end = today + timedelta(days=6)
    return (
        "На этой неделе в моём календаре праздников нет. "
        + _next_holiday_sentence(end, today, "Ближайший")
    )


def _holiday_nearest(today: date, *, include_today: bool, prefix: str) -> str:
    if include_today:
        names = holidays_on(today)
        if names:
            return f"{prefix} — сегодня, {_fmt_date(today, with_year=False)}: {', '.join(names)}."
    return _next_holiday_sentence(today, today, prefix)


_WEEK_MARKERS = (
    "на этой неделе",
    "на неделе",
    "за неделю",
    "на ближайшую неделю",
    "на ближайшие 7 дней",
    "на ближайшие семь дней",
)

_MONTH_HINT_RE = re.compile(
    r"(?<![а-я])(?:январ[а-я]*|феврал[а-я]*|март[а-я]*|апрел[а-я]*|"
    r"ма[йяею]|июн[а-я]*|июл[а-я]*|август[а-я]*|сентябр[а-я]*|"
    r"октябр[а-я]*|ноябр[а-я]*|декабр[а-я]*|месяц[а-я]*)(?![а-я])"
)


def _answer_holidays(text: str, now: datetime | None) -> str | None:
    if "праздник" not in text and "празднуют" not in text:
        return None
    # «Какие праздники в декабре?» / «…в этом месяце?» — вопрос про месяц,
    # его ведёт almanac (3.2); оставляем timefacts только сегодня/завтра/
    # неделю/ближайший праздник (поведение 3.1 сохраняется).
    if _MONTH_HINT_RE.search(text):
        return None
    today = _local_date(now)
    if any(marker in text for marker in _WEEK_MARKERS):
        return _holiday_week(today)
    if re.search(r"(?<![а-я])послезавтра(?![а-я])", text):
        return _holiday_day(today + timedelta(days=2), today, "Послезавтра")
    if re.search(r"(?<![а-я])завтра(?![а-я])", text):
        return _holiday_day(today + timedelta(days=1), today, "Завтра")
    if "следующ" in text:
        return _holiday_nearest(today, include_today=False, prefix="Следующий праздник")
    if "ближайш" in text:
        return _holiday_nearest(today, include_today=True, prefix="Ближайший праздник")
    if "сегодня" in text or "сейчас" in text or "празднуют" in text:
        return _holiday_today(today)
    if re.search(
        r"^(?:какой|какие|что\s+за|что)\s+(?:у\s+нас\s+)?(?:праздник|праздники)(?![а-я])",
        text,
    ):
        return _holiday_today(today)
    return None


# --------------------------------------------------------------------------- #
# погодные окна (через weather.window_answer)
# --------------------------------------------------------------------------- #


_WEATHER_WINDOW_HINTS = (
    "когда лучше выйти гулять",
    "когда лучше выйти на прогулку",
    "когда лучше выйти на улицу",
    "когда лучше погулять",
    "когда лучше гулять",
    "когда лучше пойти гулять",
    "когда можно погулять",
    "когда можно выйти погулять",
    "когда можно выйти на прогулку",
    "когда можно выйти на улицу",
    "когда можно гулять",
    "когда не будет дождя",
    "когда не будет осадков",
    "когда будет сухо",
    "когда будет без дождя",
    "когда перестанет дождь",
    "когда перестанет идти дождь",
    "когда закончится дождь",
    "есть ли сухое окно",
    "есть ли окно для прогулки",
    "погодное окно",
    "погодные окна",
    "окно для прогулки",
    "сухое окно",
    "в какое время лучше гулять",
    "в какое время лучше выйти гулять",
    "в какое время лучше погулять",
)


def _cfg_get(cfg: Any, key: str, default: Any = None) -> Any:
    """Значение из объекта конфига или dict (без исключений наружу)."""
    if cfg is None:
        return default
    if isinstance(cfg, dict):
        return cfg.get(key, default)
    getter = getattr(cfg, "get", None)
    if callable(getter):
        try:
            value = getter(key, default)
            if value is not None:
                return value
        except Exception:  # noqa: BLE001 — чужой конфиг не должен ронять handle
            pass
    return getattr(cfg, key, default)


def _cfg_city(cfg: Any) -> str:
    value = _cfg_get(cfg, "city", None)
    if value in (None, ""):
        section = _cfg_get(cfg, "weather", None)
        if isinstance(section, dict):
            value = section.get("city")
    text = str(value or "").strip()
    return text or "Москва"


def _answer_weather_window(text: str, cfg: Any) -> str | None:
    flat = re.sub(r"[^а-яa-z0-9\s-]", " ", text)
    flat = re.sub(r"\s+", " ", flat).strip()
    if not flat or not any(hint in flat for hint in _WEATHER_WINDOW_HINTS):
        return None
    enabled = _cfg_get(cfg, "weather_enabled", True)
    if enabled is not None and not bool(enabled):
        return "Погода сейчас отключена в настройках."

    hours = 3
    match = re.search(r"(?<![а-яa-z])на\s+(\d+)\s*(?:час(?:а|ов)?|ч)(?![а-яa-z])", flat)
    if match is not None:
        hours = int(match.group(1))
    city = _cfg_city(cfg)
    try:
        from .weather import WeatherError, window_answer
    except Exception as exc:  # noqa: BLE001
        log.warning("timefacts: weather import failed (%s)", type(exc).__name__)
        return "Не получилось проверить погодное окно — сервис погоды недоступен."
    try:
        reply = window_answer(city, hours=hours)
    except WeatherError as exc:
        detail = str(exc).strip() or "сервис погоды временно недоступен"
        return _with_period(f"Не получилось проверить погодное окно: {detail}")
    except Exception as exc:  # noqa: BLE001
        log.warning("timefacts: weather window failed (%s)", type(exc).__name__)
        return "Не получилось проверить погодное окно — сервис погоды временно недоступен."
    if not reply:
        return None
    return str(reply)


# --------------------------------------------------------------------------- #
# публичный вход
# --------------------------------------------------------------------------- #


def _handle(text: Any, now: datetime | None, cfg: Any) -> str | None:
    if not isinstance(text, str):
        return None
    normalized = _normalize(text)
    if not normalized:
        return None
    normalized = _strip_fillers(normalized)
    if not normalized:
        return None

    reply = _answer_weather_window(normalized, cfg)
    if reply is not None:
        return reply
    reply = _answer_world_time(normalized, now)
    if reply is not None:
        return reply
    reply = _answer_holidays(normalized, now)
    if reply is not None:
        return reply
    return _answer_dates(normalized, _local_date(now))


def handle(text: str, *, now: datetime | None = None, cfg: Any = None) -> str | None:
    """Обработать фразу про даты, мировое время, праздники или погодное окно.

    Возвращает короткий русский ответ или ``None``, если фраза не наша.
    Никогда не бросает исключения наружу и не логирует текст пользователя.
    «Который час» без города сюда не относится (возвращается ``None``).
    """
    try:
        return _handle(text, now, cfg)
    except _DateProblem as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 — handle не должен ронять вызывающего
        log.warning("timefacts: сбой обработки (%s)", type(exc).__name__)
        return None
