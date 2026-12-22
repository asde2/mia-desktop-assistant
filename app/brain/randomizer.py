"""Мия 3.1: рандомайзер для быстрых локальных команд.

Монетка, кубики (включая dN), случайное число в диапазоне и выбор из
вариантов.  Сетевых вызовов нет; это игра, а не криптография.  Чистые функции
принимают ``rng`` (``random.Random``) для детерминированных тестов, а
:func:`handle` использует модульный ``RNG`` (по умолчанию ``SystemRandom``).
"""
from __future__ import annotations

import logging
import random
import re
from typing import Any, Sequence

log = logging.getLogger("randomizer")

RNG: random.Random = random.SystemRandom()
MIN_DICE, MAX_DICE = 1, 10
MIN_SIDES, MAX_SIDES = 2, 1000

_POLITE_RE = re.compile(r"\b(?:пожалуйста|пожалуй|плиз)\b")
_PUNCT = " ?!.,;:—–-"


class RandomizerError(ValueError):
    """Некорректный запрос к рандомайзеру (с понятным пользователю текстом)."""


def _rng(rng: random.Random | None) -> random.Random:
    return RNG if rng is None else rng


def _norm(text: Any) -> str:
    value = " ".join(str(text or "").casefold().replace("ё", "е").replace(",", " ").split())
    value = _POLITE_RE.sub(" ", value)
    return " ".join(value.split()).strip(_PUNCT)


def _clean_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RandomizerError(f"{name} должно быть целым числом.")
    return value


# ------------------------------------------------------------------ coin
_COIN_TRIGGERS = frozenset({
    "брось монетку", "брось монету", "подбрось монетку", "подбрось монету",
    "кинь монетку", "кинь монету", "подкинь монетку", "подкинь монету",
    "брось-ка монетку", "кинь-ка монетку", "орел или решка", "орел или решку",
    "монетка", "монетку", "орел",
})


def coin_side(rng: random.Random | None = None) -> str:
    """Вернуть «Орёл» или «Решка»."""
    return "Орёл" if _rng(rng).randrange(2) == 0 else "Решка"


def flip_coin(rng: random.Random | None = None) -> str:
    """Бросить монетку и вернуть готовый ответ: «Орёл!» или «Решка!»."""
    return f"{coin_side(rng)}!"


def parse_coin(text: str) -> bool:
    return isinstance(text, str) and _norm(text) in _COIN_TRIGGERS


# ------------------------------------------------------------------ dice
_COUNT_WORDS = {
    "один": 1, "одну": 1, "одна": 1, "два": 2, "две": 2, "пару": 2, "пара": 2,
    "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
    "девять": 9, "десять": 10,
}
_VERBS = r"(?:брось|кинь|подбрось|подкинь|бросай|кидай|кинь-ка|брось-ка)"
_D20_RE = re.compile(
    rf"^(?:(?:{_VERBS})(?:\s+мне)?\s+)?(?:(?:кубик|кость)\s+)?d(?P<sides>\d+)$"
)
_DICE_RE = re.compile(
    rf"^(?:(?:{_VERBS})(?:\s+мне)?\s+)?"
    r"(?P<count>один|одну|одна|два|две|пару|пара|три|четыре|пять|шесть|семь|восемь|девять|десять|\d+)?\s*"
    r"(?:игральн(?:ый|ых|ые|ую)\s+)?"
    r"(?:кубик(?:а|ов|и)?|кост(?:и|ей|ью|ь)?)\s*$"
)


def parse_dice(text: str) -> tuple[int, int] | None:
    """Разобрать «брось два кубика» / «кубик d20» → (количество, граней)."""
    if not isinstance(text, str):
        return None
    s = _norm(text)
    m = _D20_RE.match(s)
    if m:
        return 1, int(m.group("sides"))
    m = _DICE_RE.match(s)
    if not m:
        return None
    raw = m.group("count")
    if raw is None:
        count = 1
    elif raw.isdigit():
        count = int(raw)
    else:
        count = _COUNT_WORDS.get(raw, 1)
    return count, 6


def roll_die(sides: int = 6, rng: random.Random | None = None) -> int:
    """Один бросок кубика с ``sides`` гранями (2..1000)."""
    sides = _clean_int(sides, "Число граней")
    if not (MIN_SIDES <= sides <= MAX_SIDES):
        raise RandomizerError(f"Кубик должен быть от d{MIN_SIDES} до d{MAX_SIDES}, а не d{sides}.")
    return _rng(rng).randint(1, sides)


def roll_dice(count: int = 1, sides: int = 6, rng: random.Random | None = None) -> list[int]:
    """Несколько бросков; количество 1..10, граней 2..1000."""
    count = _clean_int(count, "Количество кубиков")
    sides = _clean_int(sides, "Число граней")
    if not (MIN_DICE <= count <= MAX_DICE):
        raise RandomizerError(f"За раз можно бросить от {MIN_DICE} до {MAX_DICE} кубиков.")
    if not (MIN_SIDES <= sides <= MAX_SIDES):
        raise RandomizerError(f"Кубик должен быть от d{MIN_SIDES} до d{MAX_SIDES}, а не d{sides}.")
    rng_obj = _rng(rng)
    return [rng_obj.randint(1, sides) for _ in range(count)]


def format_dice(values: Sequence[int], sides: int = 6) -> str:
    """Короткий текст результата броска."""
    nums = [int(v) for v in values]
    if not nums:
        raise RandomizerError("Нет результатов броска.")
    if len(nums) == 1:
        if sides != 6:
            return f"Выпало {nums[0]} (d{sides})."
        return f"Выпало {nums[0]}."
    if len(nums) == 2:
        body = f"Выпало {nums[0]} и {nums[1]}."
    else:
        body = "Выпало " + ", ".join(str(v) for v in nums) + "."
    return f"{body} Сумма: {sum(nums)}."


# ------------------------------------------------------------- numbers
_RANGE_RE = re.compile(
    r"^(?:дай\s+|скажи\s+|назови\s+|загадай\s+|выбери\s+|сгенерируй\s+|кинь\s+|брось\s+)?"
    r"(?:мне\s+)?(?:(?:случайное|случайную|случайно|рандомное|любое)\s+)?"
    r"(?:(?:число|цифру|номер)\s+)?"
    r"от\s+(?P<low>-?\d+)\s+до\s+(?P<high>-?\d+)(?:\s+включительно)?$"
)
_RANGE_CUES = ("случайн", "рандом", "загада", "числ", "цифр", "номер")


def parse_range(text: str) -> tuple[int, int] | None:
    """Разобрать «случайное число от 1 до 100» → (1, 100)."""
    if not isinstance(text, str):
        return None
    s = _norm(text)
    m = _RANGE_RE.match(s)
    if not m or not any(cue in s for cue in _RANGE_CUES):
        return None
    return int(m.group("low")), int(m.group("high"))


def random_number(low: int, high: int, rng: random.Random | None = None) -> int:
    """Целое число из [low, high] включительно."""
    low = _clean_int(low, "Нижняя граница")
    high = _clean_int(high, "Верхняя граница")
    if low > high:
        raise RandomizerError("Нижняя граница больше верхней — проверь числа.")
    return _rng(rng).randint(low, high)


# -------------------------------------------------------------- choice
_CHOICE_RE = re.compile(
    r"^(?:"
    r"(?:выбери|выберите|выбирай)\s+(?:мне\s+)?(?:одно\s+|один\s+)?(?:из(?:\s+вариантов)?|среди)\s*[:\-]?\s*"
    r"|жребий\s*[:\-]?\s*"
    r"|(?:случайный|слепой)\s+выбор\s*[:\-]?\s*"
    r"|выбери\s*[:\-]\s*"
    r")(?P<body>.*)$",
    re.IGNORECASE,
)
_CHOICE_SPLIT_RE = re.compile(r"\s*[,;]\s*|\s+(?:или|либо)\s+", re.IGNORECASE)
_LEAD_OR_RE = re.compile(r"^(?:или|либо)\b[\s,]*", re.IGNORECASE)


def parse_choices(text: str) -> list[str] | None:
    """Вернуть список вариантов или ``None``, если это не запрос выбора.

    Пустой список / один вариант означают, что команда распознана, но
    вариантов недостаточно — :func:`handle` подскажет, как её поправить.
    """
    if not isinstance(text, str):
        return None
    raw = " ".join(text.strip().split())
    if not raw:
        return None
    raw = _POLITE_RE.sub(" ", raw)
    raw = " ".join(raw.split()).strip(" ?!.")
    m = _CHOICE_RE.match(raw)
    if not m:
        return None
    body = m.group("body").strip()
    if not body:
        return []
    options: list[str] = []
    for piece in _CHOICE_SPLIT_RE.split(body):
        piece = _LEAD_OR_RE.sub("", piece.strip())
        piece = piece.strip().strip("\"'«»„“”).?!…").strip()
        if piece:
            options.append(piece)
    return options


def choose_option(options: Sequence[str], rng: random.Random | None = None) -> str:
    """Выбрать один вариант из двух и более."""
    cleaned = [str(o).strip() for o in (options or []) if str(o).strip()]
    if len(cleaned) < 2:
        raise RandomizerError("Нужно хотя бы два варианта — через запятую или «или».")
    return _rng(rng).choice(cleaned)


# ----------------------------------------------------------------- handle
def handle(text: str, *, now=None, cfg=None) -> str | None:
    """Обработать команду рандомайзера; ``None`` — фраза не наша."""
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        if parse_coin(text):
            return flip_coin()
        dice = parse_dice(text)
        if dice is not None:
            count, sides = dice
            values = roll_dice(count, sides)
            return format_dice(values, sides)
        bounds = parse_range(text)
        if bounds is not None:
            value = random_number(bounds[0], bounds[1])
            return f"Случайное число: {value}."
        choices = parse_choices(text)
        if choices is not None:
            choice = choose_option(choices)
            return f"Мой выбор: {choice}."
        return None
    except RandomizerError as exc:
        return str(exc) or "Не получилось — проверь запрос."
    except Exception as exc:  # noqa: BLE001 — handle никогда не бросает наружу
        log.debug("randomizer handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "RandomizerError", "RNG", "handle", "coin_side", "flip_coin", "parse_coin",
    "parse_dice", "roll_die", "roll_dice", "format_dice", "parse_range",
    "random_number", "parse_choices", "choose_option",
]
