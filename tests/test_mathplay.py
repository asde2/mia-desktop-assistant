"""Тесты числовых фокусов: app/brain/mathplay.py."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.brain import mathplay as mp


# ---------------------------------------------------------------------------
# Чистые функции
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("n", [2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 97, 101,
                               541, 1009, 7919, 104729, 1000000007, 999999999989])
def test_is_prime_true(n):
    assert mp.is_prime(n) is True


@pytest.mark.parametrize("n", [0, 1, -1, -7, 4, 6, 8, 9, 15, 21, 25, 49, 91, 561, 1105,
                               1729, 2465, 1001, 999999999999, 10 ** 12])
def test_is_prime_false(n):
    assert mp.is_prime(n) is False


def test_is_prime_limits_and_types():
    assert mp.is_prime(10 ** 12 - 11) is True
    with pytest.raises(mp.MathPlayError):
        mp.is_prime(10 ** 12 + 1)
    for bad in (2.5, "97", None, True):
        with pytest.raises(mp.MathPlayError):
            mp.is_prime(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("a", "b", "g", "l"),
    [(48, 18, 6, 144), (12, 18, 6, 36), (0, 5, 5, 0), (7, 13, 1, 91),
     (100, 75, 25, 300), (36, 36, 36, 36), (1, 1, 1, 1), (0, 0, 0, 0),
     (270, 192, 6, 8640)],
)
def test_gcd_lcm(a, b, g, l):
    assert mp.gcd(a, b) == g
    assert mp.lcm(a, b) == l


def test_gcd_lcm_reject_negative_and_non_int():
    for bad in ((-48, 18), (48, -18), (4.5, 2), ("48", 18), (True, 2)):
        with pytest.raises(mp.MathPlayError):
            mp.gcd(*bad)  # type: ignore[arg-type]
        with pytest.raises(mp.MathPlayError):
            mp.lcm(*bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("n", "value"),
    [(0, 1), (1, 1), (2, 2), (3, 6), (5, 120), (6, 720), (10, 3628800),
     (20, 2432902008176640000), (25, 15511210043330985984000000)],
)
def test_factorial(n, value):
    assert mp.factorial(n) == value


@pytest.mark.parametrize("bad", [-1, 26, 100, 2.5, "6", True])
def test_factorial_errors(bad):
    with pytest.raises(mp.MathPlayError):
        mp.factorial(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("n", "value"),
    [(0, 0), (7, 7), (42, 6), (12345, 15), (999999999999, 108), (10 ** 12, 1)],
)
def test_digit_sum(n, value):
    assert mp.digit_sum(n) == value


@pytest.mark.parametrize("bad", [-1, -123, 10 ** 12 + 1, 4.2, "12", None])
def test_digit_sum_errors(bad):
    with pytest.raises(mp.MathPlayError):
        mp.digit_sum(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("n", "count"),
    [(1, 1), (2, 2), (3, 2), (4, 3), (6, 4), (12, 6), (16, 5), (36, 9),
     (64, 7), (97, 2), (100, 9), (128, 8), (360, 24), (997, 2), (5040, 60)],
)
def test_count_divisors(n, count):
    assert mp.count_divisors(n) == count


@pytest.mark.parametrize("bad", [0, -1, -36, 10 ** 12 + 1, 4.5, "36", None])
def test_count_divisors_errors(bad):
    with pytest.raises(mp.MathPlayError):
        mp.count_divisors(bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# handle
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("простое ли число 97?", "97 — простое число."),
        ("Простое ли число 97", "97 — простое число."),
        ("проверь 561 на простоту", "561 — составное число."),
        ("проверь число 97 на простоту", "97 — простое число."),
        ("97 простое число?", "97 — простое число."),
        ("97 — простое число?", "97 — простое число."),
        ("является ли 2 простым числом", "2 — простое число."),
        ("1 — не простое и не составное число.", None),
        ("НОД 48 и 18", "НОД(48, 18) = 6."),
        ("НОД 48 и 18?", "НОД(48, 18) = 6."),
        ("найди НОД 48 и 18", "НОД(48, 18) = 6."),
        ("НОД(48, 18)", "НОД(48, 18) = 6."),
        ("наибольший общий делитель 48 и 18", "НОД(48, 18) = 6."),
        ("НОК 12 и 18", "НОК(12, 18) = 36."),
        ("НОК 12 и 18?", "НОК(12, 18) = 36."),
        ("найди НОК чисел 12 и 18", "НОК(12, 18) = 36."),
        ("наименьшее общее кратное 12 и 18", "НОК(12, 18) = 36."),
        ("факториал 6", "Факториал 6 = 720."),
        ("Факториал 6?", "Факториал 6 = 720."),
        ("чему равен факториал 6", "Факториал 6 = 720."),
        ("факториал 0", "Факториал 0 = 1."),
        ("6!", "Факториал 6 = 720."),
        ("сумма цифр числа 12345", "Сумма цифр 12345 = 15."),
        ("сумма цифр числа 12345?", "Сумма цифр 12345 = 15."),
        ("найди сумму цифр 12345", "Сумма цифр 12345 = 15."),
        ("сколько делителей у 36", "У 36 — 9 делителей."),
        ("сколько делителей у 36?", "У 36 — 9 делителей."),
        ("сколько делителей у числа 36", "У 36 — 9 делителей."),
        ("число делителей 36", "У 36 — 9 делителей."),
        ("сколько делителей у 12", "У 12 — 6 делителей."),
        ("сколько делителей у 2", "У 2 — 2 делителя."),
        ("сколько делителей у 1", "У 1 — 1 делитель."),
    ],
)
def test_handle_success(phrase, expected):
    if expected is None:
        assert mp.handle("простое ли число 1?") == "1 — не простое и не составное число."
    else:
        assert mp.handle(phrase) == expected


@pytest.mark.parametrize(
    ("phrase", "fragment"),
    [
        ("простое ли число -7?", "Отрицательные"),
        ("простое ли число 4,5?", "дробное"),
        ("простое ли число 4.5?", "дробное"),
        ("простое ли число abc?", "не число"),
        ("проверь 1000000000001 на простоту", "Слишком большое"),
        ("НОД -48 и 18", "Отрицательные"),
        ("НОК 12 и -18", "Отрицательные"),
        ("НОД 4,5 и 2", "дробное"),
        ("НОД 48", "два целых"),
        ("НОК 12 и", "два целых"),
        ("факториал -1", "Отрицательные"),
        ("факториал 30", "от 0 до 25"),
        ("факториал 4,5", "целых"),
        ("сумма цифр -15", "Отрицательные"),
        ("сумма цифр 4,5", "целых"),
        ("сумма цифр 1000000000001", "Слишком большое"),
        ("сколько делителей у 0", "нуля"),
        ("сколько делителей у -36", "Отрицательные"),
        ("сколько делителей у 4,5", "целых"),
        ("сколько делителей у 1000000000001", "Слишком большое"),
    ],
)
def test_handle_errors_are_messages(phrase, fragment):
    reply = mp.handle(phrase)
    assert isinstance(reply, str)
    assert fragment.lower() in reply.lower()


@pytest.mark.parametrize(
    "phrase",
    ["", "   ", "привет", "сколько времени?", "какая погода?", "проверь погоду",
     "2 + 2", "сколько будет 2 плюс 2", "расскажи анекдот", "НОД", "НОК",
     "факториал", "сумма цифр", "делители", None, 42, ["97"]],
)
def test_handle_foreign_and_empty(phrase):
    assert mp.handle(phrase) is None  # type: ignore[arg-type]


def test_handle_never_raises_on_weird_input():
    for phrase in ["простое ли число " + "9" * 300 + "?",
                   "факториал " + "9" * 100,
                   "НОД " + "9" * 100 + " и " + "8" * 100,
                   "сумма цифр -" + "0" * 50,
                   "сколько делителей у 1" + "0" * 20,
                   "простое ли число 00000097?",
                   "факториал 06",
                   "НОД 007 и 014",
                   "простое ли число +97?"]:
        reply = mp.handle(phrase)
        assert reply is None or isinstance(reply, str)


def test_source_has_no_dynamic_execution():
    source = Path(mp.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    called = {node.func.id for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    assert not (called & {"eval", "exec", "compile", "__import__", "open"})
    for token in ("eval(", "exec("):
        assert token not in source
    assert "compile(" not in source.replace("re.compile(", "")
