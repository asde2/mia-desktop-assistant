"""Мия 3.2: числа прописью и системы счисления — офлайн, только stdlib.

Два карманных навыка:

* **Числа прописью.** ``number_to_words(2500)`` → «две тысячи пятьсот»;
  целые от 0 до 999 999 999 999, отрицательные — «минус …», с правильными
  окончаниями разрядов. Для денег — ``rubles_to_words(1250, 50)`` →
  «одна тысяча двести пятьдесят рублей пятьдесят копеек».
* **Системы счисления.** ``from_base`` / ``to_base`` для оснований 2..36,
  отрицательные числа, префиксы ``0x`` / ``0b`` / ``0o`` и словесные названия
  («двоичная», «шестнадцатеричная», «16-ричная», ``bin`` / ``hex`` / ``oct`` / ``dec``).

Живые фразы разбирает :func:`handle` (общий контракт мини-модулей Мии):
«2500 прописью», «напиши число 21 словами», «сумма прописью 1250 рублей
50 копеек», «переведи 255 в шестнадцатеричную», «переведи 1010 из двоичной
в десятичную», «0xff в десятичную», «переведи 100 из десятичной в
восьмеричную», «какое число 0b1010». Для чужих фраз возвращается ``None``;
исключения наружу не выходят, текст пользователя не логируется.
"""
from __future__ import annotations

import logging
import re
from typing import Any

log = logging.getLogger("numberkit")

__all__ = [
    "NumberKitError",
    "number_to_words",
    "rubles_to_words",
    "from_base",
    "to_base",
    "resolve_base",
    "base_label",
    "handle",
]

MAX_NUMBER = 999_999_999_999
MAX_BASE_VALUE = 10 ** 15
MAX_DIGITS = 64


class NumberKitError(ValueError):
    """Понятная ошибка числового навыка (число не то, цифра не та и т. п.)."""


# ------------------------------------------------------------------ прописью
_UNITS_M = ("", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_UNITS_F = ("", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_TEENS = (
    "десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
    "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать",
)
_TENS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто")
_HUNDREDS = ("", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот")
_SCALES: tuple[tuple[int, tuple[str, str, str], bool], ...] = (
    (10 ** 9, ("миллиард", "миллиарда", "миллиардов"), False),
    (10 ** 6, ("миллион", "миллиона", "миллионов"), False),
    (10 ** 3, ("тысяча", "тысячи", "тысяч"), True),
)
_RUBLE_FORMS = ("рубль", "рубля", "рублей")
_KOPECK_FORMS = ("копейка", "копейки", "копеек")


def _plural(count: int, forms: tuple[str, str, str]) -> str:
    count = abs(int(count))
    if count % 100 in (11, 12, 13, 14):
        return forms[2]
    last = count % 10
    if last == 1:
        return forms[0]
    if last in (2, 3, 4):
        return forms[1]
    return forms[2]


def _as_int(value: Any) -> int:
    """Принять целое (int, целочисленный float, строку цифр) или понятно отказать."""
    if isinstance(value, bool) or value is None:
        raise NumberKitError("Нужно целое число.")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise NumberKitError("Нужно целое число — без дробной части.")
    if isinstance(value, str):
        cleaned = value.strip().replace("\u00a0", "").replace(" ", "").replace("_", "").replace("−", "-")
        if re.fullmatch(r"[+-]?\d+", cleaned):
            return int(cleaned)
        raise NumberKitError("Это не целое число.")
    raise NumberKitError("Это не целое число.")


def _under_1000(n: int, feminine: bool = False) -> str:
    parts: list[str] = []
    hundreds, rest = divmod(n, 100)
    if hundreds:
        parts.append(_HUNDREDS[hundreds])
    if rest >= 20:
        tens, ones = divmod(rest, 10)
        parts.append(_TENS[tens])
        if ones:
            parts.append((_UNITS_F if feminine else _UNITS_M)[ones])
    elif rest >= 10:
        parts.append(_TEENS[rest - 10])
    elif rest:
        parts.append((_UNITS_F if feminine else _UNITS_M)[rest])
    return " ".join(p for p in parts if p)


def number_to_words(n: int) -> str:
    """Целое число прописью по-русски (мужской род), 0..999 999 999 999.

    ``0 → 'ноль'``, ``2500 → 'две тысячи пятьсот'``,
    ``-15 → 'минус пятнадцать'``.
    """
    value = _as_int(n)
    if abs(value) > MAX_NUMBER:
        raise NumberKitError("Число должно быть от 0 до 999 999 999 999 (по модулю).")
    if value == 0:
        return "ноль"
    prefix = "минус " if value < 0 else ""
    remaining = abs(value)
    parts: list[str] = []
    for factor, forms, feminine in _SCALES:
        count = remaining // factor
        if count:
            parts.append(_under_1000(count, feminine))
            parts.append(_plural(count, forms))
            remaining %= factor
    if remaining:
        parts.append(_under_1000(remaining))
    return prefix + " ".join(parts)


def rubles_to_words(rubles: int, kopecks: int | None = None) -> str:
    """Сумма прописью: ``rubles_to_words(1250, 50)`` →
    «одна тысяча двести пятьдесят рублей пятьдесят копеек».

    Если ``kopecks`` не переданы — только рубли. Копейки — женского рода
    («одна копейка», «две копейки»).
    """
    r = _as_int(rubles)
    if r < 0 or r > MAX_NUMBER:
        raise NumberKitError("Сумма должна быть от 0 до 999 999 999 999 рублей.")
    k = _as_int(kopecks) if kopecks is not None else None
    if k is not None and not 0 <= k <= 99:
        raise NumberKitError("Копеек должно быть от 0 до 99.")
    text = f"{number_to_words(r)} {_plural(r, _RUBLE_FORMS)}"
    if k is not None:
        kopeck_words = "ноль" if k == 0 else _under_1000(k, feminine=True)
        text += f" {kopeck_words} {_plural(k, _KOPECK_FORMS)}"
    return text


# ------------------------------------------------------------------ системы счисления
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _check_base(base: Any) -> int:
    if isinstance(base, bool):
        raise NumberKitError("Основание системы счисления должно быть числом от 2 до 36.")
    try:
        value = int(base)
    except (TypeError, ValueError):
        raise NumberKitError("Основание системы счисления должно быть числом от 2 до 36.") from None
    if not 2 <= value <= 36:
        raise NumberKitError("Основание системы счисления — от 2 до 36.")
    return value


def resolve_base(value: Any) -> int:
    """Основание из числа или слова: ``16``, ``'16-ричная'``, ``'hex'``, ``'двоичная'``…"""
    if isinstance(value, bool):
        raise NumberKitError("Основание системы счисления должно быть числом от 2 до 36.")
    if isinstance(value, int):
        return _check_base(value)
    text = str(value or "").strip().casefold().replace("ё", "е")
    text = re.sub(r"\s+", " ", text)
    if re.fullmatch(r"[+-]?\d+", text):
        return _check_base(int(text))
    compact = text.replace(" ", "").replace("-", "").replace("_", "")
    roots = {
        "двоичн": 2, "бинарн": 2, "восьмеричн": 8, "десятичн": 10,
        "шестнадцатеричн": 16, "шестнадцатиричн": 16,
        "троичн": 3, "четверичн": 4, "пятеричн": 5, "шестеричн": 6,
        "семеричн": 7, "девятеричн": 9, "двенадцатеричн": 12,
    }
    for root, base in roots.items():
        if compact.startswith(root):
            return base
    match = re.fullmatch(r"(\d{1,2})(?:ичн|ричн)\w*", compact)
    if match:
        return _check_base(int(match.group(1)))
    aliases = {"bin": 2, "binary": 2, "oct": 8, "octal": 8, "dec": 10, "decimal": 10, "hex": 16, "hexadecimal": 16}
    if compact in aliases:
        return aliases[compact]
    raise NumberKitError("Не поняла систему счисления. Назови основание от 2 до 36, например «шестнадцатеричная» или «16».")


def base_label(base: int) -> str:
    """Русское название системы: «двоичная», «шестнадцатеричная», «7-ричная»…"""
    value = _check_base(base)
    return {2: "двоичная", 8: "восьмеричная", 10: "десятичная", 16: "шестнадцатеричная"}.get(
        value, f"{value}-ричная"
    )


def _base_arg(base: Any) -> int | None:
    if base is None:
        return None
    if isinstance(base, bool):
        raise NumberKitError("Основание системы счисления должно быть числом от 2 до 36.")
    if isinstance(base, int):
        return _check_base(base)
    return resolve_base(base)


def from_base(text: str, base: int | str | None = None) -> int:
    """Перевести запись ``text`` из системы ``base`` в целое число.

    Поддерживает знак «-», префиксы ``0x`` / ``0b`` / ``0o`` (если ``base`` не
    задан или совпадает с префиксом) и основания 2..36. Ограничения: длина
    записи ≤ 64 цифры, модуль значения ≤ 10^15.
    """
    if not isinstance(text, str):
        raise NumberKitError("Число для перевода должно быть строкой.")
    raw = text.strip().casefold().replace("−", "-").replace("\u00a0", "")
    if not raw:
        raise NumberKitError("Пустое число — нечего переводить.")
    sign = ""
    if raw[0] in "+-":
        sign, raw = raw[0], raw[1:].strip()
    prefix_base: int | None = None
    prefix_text = ""
    if raw[:2] in ("0x", "0b", "0o"):
        prefix_base = {"0x": 16, "0b": 2, "0o": 8}[raw[:2]]
        prefix_text = raw[:2]
        raw = raw[2:]
    if base is None:
        working_base = prefix_base if prefix_base is not None else 10
    else:
        working_base = _base_arg(base)  # type: ignore[assignment]
        if prefix_base is not None and prefix_base != working_base:
            raise NumberKitError(
                f"Префикс {prefix_text} означает основание {prefix_base}, а не {working_base}."
            )
    if not raw:
        raise NumberKitError("После префикса нет цифр.")
    if len(raw) > MAX_DIGITS:
        raise NumberKitError("Слишком длинная запись числа (максимум 64 цифры).")
    value = 0
    for char in raw:
        digit = _DIGITS.find(char)
        if digit < 0 or digit >= working_base:
            raise NumberKitError(
                f"Символ «{char}» не подходит для системы счисления с основанием {working_base}."
            )
        value = value * working_base + digit
        if value > MAX_BASE_VALUE:
            raise NumberKitError("Слишком большое число — максимум 10^15.")
    return -value if sign == "-" else value


def to_base(n: int, base: int | str = 10) -> str:
    """Перевести целое ``n`` в систему ``base`` (2..36); отрицательные — со знаком «-»."""
    value = _as_int(n)
    working_base = _base_arg(base)
    assert working_base is not None
    if abs(value) > MAX_BASE_VALUE:
        raise NumberKitError("Слишком большое число — максимум 10^15.")
    if value == 0:
        return "0"
    negative = value < 0
    value = abs(value)
    digits: list[str] = []
    while value:
        value, remainder = divmod(value, working_base)
        digits.append(_DIGITS[remainder])
    result = "".join(reversed(digits))
    return "-" + result if negative else result


# ------------------------------------------------------------------ разбор фраз
_WAKE_RE = re.compile(r"^\s*(?:мия|миа|кити|мия[-\s]тян|дипсик)\s*[!,:]?\s+", re.IGNORECASE)
_POLITE_RE = re.compile(r"(?:^|\s)(?:пожалуйста|пожалуй|плиз|пж)(?=\s|$)", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")


def _raw_clean(text: str) -> str:
    value = _WAKE_RE.sub("", text.strip())
    value = _POLITE_RE.sub(" ", value)
    return _WS_RE.sub(" ", value).strip()


def _norm(text: str) -> str:
    value = _raw_clean(text).casefold().replace("ё", "е")
    return value.replace("−", "-")


_NUM_RE = re.compile(r"(?<![\d])-?\d{1,3}(?: \d{3})+(?!\d)|(?<![\d])-?\d+")
_MONEY_RUB_RE = re.compile(r"(\d[\d\s]*?)(?:[.,](\d{1,2}))?\s*(?:руб\w*\.?|₽|р\.)(?!\w)")
_MONEY_KOP_RE = re.compile(r"(\d{1,2})\s*(?:коп\w*\.?|к\.)(?!\w)")
_AMOUNT_RE = re.compile(r"(\d[\d\s]*?)(?:[.,](\d{1,2}))?(?!\d)")


def _money_reply(norm: str) -> str | None:
    if "минус" in norm or re.search(r"(?:^|\s)-\s*\d", norm):
        return "Отрицательную сумму прописью не пишу — назови сумму без минуса."
    rub = _MONEY_RUB_RE.search(norm)
    if rub is not None:
        rubles = int(re.sub(r"\s+", "", rub.group(1)))
        explicit_kop = _MONEY_KOP_RE.search(norm, rub.end())
        frac = rub.group(2)
        if explicit_kop is not None:
            kopecks: int | None = int(explicit_kop.group(1))
        elif frac is not None:
            kopecks = int(frac.ljust(2, "0"))
        else:
            kopecks = None
        return rubles_to_words(rubles, kopecks)
    kop = _MONEY_KOP_RE.search(norm)
    if kop is not None:
        return rubles_to_words(0, int(kop.group(1)))
    amount = _AMOUNT_RE.search(norm)
    if amount is None:
        return None
    rubles = int(re.sub(r"\s+", "", amount.group(1)))
    frac = amount.group(2)
    return rubles_to_words(rubles, int(frac.ljust(2, "0")) if frac is not None else None)


def _handle_words(norm: str) -> str | None:
    digits = re.search(r"\d", norm)
    word_cue = "прописью" in norm or ("словами" in norm and digits is not None)
    if "прописью" not in norm and "словами" not in norm:
        return None
    money_like = any(marker in norm for marker in ("руб", "коп", "₽")) or "сумма" in norm
    if money_like and ("прописью" in norm or digits is not None):
        reply = _money_reply(norm)
        if reply is not None:
            return reply
    if not word_cue:
        if (
            "прописью" in norm
            or "число" in norm
            or re.search(r"(?:напиши|назови|запиши|напечатай)\s+(?:мне\s+)?(?:это\s+)?словами", norm)
        ):
            return "Назови целое число цифрами — напишу прописью. Например: «2500 прописью»."
        return None
    match = _NUM_RE.search(norm)
    if match is None:
        return "Назови целое число цифрами — напишу прописью. Например: «2500 прописью»."
    token = match.group(0).replace(" ", "")
    value = int(token)
    before = norm[: match.start()].rstrip()
    if before.endswith("минус") and value > 0:
        value = -value
    return number_to_words(value)


_BASE_WORD_SRC = (
    r"(?:\d{1,2}\s*-?\s*(?:ичн|ричн)\w*|двоичн\w*|бинарн\w*|восьмеричн\w*|"
    r"десятичн\w*|шестнадцатеричн\w*|шестнадцатиричн\w*|троичн\w*|четверичн\w*|"
    r"пятеричн\w*|шестеричн\w*|семеричн\w*|девятеричн\w*|двенадцатеричн\w*|"
    r"\b(?:hex|bin|oct|dec)\b)"
)
_BASE_WORD_RE = re.compile(_BASE_WORD_SRC)
_PREFIX_RE = re.compile(r"(?<![\w-])(0[xbo])([0-9a-z]+)(?![\w-])")
_SOURCE_BASE_RE = re.compile(r"(?:^|\s)(?:из|со|с)\s+(?:" + _BASE_WORD_SRC + r")")
_TARGET_BASE_RE = re.compile(r"(?:^|\s)(?:в|во)\s+(?:" + _BASE_WORD_SRC + r")")
_CONVERT_CUE_RE = re.compile(
    r"перевед|перевести|перевод|преобразуй|какое число|что за число|расшифруй|"
    r"представь|покажи|запиши|сколько будет|чему равно|что значит|перевести"
)
_TOKEN_RE = re.compile(r"(?<![\w-])[+-]?[0-9a-z]+(?![\w-])")
_NON_NUMBER_WORDS = frozenset({"convert", "to", "from", "in", "number", "translate", "what", "is"})


def _base_after(regex: re.Pattern[str], norm: str) -> int | None:
    match = regex.search(norm)
    if match is None:
        return None
    fragment = norm[match.start():]
    word_match = _BASE_WORD_RE.search(fragment)
    if word_match is None:
        return None
    return resolve_base(word_match.group(0))


def _handle_bases(norm: str) -> str | None:
    prefix_match = _PREFIX_RE.search(norm)
    target_base = _base_after(_TARGET_BASE_RE, norm)
    source_base = _base_after(_SOURCE_BASE_RE, norm)
    has_base_signal = prefix_match is not None or target_base is not None or source_base is not None
    if not has_base_signal:
        return None
    # Ищем число: сначала префиксное (0x/0b/0o), потом обычный токен с цифрой.
    token: str | None = None
    if prefix_match is not None:
        token = prefix_match.group(2)
        src_base = {"0x": 16, "0b": 2, "0o": 8}[prefix_match.group(1)]
    else:
        tokens = list(_TOKEN_RE.finditer(norm))
        chosen: re.Match[str] | None = None
        for require_digit in (True, False):
            for candidate in tokens:
                candidate_text = candidate.group(0)
                if _BASE_WORD_RE.fullmatch(candidate_text) or candidate_text in _NON_NUMBER_WORDS:
                    continue
                has_digit = any(ch.isdigit() for ch in candidate_text)
                if require_digit and not has_digit:
                    continue
                if not require_digit and (has_digit or (source_base is None and target_base is None)):
                    continue
                chosen = candidate
                break
            if chosen is not None:
                break
        if chosen is None:
            return None
        token = chosen.group(0)
        before = norm[: chosen.start()].rstrip()
        if before.endswith("минус") and not token.startswith("-"):
            token = "-" + token
        src_base = source_base if source_base is not None else 10
    dst_base = target_base if target_base is not None else 10
    if src_base is None:
        src_base = 10
    value = from_base(token, src_base)
    result = to_base(value, dst_base)
    return f"{token} ({base_label(src_base)}) = {result} ({base_label(dst_base)})"


def handle(text: str, *, now=None, cfg=None) -> str | None:
    """Обработать фразу про числа прописью или перевод систем счисления.

    Возвращает готовый короткий ответ или ``None``, если фраза не наша.
    Никогда не бросает исключений и не логирует текст пользователя.
    """
    del now, cfg
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        norm = _norm(text)
        if not norm:
            return None
        if "прописью" in norm or "словами" in norm:
            reply = _handle_words(norm)
            if reply is not None:
                return reply
        return _handle_bases(norm)
    except NumberKitError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 — handle не должен бросать
        log.warning("numberkit handler failed: %s", type(exc).__name__)
        return None
