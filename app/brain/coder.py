"""Мия 3.2: кодеры и генераторы — раскладка, Base64/URL, хеши, UUID, парольные фразы.

Всё офлайн, только стандартная библиотека:

* **Раскладка клавиатуры** — :func:`layout_switch` (``en-ru`` / ``ru-en`` /
  ``auto``) по стандартной карте ЙЦУКЕН ↔ QWERTY, с буквами ё/Ё, регистром и
  пунктуацией: «ghbdtn» → «привет», «руддщ» → «hello».
* **Base64 и URL** — :func:`b64_encode`, :func:`b64_decode` (UTF-8, терпимо к
  пробелам и отсутствию padding), :func:`url_encode`, :func:`url_decode`.
* **Хеши** — :func:`hash_text` для sha256 / sha1 / md5 / sha512, hex digest.
* **UUID и парольные фразы** — :func:`generate_uuids` (UUID4, можно несколько)
  и :func:`generate_passphrase` из собственного списка слов (≥128 коротких
  русских и английских слов; 3..12 слов; разделитель «-» или пробел).

Живые фразы разбирает :func:`handle`: «переведи раскладку ghbdtn», «исправь
раскладку руддщ», «закодируй в base64 привет», «декодируй base64 …»,
«url-кодируй привет мир», «url-декодируй …», «посчитай sha256 от текста
привет», «md5 привет», «sha256: привет», «сгенерируй uuid», «создай 3 uuid»,
«сгенерируй парольную фразу из 5 слов». Исходный текст не логируется.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import random
import re
import urllib.parse
import uuid as _uuid
from typing import Any

log = logging.getLogger("coder")

__all__ = [
    "CoderError",
    "WORDLIST",
    "layout_switch",
    "convert_layout",
    "en_to_ru",
    "ru_to_en",
    "b64_encode",
    "b64_decode",
    "url_encode",
    "url_decode",
    "hash_text",
    "resolve_hash_algo",
    "generate_uuids",
    "generate_uuid",
    "generate_passphrase",
    "handle",
]


class CoderError(ValueError):
    """Понятная ошибка кодирования/генерации; текст — по-русски."""


# ------------------------------------------------------------------ раскладка
# Стандартная карта ЙЦУКЕН ↔ QWERTY по физическим клавишам:
# буквы, скобки/знаки препинания, ё/Ё и «сдвинутые» символы цифрового ряда.
_LAYOUT_SOURCE = (
    "qwertyuiop[]asdfghjkl;'zxcvbnm,./`"
    "QWERTYUIOP{}ASDFGHJKL:\"ZXCVBNM<>?~"
)
_LAYOUT_TARGET = (
    "йцукенгшщзхъфывапролджэячсмитьбю.ё"
    "ЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ,Ё"
)
_LAYOUT_EXTRA = {"@": '"', "#": "№", "$": ";", "^": ":", "&": "?", "|": "/"}
_EN_TO_RU_MAP: dict[str, str] = dict(zip(_LAYOUT_SOURCE, _LAYOUT_TARGET))
_EN_TO_RU_MAP.update(_LAYOUT_EXTRA)
_RU_TO_EN_MAP: dict[str, str] = {value: key for key, value in _EN_TO_RU_MAP.items()}
if len(_RU_TO_EN_MAP) != len(_EN_TO_RU_MAP):  # pragma: no cover — защита от опечатки в карте
    raise RuntimeError("карта раскладки не биективна")
_TO_RU = str.maketrans(_EN_TO_RU_MAP)
_TO_EN = str.maketrans(_RU_TO_EN_MAP)


def _normalize_direction(direction: Any, text: str) -> str:
    key = str(direction or "auto").strip().casefold().replace("_", "-").replace(" ", "-")
    if key in ("auto", "авто", ""):
        latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
        cyrillic = sum(1 for ch in text if "а" <= ch.casefold() <= "я" or ch.casefold() == "ё")
        if cyrillic > latin:
            return "ru-en"
        return "en-ru"
    if key in ("en-ru", "enru", "to-ru", "ru", "рус", "русскую", "на-русскую"):
        return "en-ru"
    if key in ("ru-en", "ruen", "to-en", "en", "англ", "английскую", "на-английскую"):
        return "ru-en"
    raise CoderError("Направление раскладки — «en-ru» или «ru-en».")


def layout_switch(text: str, direction: str = "auto") -> str:
    """Перевести текст из раскладки в раскладку, сохраняя регистр и пунктуацию.

    ``direction``: ``'en-ru'`` (латиница, набранная в EN, → кириллица),
    ``'ru-en'`` (обратно) или ``'auto'`` — по преобладающей письменности.
    Цифры и символы, не входящие в стандартную карту, остаются как есть.
    """
    if not isinstance(text, str):
        raise CoderError("Текст для перевода раскладки должен быть строкой.")
    mode = _normalize_direction(direction, text)
    return text.translate(_TO_RU if mode == "en-ru" else _TO_EN)


def en_to_ru(text: str) -> str:
    """Английская раскладка → русская: ``ghbdtn → привет``."""
    return layout_switch(text, "en-ru")


def ru_to_en(text: str) -> str:
    """Русская раскладка → английская: ``руддщ → hello``."""
    return layout_switch(text, "ru-en")


convert_layout = layout_switch  # понятный синоним


# ------------------------------------------------------------------ Base64 и URL
def b64_encode(text: str) -> str:
    """Закодировать текст UTF-8 в Base64 (ASCII-строка)."""
    if not isinstance(text, str):
        raise CoderError("Текст для Base64 должен быть строкой.")
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def b64_decode(text: str) -> str:
    """Декодировать Base64 в текст UTF-8.

    Терпимо к пробелам/переносам, отсутствующему padding и URL-safe алфавиту
    (``-`` и ``_``). Битый Base64 или не-UTF-8 внутри → :class:`CoderError`.
    """
    if not isinstance(text, str):
        raise CoderError("Base64 для декодирования должен быть строкой.")
    cleaned = re.sub(r"\s+", "", text)
    if not cleaned:
        return ""
    cleaned = cleaned.replace("-", "+").replace("_", "/")
    cleaned = cleaned.rstrip("=")
    if len(cleaned) % 4 == 1:
        raise CoderError("Это не похоже на корректный Base64: неверная длина.")
    cleaned += "=" * (-len(cleaned) % 4)
    try:
        raw = base64.b64decode(cleaned.encode("ascii"), validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        raise CoderError("Это не похоже на корректный Base64.") from None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise CoderError("Base64 декодирован, но внутри не текст UTF-8.") from None


def url_encode(text: str) -> str:
    """Percent-encode (RFC 3986): ``привет мир`` → ``%D0…%20…``."""
    if not isinstance(text, str):
        raise CoderError("Текст для URL-кодирования должен быть строкой.")
    return urllib.parse.quote(text, safe="")


def url_decode(text: str) -> str:
    """Раскодировать percent-encoding. Некорректные ``%``-коды → :class:`CoderError`."""
    if not isinstance(text, str):
        raise CoderError("Строка для URL-декодирования должна быть строкой.")
    if re.search(r"%(?![0-9A-Fa-f]{2})", text):
        raise CoderError("Это не похоже на URL-кодирование: после «%» должны идти две шестнадцатеричные цифры.")
    try:
        return urllib.parse.unquote(text, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        raise CoderError("Не получилось декодировать URL-строку: внутри битые байты UTF-8.") from None


# ------------------------------------------------------------------ хеши
_HASH_ALGOS = {"sha256": "sha256", "sha2": "sha256", "sha1": "sha1", "md5": "md5", "sha512": "sha512"}


def resolve_hash_algo(algo: str) -> str:
    """Привести название алгоритма к каноническому: sha256 / sha1 / md5 / sha512."""
    compact = re.sub(r"[\s_-]+", "", str(algo or "").strip().casefold())
    canonical = _HASH_ALGOS.get(compact)
    if canonical is None:
        raise CoderError("Поддерживаю хеши sha256, sha1, md5 и sha512.")
    return canonical


def hash_text(text: str, algo: str = "sha256") -> str:
    """Hex-дайджест текста (UTF-8). Пустой/пробельный текст → :class:`CoderError`."""
    if not isinstance(text, str):
        raise CoderError("Текст для хеша должен быть строкой.")
    canonical = resolve_hash_algo(algo)
    if not text.strip():
        raise CoderError("Нечего хешировать: текст пустой.")
    digest = hashlib.new(canonical)
    digest.update(text.encode("utf-8"))
    return digest.hexdigest()


# ------------------------------------------------------------------ UUID и парольные фразы
_WORDS_RAW = """
кот лес река море гора ветер снег дождь гроза солнце луна звезда небо облако роса иней
туман заря огонь искра волна берег остров поле луг сад тропа мост дом окно дверь крыша
стена печь стол стул кресло лампа свеча книга письмо ручка тетрадь карта компас ключ
замок часы кружка чайник ложка вилка тарелка сахар хлеб сыр суп каша яблоко груша слива
вишня орех ягода липа дуб клен сосна роза ромашка мята трава лист цвет утро вечер день
ночь лето зима весна осень друг гость сосед город улица площадь парк музей театр кино
сказка песня танец музыка скрипка флейта барабан кисть краска холст карандаш блокнот
рюкзак лыжи коньки мяч сани корабль лодка парус якорь маяк порт поезд трамвай билет
вокзал перрон
apple berry bread bright brook cloud coral cream dawn dream earth ember field flame flint
flower forest fresh frost garden glass grain grape grass green harbor heart honey island
jelly jewel lantern lemon light mango maple meadow melon mint moon moss night north ocean
olive orange pearl pepper pine plant plum pond rain river robin rose salt shadow shell
silver sky smile snow song spark spring star stone storm sugar summer sun sweet tiger
toast train tree valley water wheat wind winter wolf wood yellow zebra anchor arrow badge
basket beacon bridge candle canyon castle cedar cherry circle clever clover copper cotton
crystal daisy dolphin gentle ginger
"""
WORDLIST: tuple[str, ...] = tuple(
    dict.fromkeys(word for word in (raw.strip().casefold() for raw in _WORDS_RAW.split()) if word.isalpha())
)

_RNG = random.Random()  # для handle; тесты могут подменить seed или передать rng в чистые функции


def _rng_or_default(rng: random.Random | None) -> random.Random:
    return rng if rng is not None else _RNG


def generate_uuids(count: int = 1, rng: random.Random | None = None) -> list[str]:
    """Сгенерировать ``count`` (1..20, зажимается) UUID версии 4.

    Случайность — из ``rng.getrandbits(128)`` (для тестов можно передать
    ``random.Random(seed)``); версия и вариант по RFC 4122 выставляются
    автоматически.
    """
    try:
        number = int(count)
    except (TypeError, ValueError):
        number = 1
    number = max(1, min(20, number))
    source = _rng_or_default(rng)
    return [str(_uuid.UUID(int=source.getrandbits(128), version=4)) for _ in range(number)]


def generate_uuid(rng: random.Random | None = None) -> str:
    """Один UUID4."""
    return generate_uuids(1, rng)[0]


def generate_passphrase(
    words: int = 5,
    separator: str = "-",
    rng: random.Random | None = None,
) -> tuple[str, int]:
    """Парольная фраза из ``words`` (3..12, зажимается) слов словаря ``WORDLIST``.

    Возвращает ``(фраза, сколько_слов)``. Слова выбираются без повторов
    (``rng.sample``), разделитель — «-» или пробел.
    """
    try:
        number = int(words)
    except (TypeError, ValueError):
        number = 5
    number = max(3, min(12, number))
    if separator not in ("-", " "):
        raise CoderError("Разделитель парольной фразы — дефис или пробел.")
    source = _rng_or_default(rng)
    chosen = source.sample(WORDLIST, number)
    return separator.join(chosen), number


# ------------------------------------------------------------------ разбор фраз
_WAKE_RE = re.compile(r"^\s*(?:мия|миа|кити|мия[-\s]тян|дипсик)\s*[!,:]?\s+", re.IGNORECASE)
_POLITE_RE = re.compile(r"(?:^|\s)(?:пожалуйста|пожалуй|плиз|пж)(?=\s|$)", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")


def _clean_raw(text: str) -> str:
    value = _WAKE_RE.sub("", text.strip())
    value = _POLITE_RE.sub(" ", value)
    return _WS_RE.sub(" ", value).strip()


def _tidy_argument(arg: str) -> str:
    """Убрать служебные слова по краям аргумента, сохранив полезный текст."""
    value = arg.strip()
    value = re.sub(r"^(?:(?:это|текст|строку|строки|в|во|из|с|со)\b\s*)+", "", value, flags=re.IGNORECASE).strip()
    value = re.sub(r"(?:\s+(?:в|во|из|с|со))+$", "", value, flags=re.IGNORECASE).strip()
    value = value.strip("«»\"'").strip()
    value = re.sub(r"^[:\-—–=]+\s*", "", value).strip()
    return value


# --- раскладка
def _handle_layout(raw: str) -> str | None:
    s = _clean_raw(raw)
    low = s.casefold().replace("ё", "е")
    if "раскладк" not in low:
        return None
    direction = "auto"
    if re.search(r"(?:на|в)\s+русск|с\s+англ|из\s+англ|en[\s-]?ru|с\s+латин|с\s+английск", low):
        direction = "en-ru"
    elif re.search(r"(?:на|в)\s+англ|с\s+русск|из\s+русск|ru[\s-]?en|на\s+латин|с\s+кирилл", low):
        direction = "ru-en"
    arg = re.sub(
        r"^(?:переведи|перевести|переведите|исправь|исправить|поправь|поправить|смени|сменить|"
        r"поменяй|набери|набрать|напечатай|напечатать|напиши|написать|введи|ввести|convert|fix|type)\s+",
        "",
        s.strip(),
        flags=re.IGNORECASE,
    ).strip()
    arg = re.sub(r"(?i)(?:из|со|с)\s+(?:английской|русской|латинской|кириллической|en|ru)\s+раскладк\w*", " ", arg)
    arg = re.sub(r"(?i)(?:в|на)\s+(?:русскую|английскую|латинскую|кириллическую|en|ru)\s+раскладк\w*", " ", arg)
    arg = re.sub(r"(?i)(?:из|со|с)\s+(?:русск\w*|английск\w*|латинск\w*|кириллическ\w*|en|ru)\b", " ", arg)
    arg = re.sub(r"(?i)(?:в|на)\s+(?:русск\w*|английск\w*|латинск\w*|кириллическ\w*|en|ru)\b", " ", arg)
    arg = re.sub(r"(?i)(?:неправильной|неверной|не той|другой)\s+раскладк\w*", " ", arg)
    arg = re.sub(r"(?i)раскладк\w*", " ", arg)
    arg = re.sub(r"(?i)^\s*(?:en[\s-]?ru|ru[\s-]?en)\s+", " ", arg)
    arg = _WS_RE.sub(" ", arg).strip().strip("«»\"'").strip()
    arg = re.sub(r"^[:\-—–]+\s*", "", arg).strip()
    arg = re.sub(r"\s*[:\-—–]+$", "", arg).strip()
    if not arg:
        return "Что перевести? Например: «переведи раскладку ghbdtn» или «исправь раскладку руддщ»."
    if not re.search(r"[A-Za-zА-Яа-яЁё]", arg):
        return "В этом тексте нет букв — раскладку переводить нечего."
    converted = layout_switch(arg, direction)
    return f"Вот что получается: {converted}"


# --- base64
_B64_CUE_RE = re.compile(r"(?i)(?:base\s*64|бейс\s*64|бэйс\s*64)")
_B64_DECODE_RE = re.compile(r"(?i)(?:^|\s)(?:декодир\w*|расшифр\w*|раскодир\w*|decode\w*)(?=\s|$)")
_B64_ENCODE_RE = re.compile(r"(?i)(?:^|\s)(?:закодир\w*|кодир\w*|зашифр\w*|encode\w*)(?=\s|$)")


def _handle_base64(raw: str) -> str | None:
    s = _clean_raw(raw)
    if not _B64_CUE_RE.search(s):
        return None
    m_dec = _B64_DECODE_RE.search(s)
    m_enc = _B64_ENCODE_RE.search(s)
    if m_dec is not None and (m_enc is None or m_dec.start() < m_enc.start()):
        mode, match = "decode", m_dec
    elif m_enc is not None:
        mode, match = "encode", m_enc
    else:
        return None
    arg = s[: match.start()] + " " + s[match.end():]
    arg = _B64_CUE_RE.sub(" ", arg)
    arg = _tidy_argument(arg)
    if mode == "decode":
        arg = arg.rstrip("?!. ").strip()
    if not arg:
        if mode == "encode":
            return "Что закодировать? Например: «закодируй в base64 привет»."
        return "Что декодировать? Например: «декодируй base64 0L/RgNC40LLQtdGC»."
    if mode == "encode":
        return f"Base64: {b64_encode(arg)}"
    return f"Декодировано: {b64_decode(arg)}"


# --- URL
def _handle_url(raw: str) -> str | None:
    s = _clean_raw(raw)
    low = s.casefold()
    if not any(marker in low for marker in ("url", "урл", "процентн", "percent", "urlencode", "urldecode")):
        return None
    if re.search(r"декодир\w*|раскодир\w*|расшифр\w*|decode\w*", low):
        mode = "decode"
    elif re.search(r"кодир\w*|закодир\w*|encode\w*|зашифр\w*", low):
        mode = "encode"
    else:
        return None
    arg = re.sub(r"(?i)(?:^|\s)(?:url|урл)(?=\s|[-:]|$)", " ", s)
    arg = re.sub(
        r"(?i)(?:url\s*encode\w*|url\s*decode\w*|процентн\w*|percent\w*|закодир\w*|кодир\w*|"
        r"декодир\w*|раскодир\w*|зашифр\w*|расшифр\w*|encode\w*|decode\w*)",
        " ",
        arg,
    )
    arg = _tidy_argument(arg)
    if mode == "decode":
        arg = arg.rstrip("?!. ").strip()
    if not arg:
        if mode == "encode":
            return "Что закодировать? Например: «url-кодируй привет мир»."
        return "Что декодировать? Например: «url-декодируй привет%20мир»."
    if mode == "encode":
        return f"URL-кодировано: {url_encode(arg)}"
    return f"URL-декодировано: {url_decode(arg)}"


# --- хеши
_HASH_ALGO_PATTERN = r"(?:sha[\s_-]?256|sha[\s_-]?512|sha[\s_-]?1|md5)"
_HASH_VERB = r"(?:(?:посчитай|вычисли|рассчитай|найди|сделай|возьми|покажи|дай)\s+)?"
_HASH_PREFIX = rf"^{_HASH_VERB}(?:мне\s+)?(?:хэш|хеш|hash)?\s*(?P<algo>{_HASH_ALGO_PATTERN})"
_HASH_COLON_RE = re.compile(_HASH_PREFIX + r"\s*[:=—–-]\s*(?P<arg>.+)$", re.IGNORECASE)
_HASH_FROM_RE = re.compile(
    _HASH_PREFIX
    + r"\s+(?:от\s+(?:текста\s+|строки\s+|слова\s+)?|для\s+(?:текста\s+)?|текста\s+|строки\s+|слова\s+)(?P<arg>.+)$",
    re.IGNORECASE,
)
_HASH_PLAIN_RE = re.compile(_HASH_PREFIX + r"\s+(?P<arg>.+)$", re.IGNORECASE)
_HASH_ALONE_RE = re.compile(
    rf"^{_HASH_VERB}(?:мне\s+)?(?:хэш\s+|хеш\s+)?(?:{_HASH_ALGO_PATTERN})\s*[:=]?$", re.IGNORECASE
)


def _tidy_hash_arg(arg: str) -> str:
    value = arg.strip()
    value = re.sub(r"^[:\-—–=]+\s*", "", value).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'«»":
        value = value[1:-1]
    return value


def _handle_hash(raw: str) -> str | None:
    s = _clean_raw(raw)
    match = None
    for pattern in (_HASH_COLON_RE, _HASH_FROM_RE, _HASH_PLAIN_RE):
        match = pattern.match(s)
        if match is not None:
            break
    if match is None:
        if _HASH_ALONE_RE.match(s):
            return "Что хешировать? Напиши текст после алгоритма, например: «md5 привет»."
        return None
    arg = _tidy_hash_arg(match.group("arg"))
    if arg.casefold().startswith("это ") or arg.casefold().startswith("это,"):
        return None  # «sha256 — это алгоритм…» — вопрос, а не команда
    if not arg:
        return "Что хешировать? Напиши текст после алгоритма, например: «md5 привет»."
    algo = resolve_hash_algo(match.group("algo"))
    return f"{algo}: {hash_text(arg, algo)}"


# --- UUID
_UUID_WORD_RE = re.compile(r"(?<![а-яa-z])(?:uuid|guid|уид|гуид)(?![а-яa-z])")
_GEN_CUE_RE = re.compile(r"сгенер|созда|сдела|придума|выда|дай\b|нуж[еаны]|нужн|generate|make|получи|хочу")


def _handle_uuid(raw: str) -> str | None:
    low = _clean_raw(raw).casefold().replace("ё", "е")
    if not _UUID_WORD_RE.search(low):
        return None
    if re.search(r"что такое|расскаж|истори|про\s+(?:uuid|guid|уид|гуид)", low):
        return None
    if not (_GEN_CUE_RE.search(low) or re.fullmatch(r"(?:\d+\s+)?(?:uuid|guid|уид|гуид)", low)):
        return None
    count_match = re.search(r"(\d{1,3})", low)
    count = int(count_match.group(1)) if count_match else 1
    actual = max(1, min(20, count))
    values = generate_uuids(actual)
    note = "" if actual == count else "Максимум 20 за раз. "
    if actual == 1:
        return f"{note}UUID: {values[0]}"
    return f"{note}UUID:\n" + "\n".join(values)


# --- парольные фразы
def _handle_passphrase(raw: str) -> str | None:
    low = _clean_raw(raw).casefold().replace("ё", "е")
    pass_like = (
        ("фраз" in low and any(word in low for word in ("парольн", "кодов", "секретн", "пароль", "доступа")))
        or "passphrase" in low
        or "pass phrase" in low
        or (("пароль" in low or "пароля" in low) and "слов" in low)
    )
    if not pass_like:
        return None
    if "слов" not in low and not re.search(r"сгенер|созда|придума|сдела|generate", low):
        return None
    count_match = (
        re.search(r"(\d{1,2})\s*слов", low)
        or re.search(r"(?:из|с)\s+(\d{1,2})(?=\s|$)", low)
        or re.search(r"(\d{1,2})", low)
    )
    raw_count = int(count_match.group(1)) if count_match else 5
    count = max(3, min(12, raw_count))
    separator = " " if ("пробел" in low and "без пробел" not in low) else "-"
    phrase, used = generate_passphrase(count, separator)
    note = ""
    if raw_count < 3:
        note = "Минимум — 3 слова. "
    elif raw_count > 12:
        note = "Максимум — 12 слов. "
    return (
        f"{note}Парольная фраза из {used} слов: {phrase}\n"
        "Она показывается здесь — сохрани её в менеджере паролей."
    )


# ------------------------------------------------------------------ вход
def handle(text: str, *, now=None, cfg=None) -> str | None:
    """Обработать фразу про раскладку, кодирование, хеши, UUID или парольную фразу.

    Возвращает готовый короткий русский ответ или ``None``, если фраза не наша.
    Никогда не бросает исключений; исходный текст не логируется.
    """
    del now, cfg
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        for part in (_handle_layout, _handle_base64, _handle_url, _handle_hash, _handle_uuid, _handle_passphrase):
            reply = part(text)
            if reply is not None:
                return reply
        return None
    except CoderError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 — handle не должен бросать
        log.warning("coder handler failed: %s", type(exc).__name__)
        return None
