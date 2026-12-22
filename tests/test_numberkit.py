"""Мия 3.2: числа прописью и системы счисления — офлайн, без сети."""
from __future__ import annotations

import pytest

from app.brain import numberkit
from app.brain.numberkit import (
    NumberKitError,
    base_label,
    from_base,
    number_to_words,
    resolve_base,
    rubles_to_words,
    to_base,
    handle,
)


# ------------------------------------------------------------------ прописью
@pytest.mark.parametrize(
    "number, expected",
    [
        (0, "ноль"),
        (1, "один"),
        (2, "два"),
        (3, "три"),
        (4, "четыре"),
        (5, "пять"),
        (9, "девять"),
        (10, "десять"),
        (11, "одиннадцать"),
        (12, "двенадцать"),
        (19, "девятнадцать"),
        (20, "двадцать"),
        (21, "двадцать один"),
        (30, "тридцать"),
        (40, "сорок"),
        (50, "пятьдесят"),
        (90, "девяносто"),
        (99, "девяносто девять"),
        (100, "сто"),
        (101, "сто один"),
        (111, "сто одиннадцать"),
        (120, "сто двадцать"),
        (200, "двести"),
        (300, "триста"),
        (400, "четыреста"),
        (500, "пятьсот"),
        (600, "шестьсот"),
        (700, "семьсот"),
        (800, "восемьсот"),
        (900, "девятьсот"),
        (999, "девятьсот девяносто девять"),
    ],
)
def test_number_to_words_under_1000(number, expected) -> None:
    assert number_to_words(number) == expected


@pytest.mark.parametrize(
    "number, expected",
    [
        (1000, "одна тысяча"),
        (1001, "одна тысяча один"),
        (2000, "две тысячи"),
        (3000, "три тысячи"),
        (4000, "четыре тысячи"),
        (5000, "пять тысяч"),
        (11000, "одиннадцать тысяч"),
        (21000, "двадцать одна тысяча"),
        (22000, "двадцать две тысячи"),
        (25000, "двадцать пять тысяч"),
        (100000, "сто тысяч"),
        (101000, "сто одна тысяча"),
        (102000, "сто две тысячи"),
        (2500, "две тысячи пятьсот"),
        (1250, "одна тысяча двести пятьдесят"),
        (1234, "одна тысяча двести тридцать четыре"),
        (12345, "двенадцать тысяч триста сорок пять"),
        (1_000_000, "один миллион"),
    ],
)
def test_number_to_words_thousands(number, expected) -> None:
    assert number_to_words(number) == expected


@pytest.mark.parametrize(
    "number, expected",
    [
        (2_000_000, "два миллиона"),
        (5_000_000, "пять миллионов"),
        (1_000_001, "один миллион один"),
        (1_001_000, "один миллион одна тысяча"),
        (2_500_000, "два миллиона пятьсот тысяч"),
        (1_000_000_000, "один миллиард"),
        (2_000_000_000, "два миллиарда"),
        (5_000_000_000, "пять миллиардов"),
        (21_000_000_000, "двадцать один миллиард"),
        (
            1_234_567_890,
            "один миллиард двести тридцать четыре миллиона пятьсот шестьдесят семь тысяч "
            "восемьсот девяносто",
        ),
        (
            999_999_999_999,
            "девятьсот девяносто девять миллиардов девятьсот девяносто девять миллионов "
            "девятьсот девяносто девять тысяч девятьсот девяносто девять",
        ),
    ],
)
def test_number_to_words_millions_and_billions(number, expected) -> None:
    assert number_to_words(number) == expected


@pytest.mark.parametrize(
    "number, expected",
    [
        (-1, "минус один"),
        (-15, "минус пятнадцать"),
        (-2500, "минус две тысячи пятьсот"),
        (-1_000_000, "минус один миллион"),
    ],
)
def test_number_to_words_negative(number, expected) -> None:
    assert number_to_words(number) == expected


def test_number_to_words_negative_max_starts_with_minus() -> None:
    text = number_to_words(-999_999_999_999)
    assert text.startswith("минус девятьсот девяносто девять миллиардов")


def test_number_to_words_accepts_int_like_values() -> None:
    assert number_to_words(21.0) == "двадцать один"
    assert number_to_words("2500") == "две тысячи пятьсот"
    assert number_to_words(" 1 000 ") == "одна тысяча"
    assert number_to_words("-15") == "минус пятнадцать"


@pytest.mark.parametrize(
    "bad",
    [10 ** 12, -(10 ** 12), 10 ** 12 + 1, 21.5, "abc", "", None, True, [1], object()],
)
def test_number_to_words_rejects_bad_values(bad) -> None:
    with pytest.raises(NumberKitError):
        number_to_words(bad)  # type: ignore[arg-type]


def test_number_kit_error_is_value_error() -> None:
    assert issubclass(NumberKitError, ValueError)


@pytest.mark.parametrize(
    "rubles, kopecks, expected",
    [
        (1250, 50, "одна тысяча двести пятьдесят рублей пятьдесят копеек"),
        (1, 1, "один рубль одна копейка"),
        (2, 2, "два рубля две копейки"),
        (5, 5, "пять рублей пять копеек"),
        (11, 11, "одиннадцать рублей одиннадцать копеек"),
        (21, 21, "двадцать один рубль двадцать одна копейка"),
        (22, 22, "двадцать два рубля двадцать две копейки"),
        (500, None, "пятьсот рублей"),
        (0, 0, "ноль рублей ноль копеек"),
        (1_000_000, 1, "один миллион рублей одна копейка"),
    ],
)
def test_rubles_to_words(rubles, kopecks, expected) -> None:
    assert rubles_to_words(rubles, kopecks) == expected


@pytest.mark.parametrize(
    "rubles, kopecks",
    [(-1, 0), (10 ** 12, 0), (100, 100), (100, -1), (100, 1.5)],
)
def test_rubles_to_words_errors(rubles, kopecks) -> None:
    with pytest.raises(NumberKitError):
        rubles_to_words(rubles, kopecks)


# ------------------------------------------------------------------ системы счисления
@pytest.mark.parametrize(
    "text, base, expected",
    [
        ("ff", 16, 255),
        ("FF", 16, 255),
        ("1010", 2, 10),
        ("777", 8, 511),
        ("zz", 36, 1295),
        ("Z", 36, 35),
        ("-ff", 16, -255),
        ("+101", 2, 5),
        ("0", 2, 0),
        ("ff", "hex", 255),
        ("1010", "двоичная", 10),
    ],
)
def test_from_base(text, base, expected) -> None:
    assert from_base(text, base) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("0xff", 255),
        ("0xFF", 255),
        ("0b1010", 10),
        ("0o17", 15),
        ("-0x10", -16),
        ("1010", 1010),  # без базы и префикса — десятичная
    ],
)
def test_from_base_prefixes(text, expected) -> None:
    assert from_base(text) == expected


def test_from_base_prefix_matches_explicit_base() -> None:
    assert from_base("0xff", 16) == 255
    with pytest.raises(NumberKitError) as excinfo:
        from_base("0xff", 10)
    assert "16" in str(excinfo.value) and "10" in str(excinfo.value)


@pytest.mark.parametrize(
    "text, base",
    [
        ("102", 2),
        ("g", 16),
        ("8", 8),
        ("9", 9),
        ("", 10),
        ("   ", 10),
        ("0x", 16),
        ("ff", 1),
        ("ff", 37),
        ("ff", 0),
        ("ff", "семиричная"),
        ("-", 10),
        ("1" * 65, 2),
        ("z" * 20, 36),
        (None, 10),
        (123, 10),
    ],
)
def test_from_base_errors(text, base) -> None:
    with pytest.raises(NumberKitError):
        from_base(text, base)  # type: ignore[arg-type]


def test_from_base_bad_digit_message() -> None:
    with pytest.raises(NumberKitError) as excinfo:
        from_base("102", 2)
    message = str(excinfo.value)
    assert "«2»" in message and "не подходит" in message and "2" in message
    with pytest.raises(NumberKitError) as excinfo:
        from_base("1g", 16)
    assert "«g»" in str(excinfo.value) and "16" in str(excinfo.value)


@pytest.mark.parametrize(
    "number, base, expected",
    [
        (255, 16, "ff"),
        (255, 2, "11111111"),
        (10, 2, "1010"),
        (10, 8, "12"),
        (8, 8, "10"),
        (511, 8, "777"),
        (1295, 36, "zz"),
        (35, 36, "z"),
        (36, 36, "10"),
        (-255, 16, "-ff"),
        (-10, 2, "-1010"),
        (0, 16, "0"),
        (1_000_000, 16, "f4240"),
        (255, "hex", "ff"),
        (255, "двоичная", "11111111"),
    ],
)
def test_to_base(number, base, expected) -> None:
    assert to_base(number, base) == expected


@pytest.mark.parametrize(
    "number, base",
    [
        (255, 1),
        (255, 37),
        (255, 0),
        (10 ** 15 + 1, 10),
        (-(10 ** 15 + 1), 10),
        (1.5, 10),
        (True, 10),
        ("abc", 10),
        (255, "неизвестная"),
    ],
)
def test_to_base_errors(number, base) -> None:
    with pytest.raises(NumberKitError):
        to_base(number, base)  # type: ignore[arg-type]


def test_to_base_accepts_limit_value() -> None:
    assert from_base(to_base(10 ** 15, 36), 36) == 10 ** 15
    assert from_base(to_base(-10 ** 15, 2), 2) == -10 ** 15


@pytest.mark.parametrize("base", [2, 3, 8, 10, 16, 20, 36])
@pytest.mark.parametrize("value", [0, 1, 7, 255, 4095, 10 ** 6, 10 ** 12, 10 ** 15, -255, -10 ** 12])
def test_from_base_to_base_roundtrip(value, base) -> None:
    assert from_base(to_base(value, base), base) == value


@pytest.mark.parametrize(
    "value, expected",
    [
        ("hex", 16), ("HEX", 16), ("шестнадцатеричная", 16), ("16-ричная", 16),
        ("16-ричной", 16), ("bin", 2), ("двоичную", 2), ("бинарная", 2),
        ("oct", 8), ("восьмеричной", 8), ("dec", 10), ("десятичная", 10),
        ("32", 32), ("36-ричная", 36), ("2-ичная", 2), ("троичная", 3),
        ("пятеричной", 5), ("12-ричную", 12), (10, 10), (16, 16),
    ],
)
def test_resolve_base(value, expected) -> None:
    assert resolve_base(value) == expected


@pytest.mark.parametrize("bad", ["1", "37", "0", "-2", "семиричная", "abc", True, None, 1, 37])
def test_resolve_base_errors(bad) -> None:
    with pytest.raises(NumberKitError):
        resolve_base(bad)


@pytest.mark.parametrize(
    "base, expected",
    [(2, "двоичная"), (8, "восьмеричная"), (10, "десятичная"), (16, "шестнадцатеричная"),
     (7, "7-ричная"), (36, "36-ричная")],
)
def test_base_label(base, expected) -> None:
    assert base_label(base) == expected
    with pytest.raises(NumberKitError):
        base_label(base + 40)


# ------------------------------------------------------------------ handle: прописью
@pytest.mark.parametrize(
    "phrase, expected",
    [
        ("2500 прописью", "две тысячи пятьсот"),
        ("напиши число 21 словами", "двадцать один"),
        ("21 прописью", "двадцать один"),
        ("Прописью 1250, пожалуйста", "одна тысяча двести пятьдесят"),
        ("прописью -15", "минус пятнадцать"),
        ("минус 15 прописью", "минус пятнадцать"),
        ("прописью 1 000 000", "один миллион"),
        ("напиши словами число 42", "сорок два"),
        ("Мия, 2500 прописью", "две тысячи пятьсот"),
        ("прописью 0", "ноль"),
        ("напиши число 999 999 999 999 словами", number_to_words(999_999_999_999)),
    ],
)
def test_handle_number_words(phrase, expected) -> None:
    assert handle(phrase) == expected


@pytest.mark.parametrize(
    "phrase, expected",
    [
        ("сумма прописью 1250 рублей 50 копеек",
         "одна тысяча двести пятьдесят рублей пятьдесят копеек"),
        ("1250 рублей 50 копеек прописью",
         "одна тысяча двести пятьдесят рублей пятьдесят копеек"),
        ("прописью 1250 рублей", "одна тысяча двести пятьдесят рублей"),
        ("прописью 500 рублей 5 копеек", "пятьсот рублей пять копеек"),
        ("сумма прописью 1250,50", "одна тысяча двести пятьдесят рублей пятьдесят копеек"),
        ("сумма прописью 10 рублей 05 копеек", "десять рублей пять копеек"),
        ("сумма прописью 1250", "одна тысяча двести пятьдесят рублей"),
        ("сумма прописью 50 копеек", "ноль рублей пятьдесят копеек"),
        ("сумма прописью 1 рубль 1 копейка", "один рубль одна копейка"),
        ("прописью 1,5 рубля", "один рубль пятьдесят копеек"),
    ],
)
def test_handle_money_words(phrase, expected) -> None:
    assert handle(phrase) == expected


@pytest.mark.parametrize(
    "phrase, fragment",
    [
        ("прописью 1000000000000", "999 999 999 999"),
        ("напиши число 1000000000000 словами", "999 999 999 999"),
        ("прописью", "Назови целое число"),
        ("напиши число словами", "Назови целое число"),
        ("прописью abc", "Назови целое число"),
    ],
)
def test_handle_number_words_errors(phrase, fragment) -> None:
    reply = handle(phrase)
    assert isinstance(reply, str) and fragment in reply


# ------------------------------------------------------------------ handle: системы счисления
@pytest.mark.parametrize(
    "phrase, expected",
    [
        ("переведи 255 в шестнадцатеричную", "255 (десятичная) = ff (шестнадцатеричная)"),
        ("переведи 1010 из двоичной в десятичную", "1010 (двоичная) = 10 (десятичная)"),
        ("0xff в десятичную", "ff (шестнадцатеричная) = 255 (десятичная)"),
        ("переведи 100 из десятичной в восьмеричную", "100 (десятичная) = 144 (восьмеричная)"),
        ("какое число 0b1010", "1010 (двоичная) = 10 (десятичная)"),
        ("переведи 255 в 16-ричную", "255 (десятичная) = ff (шестнадцатеричная)"),
        ("переведи 255 в hex", "255 (десятичная) = ff (шестнадцатеричная)"),
        ("переведи 1010 из bin в dec", "1010 (двоичная) = 10 (десятичная)"),
        ("переведи 1a из hex в bin", "1a (шестнадцатеричная) = 11010 (двоичная)"),
        ("переведи -10 из десятичной в двоичную", "-10 (десятичная) = -1010 (двоичная)"),
        ("0b1010", "1010 (двоичная) = 10 (десятичная)"),
        ("0o17 в десятичную", "17 (восьмеричная) = 15 (десятичная)"),
        ("переведи 10 из десятичной в 36-ричную", "10 (десятичная) = a (36-ричная)"),
        ("какое число 0x10", "10 (шестнадцатеричная) = 16 (десятичная)"),
        ("переведи 255 в 16-ричную систему", "255 (десятичная) = ff (шестнадцатеричная)"),
        ("переведи число 77 из восьмеричной в двоичную", "77 (восьмеричная) = 111111 (двоичная)"),
        ("переведи 22 из троичной в десятичную", "22 (3-ричная) = 8 (десятичная)"),
        ("переведи 102 в двоичную", "102 (десятичная) = 1100110 (двоичная)"),
        ("переведи 0xff в двоичную", "ff (шестнадцатеричная) = 11111111 (двоичная)"),
        ("255 в шестнадцатеричную", "255 (десятичная) = ff (шестнадцатеричная)"),
        ("Мия, переведи 255 в шестнадцатеричную", "255 (десятичная) = ff (шестнадцатеричная)"),
    ],
)
def test_handle_base_conversions(phrase, expected) -> None:
    assert handle(phrase) == expected


@pytest.mark.parametrize(
    "phrase, fragment",
    [
        ("переведи 102 из двоичной в десятичную", "«2»"),
        ("0x1g в десятичную", "«g»"),
        ("переведи 255 в 37-ричную", "от 2 до 36"),
        ("переведи 255 в 1-ричную", "от 2 до 36"),
        ("переведи 8 из восьмеричной в десятичную", "не подходит"),
    ],
)
def test_handle_base_errors_are_clear(phrase, fragment) -> None:
    reply = handle(phrase)
    assert isinstance(reply, str) and fragment in reply


def test_handle_negative_bases_with_minus_word() -> None:
    assert handle("переведи минус 10 из десятичной в двоичную") == "-10 (десятичная) = -1010 (двоичная)"
    assert handle("переведи минус 1010 из двоичной в десятичную") == "-1010 (двоичная) = -10 (десятичная)"


@pytest.mark.parametrize(
    "phrase",
    [
        "", "   ", "привет", "который час", "сколько будет 2+2",
        "переведи 5 кг в фунты", "скажи другими словами",
        "расскажи про двоичную систему", "что такое hex",
        "как дела", "напомни через 5 минут чай", "открой блокнот",
    ],
)
def test_handle_foreign_phrases_return_none(phrase) -> None:
    assert handle(phrase) is None


def test_handle_accepts_none_and_never_raises(monkeypatch) -> None:
    assert handle(None) is None  # type: ignore[arg-type]
    assert handle(123) is None  # type: ignore[arg-type]
    assert handle(["2500 прописью"]) is None  # type: ignore[arg-type]
    assert handle("2500 прописью", now=None, cfg={"city": "Москва"}) == "две тысячи пятьсот"

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(numberkit, "number_to_words", boom)
    assert handle("2500 прописью") is None  # внутренняя ошибка не вылетает наружу


def test_module_has_no_network_imports() -> None:
    from pathlib import Path

    source = Path(numberkit.__file__).read_text(encoding="utf-8")
    for banned in ("requests", "urllib", "socket", "httpx", "http.client"):
        assert banned not in source
