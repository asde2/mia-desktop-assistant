"""Russian wake-word stripping and intent recognition.

Pure functions: no I/O, no globals mutated, safe to unit-test without audio,
network or a GUI.  The voice pipeline calls::

    from co import intents

    rest, woke = intents.strip_wake(text, cfg.wake_words)
    intent = intents.parse(rest)

Intent names and their ``args``::

    empty          —
    stop           —                     "замолчи", "стоп", "хватит"
    cancel         —                     "отмена", "неважно"
    time           —                     "который час", "какое сегодня число"
    system_info    {what}                what: ram|cpu|disk|processes|battery|gpu
    reminder       {delay_seconds, text, spoken}
    web_search     {query}               "найди в интернете погоду", "что такое X"
    open_app       {app|None, spoken}    app: notepad|calc|explorer|...
    open_url       {url, spoken}         "открой ютуб"
    volume         {direction}           direction: up|down|mute|unmute
    screenshot     —                     "сделай скриншот"
    smalltalk      {kind}                kind: greet|thanks|how_are_you|bye|yes|no
    chat           {text}                everything else -> LLM

The parser is deliberately deterministic: a language model is a last resort, not
the first one.  This keeps the assistant fast and predictable for common
commands.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable

# --------------------------------------------------------------------------- #
# aliases
# --------------------------------------------------------------------------- #
APP_ALIASES: dict[str, str] = {
    "блокнот": "notepad",
    "блокнотик": "notepad",
    "калькулятор": "calc",
    "проводник": "explorer",
    "файлы": "explorer",
    "паинт": "mspaint",
    "пейнт": "mspaint",
    "ворд": "winword",
    "word": "winword",
    "эксель": "excel",
    "excel": "excel",
    "телеграм": "telegram",
    "телеграмм": "telegram",
    "дискорд": "discord",
    "стим": "steam",
    "параметры": "ms-settings:",
    "настройки": "ms-settings:",
    "диспетчер задач": "taskmgr",
    "терминал": "wt",
    "консоль": "cmd",
    "vs code": "code",
    "вс код": "code",
    "редактор кода": "code",
}

URL_ALIASES: dict[str, str] = {
    "ютуб": "https://youtube.com",
    "youtube": "https://youtube.com",
    "гугл": "https://google.com",
    "google": "https://google.com",
    "яндекс": "https://ya.ru",
    "вконтакте": "https://vk.com",
    "вк": "https://vk.com",
    "гитхаб": "https://github.com",
    "github": "https://github.com",
}

OPEN_VERBS = (
    "открой",
    "откройте",
    "открывай",
    "запусти",
    "запустите",
    "включи",
    "включите",
)

STOP_WORDS = ("замолчи", "заткнись", "тихо", "стоп", "хватит", "перестань", "помолчи")
CANCEL_WORDS = ("отмена", "отмени", "неважно", "забудь", "ничего")

CONFIRM_WORDS = ("да", "ага", "угу", "конечно", "договорились", "подтверждаю", "верно")
DENY_WORDS = ("нет", "неа", "не", "отказ")

TIME_QUERIES = (
    "который час",
    "сколько времени",
    "сколько сейчас времени",
    "какое сейчас время",
    "какое сегодня число",
    "какое число",
    "какой сегодня день",
    "какое сегодня",
)

SEARCH_PREFIXES = (
    "найди",
    "найдите",
    "поищи",
    "поищите",
    "погугли",
    "погуглите",
    "загугли",
    "загуглите",
    "ищи",
    "поиск",
)

SEARCH_MARKERS = (
    "погод",
    "новост",
    "курс доллара",
    "курс евро",
    "что такое",
    "кто такой",
    "кто такая",
    "что значит",
    "сколько стоит",
    "найди в интернете",
)

SYSTEM_INFO: list[tuple[tuple[str, ...], str]] = [
    (("оператив", "озу", "ram", "сколько памяти", "памяти", "сколько озу"), "ram"),
    (("процессор", "цпу", "cpu", "загруж", "нагрузк"), "cpu"),
    (("диск", "свободного места", "сколько места", "место на диске", "ssd", "винчестер"), "disk"),
    (("процесс", "какие процессы", "что запущено", "что работает"), "processes"),
    (("батаре", "заряд", "аккумулятор"), "battery"),
    (("видюх", "видеокарт", "gpu"), "gpu"),
]

GREET_WORDS = (
    "привет",
    "приветик",
    "здравствуй",
    "здравствуйте",
    "хай",
    "доброе утро",
    "добрый день",
    "добрый вечер",
)
THANKS_WORDS = ("спасибо", "благодарю", "спс", "благодарочка")
HOW_ARE_YOU = ("как дела", "как ты", "как настроение", "как жизнь", "как сам", "как сама")
BYE_WORDS = ("пока", "до свидания", "прощай", "до связи", "доброй ночи", "спокойной ночи")

VOLUME_UP = ("громче", "прибавь звук", "погромче", "сделай громче", "увеличь звук")
VOLUME_DOWN = ("тише", "потише", "сделай тише", "убавь звук", "уменьши звук")
MUTE_WORDS = ("выключи звук", "без звука", "мьют", "заглуши звук")
UNMUTE_WORDS = ("включи звук", "верни звук", "расмьють", "сними мьют")

SCREENSHOT_WORDS = ("скриншот", "скрин", "снимок экрана", "сделай снимок")

UNIT_SECONDS: dict[str, float] = {
    "секунд": 1.0,
    "сек": 1.0,
    "минут": 60.0,
    "мин": 60.0,
    "час": 3600.0,
    "ч": 3600.0,
}

WORD_NUMBERS: dict[str, float] = {
    "ноль": 0,
    "один": 1,
    "одну": 1,
    "одна": 1,
    "два": 2,
    "две": 2,
    "пару": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "одиннадцать": 11,
    "двенадцать": 12,
    "пятнадцать": 15,
    "двадцать": 20,
    "тридцать": 30,
    "сорок": 40,
    "пятьдесят": 50,
    "шестьдесят": 60,
}

_WS = re.compile(r"\s+")
_TRIM = " .,!?…:;-\"'«»()—"
_WORD_RE = re.compile(r"[а-яa-z0-9:.\-]+")


# --------------------------------------------------------------------------- #
# data model
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Intent:
    """One recognized command. ``args`` is always a plain dict."""

    name: str
    args: dict[str, Any] = field(default_factory=dict)
    raw: str = ""
    confidence: float = 1.0


# --------------------------------------------------------------------------- #
# normalization / wake word
# --------------------------------------------------------------------------- #
def normalize(text: str) -> str:
    """Lowercase, unify ``ё``, collapse whitespace and trim punctuation."""
    out = (text or "").lower().replace("ё", "е")
    out = _WS.sub(" ", out).strip()
    return out.strip(_TRIM)


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text)


def _has_word(text: str, words: Iterable[str]) -> bool:
    known = set(_words(text))
    return any(word in known for word in words)


def _hits(text: str, phrases: Iterable[str]) -> bool:
    return any(phrase in text for phrase in phrases)


def strip_wake(text: str, wake_words: Iterable[str]) -> tuple[str, bool]:
    """Remove a leading wake word (``Дипсик, ...``).

    Returns ``(rest, woke)``.  Matching is prefix-based and boundary-aware, so
    "дипсик" matches "Дипсик, открой блокнот" but "диплом" never triggers it.
    """
    norm = normalize(text)
    for wake in sorted(wake_words or (), key=len, reverse=True):
        token = normalize(wake)
        if not token:
            continue
        if norm == token:
            return "", True
        if norm.startswith(token):
            tail = norm[len(token):]
            if tail[:1] in " ,.!?:;-—":
                return tail.lstrip(" ,.!?:;-—"), True
    return norm, False


# --------------------------------------------------------------------------- #
# public entry point
# --------------------------------------------------------------------------- #
def parse(text: str, now: datetime | None = None) -> Intent:
    """Recognize one intent in a normalized, wake-word-free phrase."""
    raw = (text or "").strip()
    norm = normalize(raw)
    if not norm:
        return Intent("empty", raw=raw)

    if _has_word(norm, STOP_WORDS):
        return Intent("stop", raw=raw)
    if _has_word(norm, CANCEL_WORDS) and len(_words(norm)) <= 4:
        return Intent("cancel", raw=raw)

    if _hits(norm, TIME_QUERIES):
        return Intent("time", raw=raw)

    what = _match_system_info(norm)
    if what:
        return Intent("system_info", {"what": what}, raw=raw)

    reminder = _parse_reminder(norm, now or datetime.now())
    if reminder is not None:
        return Intent("reminder", reminder, raw=raw)

    if _looks_like_search(norm):
        return Intent("web_search", {"query": _search_query(norm)}, raw=raw)

    # volume before open_app: "включи звук" must not be read as "открой программу"
    direction = _parse_volume(norm)
    if direction:
        return Intent("volume", {"direction": direction}, raw=raw)

    if _hits(norm, SCREENSHOT_WORDS):
        return Intent("screenshot", raw=raw)

    opened = _parse_open(norm)
    if opened is not None:
        return opened

    kind = _parse_smalltalk(norm)
    if kind:
        return Intent("smalltalk", {"kind": kind}, raw=raw)

    return Intent("chat", {"text": raw}, raw=raw, confidence=0.35)


# --------------------------------------------------------------------------- #
# matchers
# --------------------------------------------------------------------------- #
def _match_system_info(norm: str) -> str | None:
    for phrases, kind in SYSTEM_INFO:
        if _hits(norm, phrases):
            return kind
    return None


def _looks_like_search(norm: str) -> bool:
    first = _words(norm)[:1]
    if first and first[0] in SEARCH_PREFIXES:
        return True
    return _hits(norm, SEARCH_MARKERS)


def _search_query(norm: str) -> str:
    query = norm
    for prefix in sorted(SEARCH_PREFIXES, key=len, reverse=True):
        query = re.sub(rf"(?<![а-яa-z]){re.escape(prefix)}(?![а-яa-z])", " ", query, count=1)
    query = re.sub(r"(?<![а-яa-z])(в интернете|в сети|мне|пожалуйста|сейчас|прямо сейчас)(?![а-яa-z])", " ", query)
    query = _WS.sub(" ", query).strip(_TRIM)
    return query or "погода сегодня"


def _parse_open(norm: str) -> Intent | None:
    words = _words(norm)
    if not words:
        return None
    if words[0] in OPEN_VERBS:
        rest = norm
    elif len(words) > 1 and words[1] in OPEN_VERBS:
        rest = norm
    else:
        return None

    for verb in sorted(OPEN_VERBS, key=len, reverse=True):
        rest = re.sub(rf"(?<![а-яa-z]){verb}(?![а-яa-z])", " ", rest, count=1)
    rest = _WS.sub(" ", rest).strip(_TRIM)
    if not rest:
        return Intent("open_app", {"app": None, "spoken": ""}, confidence=0.5)

    for alias in sorted(URL_ALIASES, key=len, reverse=True):
        if re.search(rf"(?<![а-яa-z]){re.escape(alias)}(?![а-яa-z])", rest):
            return Intent("open_url", {"url": URL_ALIASES[alias], "spoken": alias})

    for alias in sorted(APP_ALIASES, key=len, reverse=True):
        if re.search(rf"(?<![а-яa-z]){re.escape(alias)}(?![а-яa-z])", rest):
            return Intent("open_app", {"app": APP_ALIASES[alias], "spoken": alias})

    return Intent("open_app", {"app": None, "spoken": rest}, confidence=0.6)


def _parse_volume(norm: str) -> str | None:
    if _hits(norm, MUTE_WORDS):
        return "mute"
    if _hits(norm, UNMUTE_WORDS):
        return "unmute"
    if _hits(norm, VOLUME_UP):
        return "up"
    if _hits(norm, VOLUME_DOWN):
        return "down"
    return None


def _parse_smalltalk(norm: str) -> str | None:
    if _has_word(norm, GREET_WORDS) or _hits(norm, GREET_WORDS):
        return "greet"
    if _has_word(norm, THANKS_WORDS):
        return "thanks"
    if _hits(norm, HOW_ARE_YOU):
        return "how_are_you"
    if _has_word(norm, BYE_WORDS) and len(_words(norm)) <= 3:
        return "bye"
    if len(_words(norm)) <= 2:
        if _has_word(norm, CONFIRM_WORDS):
            return "yes"
        if _has_word(norm, DENY_WORDS):
            return "no"
    return None


# --------------------------------------------------------------------------- #
# reminders
# --------------------------------------------------------------------------- #
def _parse_reminder(norm: str, now: datetime) -> dict[str, Any] | None:
    if not _hits(norm, ("напомн", "напоминание")):
        return None

    delay, span = _extract_delay(norm, now)
    text = norm
    if span is not None:
        text = text[: span[0]] + " " + text[span[1]:]
    text = re.sub(
        r"(?<![а-яa-z])(напомни|напомните|напомнить|напоминание|мне|пожалуйста|"
        r"и|что|чтобы|поставь|создай|через|в)(?![а-яa-z])",
        " ",
        text,
    )
    text = _WS.sub(" ", text).strip(_TRIM + " ")
    return {"delay_seconds": delay, "text": text, "spoken": norm}


def _extract_delay(norm: str, now: datetime) -> tuple[float | None, tuple[int, int] | None]:
    """Find a time expression; return ``(seconds_from_now, (start, end))``."""
    # «через полчаса», «через полтора часа»
    m = re.search(r"через\s+(полчаса|полчасика|полтора\s+часа)", norm)
    if m:
        if m.group(1).startswith("полчас") or m.group(1).startswith("полчаси"):
            return 1800.0, m.span()
        return 1.5 * 3600.0, m.span()

    # «через 10 минут», «через два часа», «через 5 сек»
    m = re.search(
        r"через\s+(?P<num>\d+|[а-я]+)\s*(?P<unit>секунд\w*|сек|минут\w*|мин|час\w*|ч)(?![а-я])",
        norm,
    )
    if m:
        num = _to_number(m.group("num"))
        unit = _unit_seconds(m.group("unit"))
        if num is not None and unit:
            return num * unit, m.span()

    # «через час» (без числа)
    m = re.search(r"через\s+(час|часик)(?![а-я])", norm)
    if m:
        return 3600.0, m.span()

    # «завтра в 9», «в 18:30»
    m = re.search(r"(завтра\s+в|в)\s+(\d{1,2})(?:[:.](\d{2}))?(?![0-9])", norm)
    if m:
        hour = int(m.group(2))
        minute = int(m.group(3) or 0)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if m.group(1).startswith("завтра") or target <= now:
                target += timedelta(days=1)
            return (target - now).total_seconds(), m.span()

    return None, None


def _to_number(token: str) -> float | None:
    token = token.strip()
    if token.isdigit():
        return float(token)
    return WORD_NUMBERS.get(token)


def _unit_seconds(unit: str) -> float | None:
    for key, seconds in UNIT_SECONDS.items():
        if unit.startswith(key):
            return seconds
    return None
