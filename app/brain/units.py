"""Мия 3.1: карманный конвертер единиц — офлайн, без сети и зависимостей.

Модуль понимает единицы по-русски и по-английски, в типичных голосовых
падежах («километров», «милях», «градусов цельсия», «фунтов», «суток»…), и
умеет разбирать живые фразы:

    >>> convert(10, "км", "мили")            # 6.213711922373339
    >>> convert(100, "градусов цельсия", "фаренгейты")   # 212.0
    >>> parse_conversion("2,5 литра -> миллилитры")
    (2.5, 'l', 'ml')
    >>> convert_text("10 км в мили")
    '10 км = 6.21 мили'

Соглашения (чтобы не было сюрпризов):

* Температура — °C, °F, K. «100 градусов» без уточнения — это Цельсий:
  так почти всегда говорят по-русски. «Минус 40 градусов» тоже Цельсий.
* Данные — двоичные, как в Windows и школьной информатике:
  1 КБ = 1024 байта, 1 МБ = 1024 КБ, 1 ГБ = 1024 МБ, 1 ТБ = 1024 ГБ.
  КиБ/МиБ/ГиБ/ТиБ и KiB/MiB/GiB/TiB — те же значения (они и так двоичные).
  Биты считаются так же: 1 Кбит = 1024 бита, 1 байт = 8 бит.
* Галлон, пинта и кварта — американские жидкие.
* Тонна, tonne и ton здесь — метрическая тонна (1000 кг).
* Миля — сухопутная (1609.344 м), узел — морской (1852 м/ч).
* Месяцы и годы не переводим: их длина неоднозначна (28–31 день, 365–366).

Публичный API: :class:`UnitsError`, :func:`convert`,
:func:`parse_quantity`, :func:`parse_conversion`, :func:`convert_text`,
:func:`format_number`, :func:`format_quantity`, :func:`unit_key`.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

__all__ = [
    "UnitsError",
    "convert",
    "parse_quantity",
    "parse_conversion",
    "convert_text",
    "format_number",
    "format_quantity",
    "unit_key",
]

# Ключи категорий и их русские названия для сообщений об ошибках.
CATEGORY_RU: dict[str, str] = {
    "length": "длина",
    "mass": "масса",
    "temperature": "температура",
    "speed": "скорость",
    "volume": "объём",
    "data": "объём данных",
    "time": "время",
}
# Винительный падеж — для сообщения «нельзя перевести длину в массу».
_CATEGORY_ACC: dict[str, str] = {
    "length": "длину",
    "mass": "массу",
    "temperature": "температуру",
    "speed": "скорость",
    "volume": "объём",
    "data": "объём данных",
    "time": "время",
}


class UnitsError(ValueError):
    """Понятная пользователю ошибка перевода единиц."""


# ------------------------------------------------------------- описание единиц
@dataclass(frozen=True)
class _Unit:
    """Единица измерения: ключ, категория, множитель к базовой и словоформы.

    ``forms`` — три русские формы для вывода: (1, 2–4, 5+/0) — «миля»,
    «мили», «миль». Для дробных чисел берётся вторая форма (родительный
    падеж единственного числа): «6.21 мили», «1.5 часа».
    """

    key: str
    category: str
    factor: float
    forms: tuple[str, str, str]
    aliases: tuple[str, ...] = ()


def _ru(stem: str, endings: str) -> tuple[str, ...]:
    """Русские словоформы: основа + окончания через запятую ('' — исходная)."""
    return tuple(stem + ending for ending in endings.split(","))


# Типичные наборы окончаний.
_M = ",а,ов,у,е,ы,ах,ам,ом"       # метр → метра → метров → метрах …
_F = "а,ы,,у,е,ах,ам,ой,ами"      # тонна → тонны → тонн → тоннах …
_YA = "я,и,ь,ю,е,ях,ям,ей,ями"    # миля → мили → миль → милях …


def _degree_phrases(scale_words: tuple[str, ...]) -> tuple[str, ...]:
    """«градус/градуса/градусов … цельсия» — как говорят в голосовых фразах."""
    return tuple(
        f"{degree} {scale}"
        for degree in _ru("градус", _M)
        for scale in scale_words
    )


def _with_suffix(words: tuple[str, ...], suffix: str) -> tuple[str, ...]:
    return tuple(f"{word}{suffix}" for word in words)


_DEGREE_C = _degree_phrases(("цельсия", "по цельсию"))
_DEGREE_F = _degree_phrases(("фаренгейта", "по фаренгейту"))
_DEGREE_K = _degree_phrases(("кельвина",))
_DEGREE_BARE = _ru("градус", _M)  # без уточнения — Цельсий

_METER_FORMS = _ru("метр", _M)
_KM_FORMS = _ru("километр", _M)
_MILE_FORMS = _ru("мил", _YA)
_KNOT_FORMS = _ru("уз", "ел,ла,лу,лом,ле,лы,лов,лам,лами,лах")


def _bytes_aliases(short: str, short_base: str, full: tuple[str, str], iec: tuple[str, str, str, str]) -> tuple[str, ...]:
    """Алиасы для байтовых единиц: «КБ», «кбайт», «килобайт», «KB», «KiB»…"""
    full_ru, iec_ru = full
    eng, iec_short, iec_eng, iec_eng_full = iec
    return (
        short,
        short_base,
        *_ru(short_base, _M),
        *_ru(full_ru, _M),
        short.lower(), short_base + "s", eng, eng + "s",
        iec_short, iec_short + "s", iec_eng, iec_eng + "s", iec_eng_full, iec_eng_full + "s",
        *_ru(iec_ru, _M),
    )


def _bits_aliases(short: str, full: str, eng_short: str, eng: str) -> tuple[str, ...]:
    return (
        short,
        *_ru(full, _M),
        eng_short, eng_short + "s", eng, eng + "s",
    )


_DEFS: tuple[_Unit, ...] = (
    # ------------------------------------------------------------- длина (м)
    _Unit("mm", "length", 0.001, ("мм", "мм", "мм"),
          ("мм", "mm", *_ru("миллиметр", _M), "millimeter", "millimeters", "millimetre", "millimetres")),
    _Unit("cm", "length", 0.01, ("см", "см", "см"),
          ("см", "cm", *_ru("сантиметр", _M), "centimeter", "centimeters", "centimetre", "centimetres")),
    _Unit("m", "length", 1.0, ("м", "м", "м"),
          ("м", "m", *_METER_FORMS, "meter", "meters", "metre", "metres")),
    _Unit("km", "length", 1000.0, ("км", "км", "км"),
          ("км", "km", *_KM_FORMS, "kilometer", "kilometers", "kilometre", "kilometres")),
    _Unit("mile", "length", 1609.344, ("миля", "мили", "миль"),
          ("mi", *_MILE_FORMS, "mile", "miles")),
    _Unit("foot", "length", 0.3048, ("фут", "фута", "футов"),
          ("ft", *_ru("фут", _M), "foot", "feet")),
    _Unit("inch", "length", 0.0254, ("дюйм", "дюйма", "дюймов"),
          ("in", *_ru("дюйм", _M), "inch", "inches")),
    _Unit("yard", "length", 0.9144, ("ярд", "ярда", "ярдов"),
          ("yd", *_ru("ярд", _M), "yard", "yards")),
    # ------------------------------------------------------------- масса (кг)
    _Unit("mg", "mass", 1e-6, ("мг", "мг", "мг"),
          ("мг", "mg", *_ru("миллиграмм", _M), "milligram", "milligrams", "milligramme", "milligrammes")),
    _Unit("g", "mass", 0.001, ("г", "г", "г"),
          ("г", "g", *_ru("грамм", _M), "gram", "grams", "gramme", "grammes")),
    _Unit("kg", "mass", 1.0, ("кг", "кг", "кг"),
          ("кг", "kg", *_ru("килограмм", _M), "kilo", "kilos", "кило",
           "kilogram", "kilograms", "kilogramme", "kilogrammes")),
    _Unit("tonne", "mass", 1000.0, ("тонна", "тонны", "тонн"),
          ("т", "t", *_ru("тонн", _F), "ton", "tons", "tonne", "tonnes", "metric ton", "metric tons")),
    _Unit("pound", "mass", 0.45359237, ("фунт", "фунта", "фунтов"),
          ("lb", "lbs", *_ru("фунт", _M), "pound", "pounds")),
    _Unit("ounce", "mass", 0.028349523125, ("унция", "унции", "унций"),
          ("oz", *_ru("унци", "я,и,й,ю,ях,ям,ей,ями"), "ounce", "ounces")),
    # ------------------------------------------------------------- температура
    _Unit("c", "temperature", 1.0, ("°C", "°C", "°C"),
          ("c", "°c", "°с", "℃", "celsius", "centigrade", "celcius",
           "degree celsius", "degrees celsius", "deg c", "degc",
           *_ru("цельси", "й,я,ю,и,ем,ях,ям,ев,ями"), "по цельсию",
           *_DEGREE_BARE, *_DEGREE_C)),
    _Unit("f", "temperature", 1.0, ("°F", "°F", "°F"),
          ("f", "°f", "℉", "fahrenheit",
           "degree fahrenheit", "degrees fahrenheit", "deg f", "degf",
           *_ru("фаренгейт", _M), "по фаренгейту", *_DEGREE_F)),
    _Unit("k", "temperature", 1.0, ("K", "K", "K"),
          ("k", "к", "°k", "°к", "kelvin", "kelvins", "degree kelvin", "degrees kelvin",
           *_ru("кельвин", _M), *_DEGREE_K)),
    # ------------------------------------------------------------- скорость (м/с)
    _Unit("kmh", "speed", 1000.0 / 3600.0, ("км/ч", "км/ч", "км/ч"),
          ("км/ч", "км/час", "км в час", "km/h", "kmh", "kph", "km/hr",
           "km per hour", "kilometer per hour", "kilometers per hour",
           "kilometre per hour", "kilometres per hour",
           *_with_suffix(_KM_FORMS, " в час"))),
    _Unit("mps", "speed", 1.0, ("м/с", "м/с", "м/с"),
          ("м/с", "м/сек", "м в секунду", "м в сек", "m/s", "mps", "m/sec",
           "m per second", "meter per second", "meters per second",
           "metre per second", "metres per second",
           *_with_suffix(_METER_FORMS, " в секунду"))),
    _Unit("mph", "speed", 0.44704, ("миль/ч", "миль/ч", "миль/ч"),
          ("mph", "миль/ч", "миль/час", "mi/h", "mi/hr",
           "mile per hour", "miles per hour", "miles/hour", "mile/hour",
           *_with_suffix(_MILE_FORMS, " в час"))),
    _Unit("knot", "speed", 1852.0 / 3600.0, ("узел", "узла", "узлов"),
          ("kt", "kts", "knot", "knots", *_KNOT_FORMS,
           "морской узел", "морского узла", "морские узлы", "морских узлов",
           "морским узлам", "морскими узлами", "морских узлах")),
    # ------------------------------------------------------------- объём (л)
    _Unit("ml", "volume", 0.001, ("мл", "мл", "мл"),
          ("мл", "ml", "cc", "см3", "cm3", *_ru("миллилитр", _M),
           "milliliter", "milliliters", "millilitre", "millilitres",
           "cubic centimeter", "cubic centimeters", "cubic centimetre", "cubic centimetres",
           "кубический сантиметр", "кубического сантиметра", "кубические сантиметры",
           "кубических сантиметров", "кубическим сантиметрам", "кубическими сантиметрами",
           "кубических сантиметрах")),
    _Unit("l", "volume", 1.0, ("л", "л", "л"),
          ("л", "l", "дм3", "dm3", *_ru("литр", _M), "liter", "liters", "litre", "litres",
           "cubic decimeter", "cubic decimeters", "cubic decimetre", "cubic decimetres",
           "кубический дециметр", "кубического дециметра", "кубические дециметры",
           "кубических дециметров", "кубическим дециметрам", "кубическими дециметрами",
           "кубических дециметрах")),
    _Unit("m3", "volume", 1000.0, ("м³", "м³", "м³"),
          ("м3", "m3", "m^3", "м^3", "куб", "куба", "кубу", "кубе", "кубы",
           "кубов", "кубам", "кубами", "кубах", "кубом",
           *_ru("кубометр", _M), *_ru("кубический метр", ""),
           "кубического метра", "кубическому метру", "кубическом метре",
           "кубические метры", "кубических метров", "кубическим метрам",
           "кубическими метрами", "кубических метрах",
           "cubic meter", "cubic meters", "cubic metre", "cubic metres",
           "куб.м", "куб. м", "куб м")),
    _Unit("pint", "volume", 0.473176473, ("пинта", "пинты", "пинт"),
          ("pint", "pints", *_ru("пинт", _F))),
    _Unit("quart", "volume", 0.946352946, ("кварта", "кварты", "кварт"),
          ("qt", "quart", "quarts", *_ru("кварт", _F))),
    _Unit("gallon", "volume", 3.785411784, ("галлон", "галлона", "галлонов"),
          ("gal", "gallon", "gallons", *_ru("галлон", _M))),
    # ------------------------------------------------------------- данные (байт)
    _Unit("bit", "data", 0.125, ("бит", "бита", "бит"),
          _bits_aliases("bit", "бит", "bit", "bit") + ("бит",)),
    _Unit("kbit", "data", 128.0, ("Кбит", "Кбит", "Кбит"),
          _bits_aliases("кбит", "килобит", "kbit", "kilobit")),
    _Unit("mbit", "data", 131072.0, ("Мбит", "Мбит", "Мбит"),
          _bits_aliases("мбит", "мегабит", "mbit", "megabit")),
    _Unit("gbit", "data", 134217728.0, ("Гбит", "Гбит", "Гбит"),
          _bits_aliases("гбит", "гигабит", "gbit", "gigabit")),
    _Unit("tbit", "data", 17179869184.0, ("Тбит", "Тбит", "Тбит"),
          _bits_aliases("тбит", "терабит", "tbit", "terabit")),
    _Unit("byte", "data", 1.0, ("байт", "байта", "байт"),
          (*_ru("байт", _M), "byte", "bytes")),
    _Unit("kb", "data", 1024.0, ("КБ", "КБ", "КБ"),
          _bytes_aliases("кб", "кбайт", ("килобайт", "кибибайт"), ("kb", "kilobyte", "kib", "kibibyte"))),
    _Unit("mb", "data", 1024.0 ** 2, ("МБ", "МБ", "МБ"),
          _bytes_aliases("мб", "мбайт", ("мегабайт", "мебибайт"), ("mb", "megabyte", "mib", "mebibyte"))),
    _Unit("gb", "data", 1024.0 ** 3, ("ГБ", "ГБ", "ГБ"),
          _bytes_aliases("гб", "гбайт", ("гигабайт", "гибибайт"), ("gb", "gigabyte", "gib", "gibibyte"))),
    _Unit("tb", "data", 1024.0 ** 4, ("ТБ", "ТБ", "ТБ"),
          _bytes_aliases("тб", "тбайт", ("терабайт", "тебибайт"), ("tb", "terabyte", "tib", "tebibyte"))),
    # ------------------------------------------------------------- время (секунда)
    _Unit("ms", "time", 0.001, ("мс", "мс", "мс"),
          ("мс", "ms", "msec", *_ru("миллисекунд", _F), "millisecond", "milliseconds")),
    _Unit("s", "time", 1.0, ("секунда", "секунды", "секунд"),
          ("с", "сек", "s", "sec", "secs", *_ru("секунд", _F), "second", "seconds")),
    _Unit("min", "time", 60.0, ("минута", "минуты", "минут"),
          ("мин", "min", "mins", *_ru("минут", _F), "minute", "minutes")),
    _Unit("h", "time", 3600.0, ("час", "часа", "часов"),
          ("ч", "h", "hr", "hrs", *_ru("час", _M), "hour", "hours")),
    _Unit("day", "time", 86400.0, ("день", "дня", "дней"),
          ("day", "days", "дни", "днями", *_ru("д", "ень,ня,ней,ню,не,нях,ням,нем"),
           "дн", "сутки", "суток", "суткам", "сутках", "сутками")),
    _Unit("week", "time", 604800.0, ("неделя", "недели", "недель"),
          ("wk", "wks", "нед", *_ru("недел", _YA), "week", "weeks")),
)

_UNITS: dict[str, _Unit] = {unit.key: unit for unit in _DEFS}

# ----------------------------------------------------------------------- алиасы
_TRANSLIT = str.maketrans({
    "ё": "е", "Ё": "Е",
    "−": "-", "–": "-", "—": "-", "―": "-",
    "²": "2", "³": "3", "℃": "°c", "℉": "°f",
    "º": "°", "˚": "°", "⁰": "°",
    "\u00a0": " ", "\u202f": " ", "\u2009": " ",
})


def _norm_unit_name(value: str) -> str:
    """Нормализовать название единицы для поиска в словаре алиасов."""
    text = str(value).casefold().translate(_TRANSLIT)
    text = re.sub(r"°\s+", "°", text)
    text = re.sub(r"\s*/\s*", "/", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip(" \t\n.,;:!?…\"'«»()[]")


def _build_alias_map() -> dict[str, str]:
    table: dict[str, str] = {}
    for unit in _DEFS:
        candidates = (unit.key, *unit.aliases)
        for alias in candidates:
            norm = _norm_unit_name(alias)
            if not norm:
                continue
            previous = table.get(norm)
            if previous is not None and previous != unit.key:
                raise RuntimeError(f"конфликт алиаса единиц: {alias!r} → {previous} и {unit.key}")
            table[norm] = unit.key
    return table


_ALIASES: dict[str, str] = _build_alias_map()
_ALIAS_KEYS_LONGEST_FIRST: tuple[str, ...] = tuple(
    sorted(_ALIASES, key=lambda alias: (-len(alias), alias))
)
_UNIT_AT_RE = re.compile(
    "(?:" + "|".join(re.escape(alias) for alias in _ALIAS_KEYS_LONGEST_FIRST) + r")(?![a-zа-яё0-9/])"
)


def unit_key(name: str) -> str:
    """Вернуть канонический ключ единицы (``'km'``, ``'mile'``, ``'c'``…).

    Принимает любые алиасы: «километров», «милях», «°F», «фунты», «GB».
    Неизвестная единица → :class:`UnitsError`.
    """
    return _resolve_unit(name).key


def _resolve_unit(name: str) -> _Unit:
    if not isinstance(name, str):
        raise UnitsError("название единицы должно быть строкой")
    norm = _norm_unit_name(name)
    key = _ALIASES.get(norm)
    if key is None:
        cleaned = name.strip()
        if not cleaned:
            raise UnitsError("не указана единица измерения")
        raise UnitsError(
            f"не знаю единицу «{cleaned}». Примеры: км, мили, кг, фунты, литры, "
            "°C, °F, КБ, МБ, часы, минуты."
        )
    return _UNITS[key]


# ------------------------------------------------------------- сами вычисления
def _as_number(value: object) -> float:
    """Привести значение к конечному float или выдать понятную ошибку."""
    if isinstance(value, bool):
        raise UnitsError("логическое значение — не число")
    if isinstance(value, str):
        raw = value.strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
        try:
            number = float(raw)
        except ValueError:
            raise UnitsError(f"не число: «{value.strip()}»") from None
    else:
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise UnitsError(f"не число: {value!r}") from None
    if not math.isfinite(number):
        raise UnitsError("число должно быть конечным — не NaN и не бесконечность")
    return number


def _to_celsius(value: float, key: str) -> float:
    if key == "c":
        return value
    if key == "f":
        return (value - 32.0) * 5.0 / 9.0
    return value - 273.15  # key == "k"


def _from_celsius(value: float, key: str) -> float:
    if key == "c":
        return value
    if key == "f":
        return value * 9.0 / 5.0 + 32.0
    return value + 273.15  # key == "k"


def convert(value: float, from_unit: str, to_unit: str) -> float:
    """Перевести ``value`` из ``from_unit`` в ``to_unit``.

    Примеры: ``convert(10, 'км', 'мили')``, ``convert(0, 'C', 'F')``,
    ``convert(2.5, 'литра', 'миллилитры')``. Неизвестная единица или
    несовместимые категории (длина → масса) → :class:`UnitsError`.
    """
    number = _as_number(value)
    src = _resolve_unit(from_unit)
    dst = _resolve_unit(to_unit)
    if src.category != dst.category:
        raise UnitsError(
            f"нельзя перевести {_CATEGORY_ACC[src.category]} в {_CATEGORY_ACC[dst.category]}: "
            f"«{src.forms[2]}» и «{dst.forms[2]}» — разные величины"
        )
    if src.key == dst.key:
        return 0.0 if number == 0 else float(number)
    if src.category == "temperature":
        result = _from_celsius(_to_celsius(number, src.key), dst.key)
    else:
        result = number * src.factor / dst.factor
    if not math.isfinite(result):
        raise UnitsError("результат слишком большой для расчёта")
    result = float(result)
    return 0.0 if result == 0 else result


# ------------------------------------------------------------- разбор фраз
_NUMBER_RE = re.compile(
    r"(?<![\w.,-])"
    r"(?:(?P<word>минус|minus|плюс|plus)\s+)?"
    r"(?P<sign>[+-])?"
    r"(?P<num>\d{1,3}(?: \d{3})+|\d+)"
    r"(?:[.,](?P<frac>\d+))?"
)
_STANDALONE_DASH_RE = re.compile(r"(?<!\d)\s+-\s+(?!\d)")
_RANGE_RE = re.compile(r"\d\s*-\s*\d")
_CONVERSION_MARKERS_RE = re.compile(r" в | во | to | into | in |сколько")
_ARROW_RE = re.compile(r"\s*(?:->|=>|→|⇒|⟶|=)\s*")
_SLASH_RE = re.compile(r"\s*/\s*")
_SPACES_RE = re.compile(r"\s+")
_SEP_RE = re.compile(r"^(?:в|во|to|into|in)\s+(.+)$")
_HOW_MANY_RE = re.compile(
    r"^(?:(?:а|и|ну|так)\s+)?(?:сколько(?:\s+же)?|how\s+many)\s+(?P<rest>.+)$"
)
_SPLIT_SEP_RE = re.compile(r"\s+(?:в|во|in)\s+")
_LEAD_FILLER_RE = re.compile(r"^(?:это|будет|же|ровно|это\s+будет)\s+")
_LEAD_PREP_RE = re.compile(r"^(?:в|во)\s+")
_TRAIL_FILLER_RE = re.compile(
    r"(?:[\s,]*(?:пожалуйста|пж|плз|please|сколько\s+это\s+будет|сколько\s+будет|это\s+будет))+$"
)
_TRAIL_PUNCT = " \t\n.,;:!?…\"'«»()[]"
_QUOTES_RE = re.compile(r"[«»“”\"]")


def _normalize_text(value: str) -> str:
    """Привести фразу к виду, удобному для разбора (нижний регистр и т. п.)."""
    if not isinstance(value, str):
        raise UnitsError("текст для перевода единиц должен быть строкой")
    text = value.casefold().translate(_TRANSLIT)
    text = _QUOTES_RE.sub(" ", text)
    text = _ARROW_RE.sub(" в ", text)
    text = _STANDALONE_DASH_RE.sub(" ", text)
    text = re.sub(r"°\s+", "°", text)
    text = _SLASH_RE.sub("/", text)
    text = _SPACES_RE.sub(" ", text).strip()
    return text


def _number_from_match(match: re.Match[str]) -> float:
    raw = match.group("num").replace(" ", "")
    frac = match.group("frac")
    if frac:
        raw = f"{raw}.{frac}"
    number = float(raw)
    word = (match.group("word") or "").casefold()
    sign = match.group("sign") or ""
    if word in ("минус", "minus") or sign == "-":
        number = -number
    return 0.0 if number == 0 else number


def _match_unit_after(text: str, pos: int) -> tuple[str, int] | None:
    """Найти самую длинную единицу, начинающуюся сразу после позиции ``pos``."""
    rest = text[pos:]
    stripped = rest.lstrip()
    offset = len(rest) - len(stripped)
    match = _UNIT_AT_RE.match(stripped)
    if match is None:
        return None
    alias = match.group(0)
    if alias not in _ALIASES:
        return None
    return alias, pos + offset + match.end()


def _find_quantity(text: str) -> tuple[float, str, int] | None:
    """Найти первое «число + единица» в нормализованной фразе."""
    for match in _NUMBER_RE.finditer(text):
        unit_match = _match_unit_after(text, match.end())
        if unit_match is None:
            continue
        alias, end = unit_match
        key = _ALIASES[alias]
        return _number_from_match(match), key, end
    return None


def _parse_full_quantity(fragment: str) -> tuple[float, str] | None:
    """Разобрать фразу, которая должна целиком быть «число + единица»."""
    cleaned = fragment.strip().strip(" \t\n.,;:!?…")
    found = _find_quantity(cleaned)
    if found is None:
        return None
    value, key, end = found
    if cleaned[end:].strip():
        return None
    return value, key


def parse_quantity(text: str) -> tuple[float, str] | None:
    """Найти в тексте первое «число + единица».

    Возвращает ``(value, canonical_unit)``, например
    ``parse_quantity("100 градусов цельсия") == (100.0, 'c')``, или ``None``,
    если числа с известной единицей во фразе нет. Понимает десятичную запятую,
    «минус 40», «1 000 метров», «2,5 литра», «32F». Неизвестная единица просто
    не считается совпадением (для строгой проверки используйте
    :func:`convert` / :func:`convert_text`).
    """
    norm = _normalize_text(text)
    if not norm:
        return None
    if _RANGE_RE.search(norm):
        return None
    found = _find_quantity(norm)
    if found is None:
        return None
    return found[0], found[1]


def _clean_destination(text: str) -> str:
    value = text.strip().strip(_TRAIL_PUNCT)
    previous = None
    while previous != value:
        previous = value
        value = _LEAD_FILLER_RE.sub("", value)
        value = _LEAD_PREP_RE.sub("", value)
        value = _TRAIL_FILLER_RE.sub("", value).strip().strip(_TRAIL_PUNCT)
    return value.strip()


def _destination_unit(text: str) -> _Unit:
    cleaned = _clean_destination(text)
    if not cleaned:
        raise UnitsError(
            "не поняла, во что переводить. Скажи, например: «10 км в мили»."
        )
    return _resolve_unit(cleaned)


def _parse_how_many(norm: str) -> tuple[float, str, str] | None:
    """«сколько миль в 10 километрах» → (10.0, 'km', 'mile')."""
    match = _HOW_MANY_RE.match(norm)
    if match is None:
        return None
    rest = match.group("rest").strip()
    splits = list(_SPLIT_SEP_RE.finditer(rest))
    for separator in reversed(splits):
        dst_text = _clean_destination(rest[: separator.start()])
        if not dst_text or _norm_unit_name(dst_text) not in _ALIASES:
            continue
        quantity = _parse_full_quantity(rest[separator.end():])
        if quantity is None:
            continue
        return quantity[0], quantity[1], _ALIASES[_norm_unit_name(dst_text)]
    return None


def parse_conversion(text: str) -> tuple[float, str, str] | None:
    """Разобрать фразу-перевод единиц: ``(value, from_key, to_key)`` или ``None``.

    Понимает: «10 км в мили», «100 градусов цельсия в фаренгейты»,
    «2,5 литра -> миллилитры», «32 F в C», «минус 40 градусов в фаренгейты»,
    «10 км — это сколько миль», «сколько миль в 10 километрах»,
    «10 км/ч в м/с», «10 in to cm», «1 000 метров в километры».

    ``None`` означает «это не похоже на перевод единиц» (например, «привет»
    или просто «10 км»). Если структура перевода есть, но единица назначения
    неизвестна — поднимается :class:`UnitsError`. Совместимость категорий
    проверяет :func:`convert` (а значит и :func:`convert_text`).
    """
    norm = _normalize_text(text)
    if not norm:
        return None
    if _RANGE_RE.search(norm) and _CONVERSION_MARKERS_RE.search(f" {norm} "):
        raise UnitsError(
            "диапазоны значений пока не поддерживаю — назови одно число, "
            "например «10 км в мили»."
        )
    how_many = _parse_how_many(norm)
    if how_many is not None:
        return how_many
    found = _find_quantity(norm)
    if found is None:
        return None
    value, src_key, end = found
    rest = norm[end:].strip()
    if not rest:
        return None
    if "сколько" in rest:
        after = rest.split("сколько", 1)[1]
        cleaned = _clean_destination(after)
        key = _ALIASES.get(_norm_unit_name(cleaned))
        if key is not None:
            return value, src_key, key
    separator = _SEP_RE.match(rest)
    if separator is not None:
        dst = _destination_unit(separator.group(1))
        return value, src_key, dst.key
    return None


# ------------------------------------------------------------- красивый вывод
def format_number(value: float) -> str:
    """Короткая запись числа для голоса: без ``.0``, с разумным округлением.

    ``10.0 → '10'``, ``6.2137119 → '6.21'``, ``273.15 → '273.15'``,
    ``0.0833333 → '0.0833'``, ``0.000001 → '0.000001'``, ``-0.0 → '0'``.
    """
    number = _as_number(value)
    if number == 0:
        return "0"
    magnitude = abs(number)
    if magnitude >= 1:
        text = f"{number:.2f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
    elif magnitude >= 0.001:
        text = f"{number:.4f}".rstrip("0").rstrip(".")
    elif magnitude >= 1e-9:
        text = f"{number:.12f}".rstrip("0").rstrip(".")
    else:
        text = f"{number:.6g}"
    if text in ("-0", "", "-"):
        return "0"
    return text


def _plural_form(value: float, forms: tuple[str, str, str]) -> str:
    """Выбрать русскую форму: «1 миля», «2 мили», «5 миль», «6.21 мили»."""
    number = abs(float(value))
    if not math.isfinite(number):
        return forms[2]
    rounded = round(number)
    if abs(number - rounded) > 1e-9:
        return forms[1]  # дробное число → родительный ед.: 6.21 мили
    count = int(rounded)
    if count % 100 in (11, 12, 13, 14):
        return forms[2]
    last = count % 10
    if last == 1:
        return forms[0]
    if last in (2, 3, 4):
        return forms[1]
    return forms[2]


def format_quantity(value: float, unit: str) -> str:
    """«6.21» + единица в правильной форме → ``'6.21 мили'``."""
    resolved = _resolve_unit(unit)
    number = _as_number(value)
    return f"{format_number(number)} {_plural_form(number, resolved.forms)}"


def convert_text(text: str) -> str:
    """Разобрать фразу, перевести и вернуть красивую русскую строку.

    ``convert_text("10 км в мили") == '10 км = 6.21 мили'``.
    Если фраза не распознана или единицы несовместимы — :class:`UnitsError`
    с понятным объяснением по-русски. Сеть не используется.
    """
    parsed = parse_conversion(text)
    if parsed is None:
        raise UnitsError(
            "не поняла, что и во что переводить. Скажи, например: "
            "«10 км в мили» или «100 градусов цельсия в фаренгейты»."
        )
    value, src_key, dst_key = parsed
    result = convert(value, src_key, dst_key)
    return f"{format_quantity(value, src_key)} = {format_quantity(result, dst_key)}"
