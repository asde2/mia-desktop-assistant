"""Мия 3.1: офлайн-конвертер единиц — температура, длина, масса, скорость,
объём, данные, время, голосовые фразы, ошибки и красивый вывод. Без сети."""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from app.brain import units
from app.brain.units import (
    UnitsError,
    convert,
    convert_text,
    format_number,
    format_quantity,
    parse_conversion,
    parse_quantity,
    unit_key,
)

CATEGORIES = ("length", "mass", "temperature", "speed", "volume", "data", "time")


# ------------------------------------------------------------------ база
def test_units_error_is_value_error() -> None:
    assert issubclass(UnitsError, ValueError)
    with pytest.raises(ValueError):
        convert(1, "км", "кг")


def test_no_network_dependencies_in_source() -> None:
    source = Path(units.__file__).read_text(encoding="utf-8")
    for banned in ("urllib", "requests", "socket", "httpx", "http.client"):
        assert banned not in source


def test_all_aliases_resolve_to_their_unit_and_keys_are_canonical() -> None:
    assert len(units._UNITS) == 43
    assert len(units._ALIASES) > 700
    for alias, key in units._ALIASES.items():
        assert unit_key(alias) == key, alias
        assert alias == alias.casefold() and alias == alias.strip()
    for key in units._UNITS:
        assert unit_key(key) == key


@pytest.mark.parametrize(
    "category", CATEGORIES
)
def test_every_pair_within_category_roundtrips(category: str) -> None:
    keys = [u.key for u in units._UNITS.values() if u.category == category]
    assert len(keys) >= 3
    for src in keys:
        for dst in keys:
            forward = convert(123.45, src, dst)
            assert math.isfinite(forward)
            back = convert(forward, dst, src)
            assert back == pytest.approx(123.45, rel=1e-9, abs=1e-9), (src, dst)


# ------------------------------------------------------------------ температура
@pytest.mark.parametrize(
    "value, src, dst, expected",
    [
        (0, "C", "F", 32.0),
        (100, "C", "F", 212.0),
        (0, "C", "K", 273.15),
        (-40, "C", "F", -40.0),
        (-40, "F", "C", -40.0),
        (32, "F", "C", 0.0),
        (212, "F", "C", 100.0),
        (273.15, "K", "C", 0.0),
        (0, "K", "C", -273.15),
        (300, "K", "C", 26.85),
        (98.6, "F", "C", 37.0),
        (37, "C", "F", 98.6),
        (25, "C", "K", 298.15),
        (310.15, "K", "F", 98.6),
        (255.372222222, "K", "F", -0.0000000004),
        (0, "C", "C", 0.0),
        (36.6, "C", "F", 97.88),
    ],
)
def test_temperature_exact_points(value, src, dst, expected) -> None:
    assert convert(value, src, dst) == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize(
    "src, dst",
    [
        ("°C", "°F"),
        ("цельсий", "фаренгейт"),
        ("градусов цельсия", "градусах фаренгейта"),
        ("градусы цельсия", "фаренгейты"),
        ("цельсия", "фаренгейты"),
        ("C", "F"),
        ("c", "f"),
        ("℃", "℉"),
        ("градусов по цельсию", "градусов по фаренгейту"),
    ],
)
def test_temperature_aliases(src: str, dst: str) -> None:
    assert convert(100, src, dst) == pytest.approx(212.0)


@pytest.mark.parametrize(
    "alias", ["K", "k", "кельвин", "кельвина", "кельвинов", "kelvin", "degrees kelvin",
              "градусов кельвина", "к"]
)
def test_kelvin_aliases(alias: str) -> None:
    assert convert(0, "C", alias) == pytest.approx(273.15)


def test_bare_degrees_mean_celsius() -> None:
    assert convert(100, "градусов", "фаренгейты") == pytest.approx(212.0)
    assert convert(-40, "градуса", "фаренгейты") == pytest.approx(-40.0)
    assert convert(32, "F", "градусах") == pytest.approx(0.0)
    assert convert(100, "C", "градусах") == pytest.approx(100.0)


def test_absolute_zero() -> None:
    assert convert(-459.67, "F", "K") == pytest.approx(0.0, abs=1e-9)
    assert convert(0, "K", "F") == pytest.approx(-459.67, abs=1e-9)


# ------------------------------------------------------------------ длина
@pytest.mark.parametrize(
    "value, src, dst, expected",
    [
        (1, "km", "m", 1000.0),
        (1000, "m", "km", 1.0),
        (10, "км", "мили", 6.2137119223733395),
        (1, "миля", "м", 1609.344),
        (1, "mile", "km", 1.609344),
        (5, "миль", "километры", 8.04672),
        (1, "m", "cm", 100.0),
        (1, "cm", "mm", 10.0),
        (1, "ft", "m", 0.3048),
        (1, "фут", "см", 30.48),
        (1, "inch", "cm", 2.54),
        (1, "дюйм", "мм", 25.4),
        (12, "дюймов", "футов", 1.0),
        (3, "фута", "ярда", 1.0),
        (3, "ft", "inch", 36.0),
        (1, "yard", "m", 0.9144),
        (1, "миля", "ярды", 1760.0),
        (5, "километров", "метров", 5000.0),
        (100, "сантиметров", "метра", 1.0),
        (1, "kilometer", "meter", 1000.0),
    ],
)
def test_length(value, src, dst, expected) -> None:
    assert convert(value, src, dst) == pytest.approx(expected, rel=1e-9)


@pytest.mark.parametrize(
    "alias, key",
    [
        ("км", "km"), ("километр", "km"), ("километра", "km"), ("километров", "km"),
        ("километре", "km"), ("километрах", "km"), ("километры", "km"),
        ("km", "km"), ("kilometers", "km"), ("kilometres", "km"),
        ("м", "m"), ("метр", "m"), ("метра", "m"), ("метров", "m"), ("метрах", "m"),
        ("metres", "m"), ("m", "m"),
        ("см", "cm"), ("сантиметров", "cm"), ("cm", "cm"),
        ("мм", "mm"), ("миллиметра", "mm"), ("millimeters", "mm"),
        ("миля", "mile"), ("мили", "mile"), ("миль", "mile"), ("милях", "mile"),
        ("милю", "mile"), ("miles", "mile"), ("mi", "mile"),
        ("фут", "foot"), ("фута", "foot"), ("футов", "foot"), ("футах", "foot"),
        ("feet", "foot"), ("foot", "foot"), ("ft", "foot"),
        ("дюйм", "inch"), ("дюйма", "inch"), ("дюймов", "inch"), ("inches", "inch"),
        ("in", "inch"), ("inch", "inch"),
        ("ярд", "yard"), ("ярдов", "yard"), ("yards", "yard"), ("yd", "yard"),
    ],
)
def test_length_aliases(alias: str, key: str) -> None:
    assert unit_key(alias) == key


# ------------------------------------------------------------------ масса
@pytest.mark.parametrize(
    "value, src, dst, expected",
    [
        (1, "kg", "g", 1000.0),
        (1, "кг", "мг", 1_000_000.0),
        (1, "kg", "mg", 1_000_000.0),
        (1000, "г", "кг", 1.0),
        (500, "mg", "g", 0.5),
        (1, "tonne", "kg", 1000.0),
        (1, "тонна", "кг", 1000.0),
        (5, "тонн", "килограммов", 5000.0),
        (1, "t", "kg", 1000.0),
        (1, "pound", "kg", 0.45359237),
        (1, "kg", "pounds", 2.2046226218487757),
        (5, "фунтов", "кг", 2.26796185),
        (1, "ounce", "g", 28.349523125),
        (10, "унций", "граммы", 283.49523125),
        (16, "ounces", "pounds", 1.0),
        (1, "килограмм", "граммов", 1000.0),
    ],
)
def test_mass(value, src, dst, expected) -> None:
    assert convert(value, src, dst) == pytest.approx(expected, rel=1e-9)


@pytest.mark.parametrize(
    "alias, key",
    [
        ("кг", "kg"), ("килограмм", "kg"), ("килограмма", "kg"), ("килограммов", "kg"),
        ("килограммах", "kg"), ("kg", "kg"), ("kilograms", "kg"), ("кило", "kg"),
        ("г", "g"), ("грамм", "g"), ("граммов", "g"), ("grams", "g"),
        ("мг", "mg"), ("миллиграмм", "mg"), ("миллиграммов", "mg"), ("mg", "mg"),
        ("тонна", "tonne"), ("тонны", "tonne"), ("тонн", "tonne"), ("тоннах", "tonne"),
        ("т", "tonne"), ("tonnes", "tonne"), ("tons", "tonne"),
        ("фунт", "pound"), ("фунта", "pound"), ("фунтов", "pound"), ("фунтах", "pound"),
        ("lb", "pound"), ("lbs", "pound"), ("pound", "pound"),
        ("унция", "ounce"), ("унции", "ounce"), ("унций", "ounce"), ("унциях", "ounce"),
        ("oz", "ounce"), ("ounces", "ounce"),
    ],
)
def test_mass_aliases(alias: str, key: str) -> None:
    assert unit_key(alias) == key


# ------------------------------------------------------------------ скорость
@pytest.mark.parametrize(
    "value, src, dst, expected",
    [
        (10, "m/s", "km/h", 36.0),
        (36, "km/h", "m/s", 10.0),
        (100, "km/h", "mph", 62.13711922373339),
        (1, "mph", "km/h", 1.609344),
        (1, "knot", "km/h", 1.852),
        (10, "узлов", "км/ч", 18.52),
        (1, "km/h", "m/s", 1000.0 / 3600.0),
        (60, "mph", "m/s", 26.8224),
        (10, "knots", "m/s", 5.144444444444445),
        (10, "километров в час", "метров в секунду", 2.7777777777777777),
        (100, "км/ч", "миль в час", 62.13711922373339),
        (1, "м/с", "км/ч", 3.6),
        (1, "узел", "м/с", 0.5144444444444445),
    ],
)
def test_speed(value, src, dst, expected) -> None:
    assert convert(value, src, dst) == pytest.approx(expected, rel=1e-9)


@pytest.mark.parametrize(
    "alias, key",
    [
        ("км/ч", "kmh"), ("км/час", "kmh"), ("км в час", "kmh"), ("km/h", "kmh"),
        ("kmh", "kmh"), ("kph", "kmh"), ("километров в час", "kmh"),
        ("километр в час", "kmh"), ("километрах в час", "kmh"), ("km per hour", "kmh"),
        ("м/с", "mps"), ("м/сек", "mps"), ("м в секунду", "mps"), ("m/s", "mps"),
        ("метров в секунду", "mps"), ("метра в секунду", "mps"), ("mps", "mps"),
        ("mph", "mph"), ("миль/ч", "mph"), ("миль в час", "mph"), ("мили в час", "mph"),
        ("милях в час", "mph"), ("miles per hour", "mph"), ("mi/h", "mph"),
        ("узел", "knot"), ("узла", "knot"), ("узлов", "knot"), ("узлы", "knot"),
        ("узлах", "knot"), ("knot", "knot"), ("knots", "knot"), ("kt", "knot"),
    ],
)
def test_speed_aliases(alias: str, key: str) -> None:
    assert unit_key(alias) == key


# ------------------------------------------------------------------ объём
@pytest.mark.parametrize(
    "value, src, dst, expected",
    [
        (1, "l", "ml", 1000.0),
        (2.5, "литра", "миллилитры", 2500.0),
        (1, "m3", "l", 1000.0),
        (1, "м³", "мл", 1_000_000.0),
        (1, "кубометр", "литров", 1000.0),
        (1, "gallon", "l", 3.785411784),
        (1, "галлон", "мл", 3785.411784),
        (500, "ml", "l", 0.5),
        (1, "pint", "ml", 473.176473),
        (1, "quart", "l", 0.946352946),
        (1, "dm3", "l", 1.0),
        (1, "cm3", "ml", 1.0),
        (1, "см3", "мл", 1.0),
        (3, "литров", "галлонов", 3.0 / 3.785411784),
        (2, "литра", "миллилитров", 2000.0),
        (1, "кубический метр", "литров", 1000.0),
        (1, "кубических метров", "литры", 1000.0),
    ],
)
def test_volume(value, src, dst, expected) -> None:
    assert convert(value, src, dst) == pytest.approx(expected, rel=1e-9)


@pytest.mark.parametrize(
    "alias, key",
    [
        ("л", "l"), ("литр", "l"), ("литра", "l"), ("литров", "l"), ("литрах", "l"),
        ("l", "l"), ("liters", "l"), ("litres", "l"), ("дм3", "l"),
        ("мл", "ml"), ("миллилитр", "ml"), ("миллилитров", "ml"), ("ml", "ml"),
        ("milliliters", "ml"), ("cc", "ml"), ("см3", "ml"), ("cm3", "ml"),
        ("м3", "m3"), ("м³", "m3"), ("m3", "m3"), ("куб", "m3"), ("куба", "m3"),
        ("кубов", "m3"), ("кубометр", "m3"), ("кубометров", "m3"),
        ("кубический метр", "m3"), ("кубических метров", "m3"), ("cubic meters", "m3"),
        ("галлон", "gallon"), ("галлонов", "gallon"), ("gallons", "gallon"), ("gal", "gallon"),
        ("пинта", "pint"), ("пинты", "pint"), ("pint", "pint"),
        ("кварта", "quart"), ("кварты", "quart"), ("quart", "quart"),
    ],
)
def test_volume_aliases(alias: str, key: str) -> None:
    assert unit_key(alias) == key


# ------------------------------------------------------------------ данные
def test_data_uses_binary_units() -> None:
    # Договорённость модуля: как в Windows и школьной информатике.
    assert convert(1, "КБ", "байт") == 1024.0
    assert convert(1, "кб", "байты") == 1024.0
    assert convert(1, "KB", "bytes") == 1024.0
    assert convert(1, "МБ", "КБ") == 1024.0
    assert convert(1, "ГБ", "МБ") == 1024.0
    assert convert(1, "ТБ", "ГБ") == 1024.0
    assert convert(1, "KiB", "bytes") == 1024.0
    assert convert(1, "MiB", "KiB") == 1024.0


@pytest.mark.parametrize(
    "value, src, dst, expected",
    [
        (1, "KB", "byte", 1024.0),
        (1, "MB", "KB", 1024.0),
        (1, "GB", "MB", 1024.0),
        (1, "TB", "GB", 1024.0),
        (1, "GB", "byte", 1024.0 ** 3),
        (1, "TB", "byte", 1024.0 ** 4),
        (1, "byte", "bit", 8.0),
        (1, "Mbit", "MB", 0.125),
        (100, "Мбит", "МБ", 12.5),
        (1, "MB", "Mbit", 8.0),
        (1, "MB", "bit", 8.0 * 1024.0 ** 2),
        (2, "GB", "Mbit", 16384.0),
        (1, "Kbit", "byte", 128.0),
        (1, "Кбит", "байт", 128.0),
        (1, "ГБ", "МБ", 1024.0),
        (1, "ТБ", "ГБ", 1024.0),
        (1, "килобайт", "байт", 1024.0),
        (1, "мегабайтов", "килобайтов", 1024.0),
        (1, "кибибайт", "байт", 1024.0),
        (1.5, "ГБ", "МБ", 1536.0),
        (1, "терабайт", "гигабайт", 1024.0),
        (1, "байт", "бит", 8.0),
        (8, "бит", "байт", 1.0),
    ],
)
def test_data(value, src, dst, expected) -> None:
    assert convert(value, src, dst) == pytest.approx(expected, rel=1e-12)


@pytest.mark.parametrize(
    "alias, key",
    [
        ("КБ", "kb"), ("кб", "kb"), ("KB", "kb"), ("kb", "kb"), ("кбайт", "kb"),
        ("килобайт", "kb"), ("килобайтов", "kb"), ("kilobytes", "kb"),
        ("KiB", "kb"), ("kibibytes", "kb"), ("кибибайт", "kb"),
        ("МБ", "mb"), ("мб", "mb"), ("MB", "mb"), ("mb", "mb"), ("мегабайт", "mb"),
        ("мегабайтов", "mb"), ("megabytes", "mb"), ("MiB", "mb"), ("мебибайт", "mb"),
        ("ГБ", "gb"), ("гб", "gb"), ("GB", "gb"), ("gb", "gb"), ("гигабайт", "gb"),
        ("гигабайтов", "gb"), ("gigabytes", "gb"), ("GiB", "gb"), ("гибибайт", "gb"),
        ("ТБ", "tb"), ("тб", "tb"), ("TB", "tb"), ("tb", "tb"), ("терабайт", "tb"),
        ("терабайтов", "tb"), ("terabytes", "tb"), ("TiB", "tb"), ("тебибайт", "tb"),
        ("байт", "byte"), ("байта", "byte"), ("байтов", "byte"), ("byte", "byte"), ("bytes", "byte"),
        ("бит", "bit"), ("бита", "bit"), ("битов", "bit"), ("bit", "bit"), ("bits", "bit"),
        ("Мбит", "mbit"), ("мбит", "mbit"), ("мегабит", "mbit"), ("мегабитов", "mbit"),
        ("Mbit", "mbit"), ("megabits", "mbit"),
        ("Кбит", "kbit"), ("кбит", "kbit"), ("килобит", "kbit"), ("Kbit", "kbit"),
        ("Гбит", "gbit"), ("гигабит", "gbit"), ("Gbit", "gbit"),
        ("Тбит", "tbit"), ("терабит", "tbit"), ("Tbit", "tbit"),
    ],
)
def test_data_aliases(alias: str, key: str) -> None:
    assert unit_key(alias) == key


# ------------------------------------------------------------------ время
@pytest.mark.parametrize(
    "value, src, dst, expected",
    [
        (1, "h", "min", 60.0),
        (1, "h", "s", 3600.0),
        (1, "day", "h", 24.0),
        (1, "day", "min", 1440.0),
        (1, "day", "s", 86400.0),
        (1, "week", "day", 7.0),
        (1, "week", "h", 168.0),
        (90, "s", "min", 1.5),
        (2, "h", "s", 7200.0),
        (1500, "ms", "s", 1.5),
        (36, "h", "day", 1.5),
        (10, "суток", "часов", 240.0),
        (2, "дня", "часа", 48.0),
        (1, "неделя", "суток", 7.0),
        (1, "час", "минут", 60.0),
        (60, "секунд", "минуты", 1.0),
        (24, "часа", "сутки", 1.0),
        (1, "millisecond", "seconds", 0.001),
    ],
)
def test_time(value, src, dst, expected) -> None:
    assert convert(value, src, dst) == pytest.approx(expected, rel=1e-12)


@pytest.mark.parametrize(
    "alias, key",
    [
        ("с", "s"), ("сек", "s"), ("секунда", "s"), ("секунды", "s"), ("секунд", "s"),
        ("секунду", "s"), ("секундах", "s"), ("seconds", "s"), ("sec", "s"), ("s", "s"),
        ("мин", "min"), ("минута", "min"), ("минуты", "min"), ("минут", "min"),
        ("минуту", "min"), ("минутах", "min"), ("minutes", "min"), ("min", "min"),
        ("ч", "h"), ("час", "h"), ("часа", "h"), ("часов", "h"), ("часах", "h"),
        ("hours", "h"), ("hr", "h"), ("h", "h"),
        ("день", "day"), ("дня", "day"), ("дней", "day"), ("днях", "day"),
        ("сутки", "day"), ("суток", "day"), ("сутках", "day"), ("days", "day"), ("day", "day"),
        ("неделя", "week"), ("недели", "week"), ("недель", "week"), ("неделях", "week"),
        ("weeks", "week"), ("week", "week"), ("wk", "week"),
        ("мс", "ms"), ("миллисекунд", "ms"), ("миллисекунды", "ms"), ("ms", "ms"),
        ("milliseconds", "ms"),
    ],
)
def test_time_aliases(alias: str, key: str) -> None:
    assert unit_key(alias) == key


# ------------------------------------------------------------------ совместимость
@pytest.mark.parametrize(
    "src, dst",
    [
        ("км", "кг"),
        ("C", "м"),
        ("л", "кг"),
        ("КБ", "с"),
        ("км/ч", "км"),
        ("минуты", "метры"),
        ("бит", "литры"),
        ("кг", "°F"),
        ("hour", "km"),
        ("галлон", "дюйм"),
        ("ТБ", "узел"),
    ],
)
def test_incompatible_categories_raise_units_error(src: str, dst: str) -> None:
    with pytest.raises(UnitsError) as excinfo:
        convert(10, src, dst)
    message = str(excinfo.value)
    assert "разные величины" in message
    assert "нельзя перевести" in message


# ------------------------------------------------------------------ ошибки
@pytest.mark.parametrize(
    "src, dst",
    [
        ("парсек", "км"),
        ("км", "световой год"),
        ("", "км"),
        ("км", ""),
        ("км", "км2"),
        ("попугай", "км"),
    ],
)
def test_unknown_units_raise_units_error(src: str, dst: str) -> None:
    with pytest.raises(UnitsError):
        convert(1, src, dst)


def test_unknown_unit_message_is_russian_and_helpful() -> None:
    with pytest.raises(UnitsError) as excinfo:
        convert(1, "парсек", "км")
    message = str(excinfo.value)
    assert "не знаю единицу" in message and "парсек" in message
    assert "км" in message and "мили" in message


def test_non_string_unit_names_raise_units_error() -> None:
    for bad in (None, 123, ["км"], object()):
        with pytest.raises(UnitsError):
            convert(1, bad, "м")  # type: ignore[arg-type]
        with pytest.raises(UnitsError):
            convert(1, "м", bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), True, False, None, "десять", object()])
def test_bad_value_raises_units_error(bad) -> None:
    with pytest.raises(UnitsError):
        convert(bad, "км", "м")


def test_numeric_string_with_comma_is_accepted() -> None:
    assert convert("10,5", "км", "м") == pytest.approx(10500.0)


def test_overflow_raises_units_error() -> None:
    with pytest.raises(UnitsError):
        convert(1e308, "ТБ", "байт")


def test_same_unit_is_identity_and_zero_is_not_negative() -> None:
    assert convert(5, "км", "км") == 5.0
    assert convert(5, "°F", "фаренгейт") == 5.0
    result = convert(-0.0, "км", "м")
    assert result == 0.0 and math.copysign(1.0, result) == 1.0
    assert math.copysign(1.0, convert(-0.0, "C", "F")) == 1.0
    assert isinstance(convert(10, "км", "м"), float)


def test_unknown_unit_helper() -> None:
    with pytest.raises(UnitsError):
        unit_key("попугай")
    with pytest.raises(UnitsError):
        unit_key("")


# ------------------------------------------------------------------ parse_quantity
@pytest.mark.parametrize(
    "text, expected",
    [
        ("10 км", (10.0, "km")),
        ("100 градусов цельсия", (100.0, "c")),
        ("2,5 литра", (2.5, "l")),
        ("-40 °F", (-40.0, "f")),
        ("минус 40 градусов", (-40.0, "c")),
        ("32F", (32.0, "f")),
        ("1 000 метров", (1000.0, "m")),
        ("5 км в час", (5.0, "kmh")),
        ("10 м/с", (10.0, "mps")),
        ("1.5 ГБ", (1.5, "gb")),
        ("скорость 60 миль в час", (60.0, "mph")),
        ("0 °C", (0.0, "c")),
        ("10 км в мили", (10.0, "km")),
        ("32°F to °C", (32.0, "f")),
        ("цена 100 рублей и 2 кг", (2.0, "kg")),
        ("рост 1,8 метра", (1.8, "m")),
        ("1 234 567 байт", (1234567.0, "byte")),
        ("3000 мс", (3000.0, "ms")),
    ],
)
def test_parse_quantity(text: str, expected) -> None:
    assert parse_quantity(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "   ", "просто текст", "у меня 2 кота", "три километра", "21-12-2026",
     "10 - 20 км", "10-20 км", "10 парсеков", "цена 100 рублей", "привет!"],
)
def test_parse_quantity_returns_none_when_no_known_unit(text: str) -> None:
    assert parse_quantity(text) is None


def test_parse_quantity_rejects_non_string() -> None:
    for bad in (None, 123, ["10 км"]):
        with pytest.raises(UnitsError):
            parse_quantity(bad)  # type: ignore[arg-type]


# ------------------------------------------------------------------ parse_conversion
@pytest.mark.parametrize(
    "text, expected",
    [
        ("10 км в мили", (10.0, "km", "mile")),
        ("100 градусов цельсия в фаренгейты", (100.0, "c", "f")),
        ("2.5 литра -> миллилитры", (2.5, "l", "ml")),
        ("2,5 литра -> миллилитры", (2.5, "l", "ml")),
        ("32 F в C", (32.0, "f", "c")),
        ("-40 C в F", (-40.0, "c", "f")),
        ("−40 °C в °F", (-40.0, "c", "f")),
        ("минус 40 градусов в фаренгейты", (-40.0, "c", "f")),
        ("переведи 10 километров в метры", (10.0, "km", "m")),
        ("Переведи, пожалуйста, 10 км в мили.", (10.0, "km", "mile")),
        ("10 км — это сколько миль", (10.0, "km", "mile")),
        ("10 км это сколько в милях", (10.0, "km", "mile")),
        ("сколько миль в 10 километрах", (10.0, "km", "mile")),
        ("10 км в милях", (10.0, "km", "mile")),
        ("10 км/ч в м/с", (10.0, "kmh", "mps")),
        ("10 км в час в м/с", (10.0, "kmh", "mps")),
        ("5 кг сколько это фунтов", (5.0, "kg", "pound")),
        ("5 км = сколько миль", (5.0, "km", "mile")),
        ("10 км в мили, пожалуйста", (10.0, "km", "mile")),
        ("10 км в мили, сколько это будет", (10.0, "km", "mile")),
        ("10 км -> мили", (10.0, "km", "mile")),
        ("10 км → мили", (10.0, "km", "mile")),
        ("«10 км в мили»", (10.0, "km", "mile")),
        ("32°F to °C", (32.0, "f", "c")),
        ("10 in to cm", (10.0, "inch", "cm")),
        ("10 inches in cm", (10.0, "inch", "cm")),
        ("1 000 метров в километры", (1000.0, "m", "km")),
        ("10 миль в час в км/ч", (10.0, "mph", "kmh")),
        ("сколько градусов фаренгейта в 100 градусах цельсия", (100.0, "c", "f")),
        ("100°C в K", (100.0, "c", "k")),
        ("2 суток в часы", (2.0, "day", "h")),
        ("1 м³ в литры", (1.0, "m3", "l")),
        ("100 Мбит в МБ", (100.0, "mbit", "mb")),
        ("10 КМ В МИЛИ", (10.0, "km", "mile")),
        ("0.5 км в метры", (0.5, "km", "m")),
        ("10 км / ч в м / с", (10.0, "kmh", "mps")),
        ("100 градусов по цельсию в фаренгейты", (100.0, "c", "f")),
        ("0,5 л в миллилитры", (0.5, "l", "ml")),
        ("1 234,5 метра в километры", (1234.5, "m", "km")),
    ],
)
def test_parse_conversion(text: str, expected) -> None:
    assert parse_conversion(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "   ", "привет", "просто текст без чисел", "у меня 2 кота", "10 км",
     "10 км в час", "21-12-2026", "10-20 км", "три километра в мили"],
)
def test_parse_conversion_returns_none_for_non_conversion(text: str) -> None:
    assert parse_conversion(text) is None


def test_parse_conversion_does_not_check_categories_only_syntax() -> None:
    # Синтаксис разобран; несовместимость ловит convert/convert_text.
    assert parse_conversion("10 км в кг") == (10.0, "km", "kg")
    with pytest.raises(UnitsError):
        convert_text("10 км в кг")


@pytest.mark.parametrize(
    "text",
    ["10 км в парсеки", "10 - 20 км в мили", "10-20 км в мили", "10 км в мили и обратно"],
)
def test_parse_conversion_raises_clear_errors(text: str) -> None:
    with pytest.raises(UnitsError):
        parse_conversion(text)


def test_range_error_is_clear() -> None:
    with pytest.raises(UnitsError) as excinfo:
        parse_conversion("10-20 км в мили")
    assert "диапазон" in str(excinfo.value)


def test_parse_conversion_rejects_non_string() -> None:
    for bad in (None, 123, ["10 км в мили"]):
        with pytest.raises(UnitsError):
            parse_conversion(bad)  # type: ignore[arg-type]


# ------------------------------------------------------------------ format_number
@pytest.mark.parametrize(
    "value, expected",
    [
        (10.0, "10"),
        (6.2137119, "6.21"),
        (273.15, "273.15"),
        (-40.0, "-40"),
        (0.0, "0"),
        (-0.0, "0"),
        (1.5, "1.5"),
        (1000.0, "1000"),
        (1048576.0, "1048576"),
        (2.5, "2.5"),
        (-0.5, "-0.5"),
        (0.0833333, "0.0833"),
        (0.000001, "0.000001"),
        (9.999, "10"),
        (0.0005, "0.0005"),
        (212.0, "212"),
        (98.6, "98.6"),
        (1760.0, "1760"),
        (12.5, "12.5"),
        (0.125, "0.125"),
        (-273.15, "-273.15"),
    ],
)
def test_format_number(value, expected) -> None:
    text = format_number(value)
    assert text == expected
    assert not text.endswith(".0") and not text.endswith(".00")


def test_format_number_bad_values() -> None:
    for bad in (float("nan"), float("inf"), "abc", None):
        with pytest.raises(UnitsError):
            format_number(bad)  # type: ignore[arg-type]


# ------------------------------------------------------------------ format_quantity
@pytest.mark.parametrize(
    "value, unit, expected",
    [
        (1, "mile", "1 миля"),
        (2, "mile", "2 мили"),
        (3, "mile", "3 мили"),
        (4, "mile", "4 мили"),
        (5, "mile", "5 миль"),
        (0, "mile", "0 миль"),
        (11, "mile", "11 миль"),
        (12, "mile", "12 миль"),
        (14, "mile", "14 миль"),
        (21, "mile", "21 миля"),
        (22, "mile", "22 мили"),
        (25, "mile", "25 миль"),
        (101, "mile", "101 миля"),
        (111, "mile", "111 миль"),
        (1.5, "mile", "1.5 мили"),
        (6.21, "mile", "6.21 мили"),
        (1, "h", "1 час"),
        (2, "h", "2 часа"),
        (5, "h", "5 часов"),
        (21, "h", "21 час"),
        (1.5, "h", "1.5 часа"),
        (0, "h", "0 часов"),
        (1, "day", "1 день"),
        (2, "day", "2 дня"),
        (5, "day", "5 дней"),
        (1.5, "day", "1.5 дня"),
        (1, "kg", "1 кг"),
        (1, "°C", "1 °C"),
        (1, "узел", "1 узел"),
        (2, "узла", "2 узла"),
        (5, "узлов", "5 узлов"),
        (1, "фунт", "1 фунт"),
        (2, "фунта", "2 фунта"),
        (5, "фунтов", "5 фунтов"),
        (10.0, "км", "10 км"),
    ],
)
def test_format_quantity(value, unit, expected) -> None:
    assert format_quantity(value, unit) == expected


def test_format_quantity_unknown_unit() -> None:
    with pytest.raises(UnitsError):
        format_quantity(1, "попугай")


# ------------------------------------------------------------------ convert_text
@pytest.mark.parametrize(
    "text, expected",
    [
        ("10 км в мили", "10 км = 6.21 мили"),
        ("100 градусов цельсия в фаренгейты", "100 °C = 212 °F"),
        ("0 C в K", "0 °C = 273.15 K"),
        ("−40 °C в °F", "-40 °C = -40 °F"),
        ("2,5 литра в миллилитры", "2.5 л = 2500 мл"),
        ("2.5 литра -> миллилитры", "2.5 л = 2500 мл"),
        ("32 F в C", "32 °F = 0 °C"),
        ("1 кг в граммы", "1 кг = 1000 г"),
        ("1 ГБ в МБ", "1 ГБ = 1024 МБ"),
        ("1 ТБ в ГБ", "1 ТБ = 1024 ГБ"),
        ("1 миля в километры", "1 миля = 1.61 км"),
        ("10 километров в метры", "10 км = 10000 м"),
        ("1 час в минуты", "1 час = 60 минут"),
        ("1.5 часа в минуты", "1.5 часа = 90 минут"),
        ("5 минут в секунды", "5 минут = 300 секунд"),
        ("5000 мс в секунды", "5000 мс = 5 секунд"),
        ("1 узел в км/ч", "1 узел = 1.85 км/ч"),
        ("10 км/ч в м/с", "10 км/ч = 2.78 м/с"),
        ("10 in to cm", "10 дюймов = 25.4 см"),
        ("1 000 метров в километры", "1000 м = 1 км"),
        ("100 Мбит в МБ", "100 Мбит = 12.5 МБ"),
        ("1 байт в биты", "1 байт = 8 бит"),
        ("5 кг сколько это фунтов", "5 кг = 11.02 фунта"),
        ("0.5 км в метры", "0.5 км = 500 м"),
        ("2 суток в часы", "2 дня = 48 часов"),
        ("1 неделя в дни", "1 неделя = 7 дней"),
        ("1 кубометр в литры", "1 м³ = 1000 л"),
        ("1 галлон в литры", "1 галлон = 3.79 л"),
        ("1 миля в ярды", "1 миля = 1760 ярдов"),
        ("сколько миль в 10 километрах", "10 км = 6.21 мили"),
        ("10 миль в час в км/ч", "10 миль/ч = 16.09 км/ч"),
        ("0 C в C", "0 °C = 0 °C"),
        ("-5 C в F", "-5 °C = 23 °F"),
        ("100 градусов в фаренгейты", "100 °C = 212 °F"),
        ("«10 км в мили»", "10 км = 6.21 мили"),
    ],
)
def test_convert_text(text: str, expected: str) -> None:
    assert convert_text(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "   ", "привет", "10 км", "10 км в парсеки", "10 км в кг", "10 попугаев в километры",
     "10-20 км в мили", "10 км в мили и обратно", "десять километров в мили", "10 км в час"],
)
def test_convert_text_errors_are_units_error(text: str) -> None:
    with pytest.raises(UnitsError):
        convert_text(text)


def test_convert_text_error_messages_are_human_readable() -> None:
    with pytest.raises(UnitsError) as excinfo:
        convert_text("10 км в кг")
    message = str(excinfo.value).casefold()
    assert "длину" in message and "массу" in message and "разные величины" in message
    with pytest.raises(UnitsError) as excinfo:
        convert_text("привет")
    assert "не поняла" in str(excinfo.value)
    with pytest.raises(UnitsError) as excinfo:
        convert_text("10 км в парсеки")
    assert "не знаю единицу" in str(excinfo.value)


def test_convert_text_does_not_mutate_input_and_accepts_surrounding_spaces() -> None:
    source = "  Переведи 10 км в мили  "
    assert convert_text(source) == "10 км = 6.21 мили"
    assert source == "  Переведи 10 км в мили  "


def test_rounding_never_leaves_trailing_zeros_and_no_dot_zero() -> None:
    for text in ("0 C в K", "100 C в F", "1 ГБ в МБ", "10 км в мили", "1.5 часа в минуты"):
        result = convert_text(text)
        for side in result.split(" = "):
            number = side.split(" ")[0]
            assert ".0 " not in side and not number.endswith(".0")
            assert not number.endswith(".00")


def test_module_docstring_examples() -> None:
    assert convert(10, "км", "мили") == pytest.approx(6.213711922373339)
    assert parse_conversion("2,5 литра -> миллилитры") == (2.5, "l", "ml")
    assert convert_text("10 км в мили") == "10 км = 6.21 мили"
