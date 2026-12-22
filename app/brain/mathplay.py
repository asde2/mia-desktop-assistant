"""Мия 3.2: числовые фокусы — простые числа, НОД/НОК, факториал, цифры, делители.

Публичный API:
    MathPlayError, MAX_INPUT, MAX_FACTORIAL
    is_prime, gcd, lcm, factorial, digit_sum, count_divisors, handle

Всё локально, без eval/exec/compile и без сети.  ``handle`` возвращает
короткий русский ответ или ``None`` для чужих фраз и никогда не бросает
исключений наружу.
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

__all__ = [
    "MathPlayError",
    "MAX_INPUT",
    "MAX_FACTORIAL",
    "is_prime",
    "gcd",
    "lcm",
    "factorial",
    "digit_sum",
    "count_divisors",
    "handle",
]

MAX_INPUT = 10 ** 12          # максимум для проверки простоты/цифр/делителей/НОД
MAX_FACTORIAL = 25            # факториал считаем для 0..25
_MR_BASES = (2, 3, 5, 7, 11, 13, 17)  # детерминированно для n < 341 550 071 728 321


class MathPlayError(ValueError):
    """Понятная пользователю ошибка числовой команды."""


def _require_int(value: Any, name: str = "Число") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MathPlayError(f"{name} должно быть целым.")
    return value


def is_prime(n: int) -> bool:
    """Детерминированно проверить простоту для |n| <= 10^12 (Миллер–Рабин)."""
    n = _require_int(n)
    if n < 2:
        return False
    if abs(n) > MAX_INPUT:
        raise MathPlayError(
            f"Слишком большое число: проверяю на простоту числа до {MAX_INPUT}."
        )
    for p in _MR_BASES:
        if n == p:
            return True
        if n % p == 0:
            return False
    # n - 1 = d * 2^s, d нечётно
    d = n - 1
    s = 0
    while d % 2 == 0:
        d //= 2
        s += 1
    for a in _MR_BASES:
        if a >= n:
            continue
        x = pow(a, d, n)
        if x == 1 or x == n - 1:
            continue
        for _ in range(s - 1):
            x = (x * x) % n
            if x == n - 1:
                break
        else:
            return False
    return True


def _require_nonnegative(value: Any, name: str = "Число") -> int:
    n = _require_int(value, name)
    if n < 0:
        raise MathPlayError("Отрицательные числа не подходят: нужно целое неотрицательное число.")
    return n


def gcd(a: int, b: int) -> int:
    """Наибольший общий делитель двух неотрицательных целых."""
    a = _require_nonnegative(a)
    b = _require_nonnegative(b)
    return math.gcd(a, b)


def lcm(a: int, b: int) -> int:
    """Наименьшее общее кратное двух неотрицательных целых."""
    a = _require_nonnegative(a)
    b = _require_nonnegative(b)
    if a == 0 or b == 0:
        return 0
    return a // math.gcd(a, b) * b


def factorial(n: int) -> int:
    """Факториал целого n от 0 до MAX_FACTORIAL (25)."""
    n = _require_nonnegative(n)
    if n > MAX_FACTORIAL:
        raise MathPlayError(
            f"Факториал считаю только для чисел от 0 до {MAX_FACTORIAL}."
        )
    return math.factorial(n)


def digit_sum(n: int) -> int:
    """Сумма десятичных цифр неотрицательного целого."""
    n = _require_nonnegative(n)
    if n > MAX_INPUT:
        raise MathPlayError(f"Слишком большое число: максимум {MAX_INPUT}.")
    return sum(int(ch) for ch in str(n))


def count_divisors(n: int) -> int:
    """Число натуральных делителей целого n >= 1."""
    n = _require_nonnegative(n)
    if n == 0:
        raise MathPlayError("У нуля бесконечно много делителей — назовите число от 1.")
    if n > MAX_INPUT:
        raise MathPlayError(f"Слишком большое число: максимум {MAX_INPUT}.")
    if n == 1:
        return 1
    remaining = n
    count = 1
    power = 0
    while remaining % 2 == 0:
        remaining //= 2
        power += 1
    count *= power + 1
    divisor = 3
    while divisor * divisor <= remaining:
        power = 0
        while remaining % divisor == 0:
            remaining //= divisor
            power += 1
        if power:
            count *= power + 1
        divisor += 2
    if remaining > 1:
        count *= 2
    return count


# ---------------------------------------------------------------------------
# handle
# ---------------------------------------------------------------------------

_PUNCT = " \t\r\n?!.,;:()\"'«»"
_INT_TOKEN = r"[+-]?\d+(?:[.,]\d+)?"
_STOP = set(" \t\r\n?!.,;:()\"'«»—–")


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _parse_int(raw: str) -> int:
    """Разобрать целое из пользовательской строки; ошибки — MathPlayError."""
    token = raw.strip().strip(_PUNCT).strip()
    if not token:
        raise MathPlayError("Не вижу числа. Назовите целое число, например: «простое ли число 97?»")
    if re.search(r"[A-Za-zА-Яа-яЁё]", token):
        raise MathPlayError(f"«{token[:30]}» — не число. Нужно целое число.")
    if re.fullmatch(r"[+-]?\d+", token):
        value = int(token)
    elif re.fullmatch(r"[+-]?\d+[.,]\d+", token):
        raise MathPlayError("Нужно целое число, а не дробное.")
    else:
        raise MathPlayError("Нужно целое число.")
    if abs(value) > MAX_INPUT:
        raise MathPlayError(
            f"Слишком большое число: я работаю с числами до {MAX_INPUT}."
        )
    if value < 0:
        raise MathPlayError("Отрицательные числа не подходят: нужно целое неотрицательное число.")
    return value


def _answer_prime(raw: str) -> str:
    n = _parse_int(raw)
    if n < 2:
        return f"{n} — не простое и не составное число."
    if is_prime(n):
        return f"{n} — простое число."
    return f"{n} — составное число."


def _extract_two(raw: str) -> tuple[str, str]:
    match = re.search(rf"({_INT_TOKEN})\s*(?:и|,|;|\s)\s*({_INT_TOKEN})", raw)
    if not match:
        raise MathPlayError("Нужно два целых числа, например: «НОД 48 и 18».")
    return match.group(1), match.group(2)


def _answer_gcd(raw: str) -> str:
    a_raw, b_raw = _extract_two(raw)
    a = _parse_int(a_raw)
    b = _parse_int(b_raw)
    return f"НОД({a}, {b}) = {gcd(a, b)}."


def _answer_lcm(raw: str) -> str:
    a_raw, b_raw = _extract_two(raw)
    a = _parse_int(a_raw)
    b = _parse_int(b_raw)
    return f"НОК({a}, {b}) = {lcm(a, b)}."


def _answer_factorial(raw: str) -> str:
    match = re.search(rf"({_INT_TOKEN})", raw)
    if not match:
        raise MathPlayError("Назовите число, например: «факториал 6».")
    token = match.group(1)
    if re.fullmatch(r"[+-]?\d+[.,]\d+", token):
        raise MathPlayError("Факториал определён только для целых неотрицательных чисел.")
    n = _parse_int(token)
    if n > MAX_FACTORIAL:
        raise MathPlayError(
            f"Факториал считаю только для чисел от 0 до {MAX_FACTORIAL}."
        )
    return f"Факториал {n} = {factorial(n)}."


def _answer_digit_sum(raw: str) -> str:
    match = re.search(rf"({_INT_TOKEN})", raw)
    if not match:
        raise MathPlayError("Назовите число, например: «сумма цифр числа 12345».")
    token = match.group(1)
    if re.fullmatch(r"[+-]?\d+[.,]\d+", token):
        raise MathPlayError("Сумма цифр считается только для целых чисел.")
    n = _parse_int(token)
    return f"Сумма цифр {n} = {digit_sum(n)}."


def _answer_divisors(raw: str) -> str:
    match = re.search(rf"({_INT_TOKEN})", raw)
    if not match:
        raise MathPlayError("Назовите число, например: «сколько делителей у 36».")
    token = match.group(1)
    if re.fullmatch(r"[+-]?\d+[.,]\d+", token):
        raise MathPlayError("Число делителей считается только для целых чисел.")
    n = _parse_int(token)
    if n == 0:
        raise MathPlayError("У нуля бесконечно много делителей — назовите число от 1.")
    count = count_divisors(n)
    return f"У {n} — {count} {_plural(count, 'делитель', 'делителя', 'делителей')}."


_PRIME_COMMANDS = (
    re.compile(r"^(?:а\s+)?простое\s+ли\s+(?:число\s+)?(?P<n>.+?)(?:\s+на\s+простоту)?$", re.IGNORECASE),
    re.compile(r"^проверь(?:те)?\s+(?:число\s+)?(?P<n>.+?)\s+на\s+простоту(?:\s+оно)?$", re.IGNORECASE),
    re.compile(r"^проверь(?:те)?\s+(?:число\s+)?(?P<n>.+?)\s+простое\s+ли(?:\s+оно)?$", re.IGNORECASE),
    re.compile(r"^(?P<n>\S+)\s*(?:—|–|-)?\s*простое\s+ли(?:\s+число)?$", re.IGNORECASE),
    re.compile(r"^(?P<n>\S+)\s*(?:—|–|-)?\s*простое\s+число$", re.IGNORECASE),
    re.compile(r"^является\s+ли\s+(?:число\s+)?(?P<n>.+?)\s+простым(?:\s+числом)?$", re.IGNORECASE),
)
_GCD_COMMANDS = (
    re.compile(r"^(?:найди(?:те)?\s+|вычисли(?:те)?\s+)?(?:НОД|наибольший\s+общий\s+делитель)(?:\s+чисел)?\s*[:—–]?\s*(?P<args>.+)$", re.IGNORECASE),
)
_LCM_COMMANDS = (
    re.compile(r"^(?:найди(?:те)?\s+|вычисли(?:те)?\s+)?(?:НОК|наименьшее\s+общее\s+кратное)(?:\s+чисел)?\s*[:—–]?\s*(?P<args>.+)$", re.IGNORECASE),
)
_FACTORIAL_COMMANDS = (
    re.compile(r"^(?:чему\s+равен\s+|найди(?:те)?\s+|вычисли(?:те)?\s+|посчитай(?:те)?\s+)?факториал(?:\s+числа)?\s*[:—–]?\s*(?P<arg>.+)$", re.IGNORECASE),
    re.compile(r"^(?:чему\s+равен\s+|найди(?:те)?\s+|вычисли(?:те)?\s+|посчитай(?:те)?\s+)?(?P<arg>\d+)\s*!$", re.IGNORECASE),
)
_DIGIT_SUM_COMMANDS = (
    re.compile(r"^(?:(?:найди(?:те)?|вычисли(?:те)?|посчитай(?:те)?)\s+сумму\s+цифр|(?:чему\s+равна\s+)?сумма\s+цифр)(?:\s+числа)?\s*[:—–]?\s*(?P<arg>.+)$", re.IGNORECASE),
)
_DIVISOR_COMMANDS = (
    re.compile(r"^сколько\s+делителей(?:\s+у)?(?:\s+числа)?\s*[:—–]?\s*(?P<arg>.+)$", re.IGNORECASE),
    re.compile(r"^число\s+делителей(?:\s+числа)?\s*[:—–]?\s*(?P<arg>.+)$", re.IGNORECASE),
    re.compile(r"^найди(?:те)?\s+(?:все\s+)?делители(?:\s+числа)?\s*[:—–]?\s*(?P<arg>.+)$", re.IGNORECASE),
)


def _dispatch(raw: str) -> str | None:
    text = re.sub(r"\s+", " ", raw.strip()).rstrip(" ?.,;:").strip()
    for pattern in _PRIME_COMMANDS:
        match = pattern.match(text)
        if match:
            return _answer_prime(match.group("n"))
    for pattern in _GCD_COMMANDS:
        match = pattern.match(text)
        if match:
            return _answer_gcd(match.group("args"))
    for pattern in _LCM_COMMANDS:
        match = pattern.match(text)
        if match:
            return _answer_lcm(match.group("args"))
    for pattern in _FACTORIAL_COMMANDS:
        match = pattern.match(text)
        if match:
            return _answer_factorial(match.group("arg"))
    for pattern in _DIGIT_SUM_COMMANDS:
        match = pattern.match(text)
        if match:
            return _answer_digit_sum(match.group("arg"))
    for pattern in _DIVISOR_COMMANDS:
        match = pattern.match(text)
        if match:
            return _answer_divisors(match.group("arg"))
    return None


def handle(text: str, *, now: datetime | None = None, cfg: Any = None) -> str | None:
    """Ответить на числовую команду или вернуть ``None`` для чужой фразы."""
    if not isinstance(text, str):
        return None
    if not text.strip():
        return None
    try:
        return _dispatch(text)
    except MathPlayError as exc:
        return str(exc)
    except Exception:  # noqa: BLE001 — handle не должен ронять вызывающий код
        return None
