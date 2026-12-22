"""Мия 3.1: текстовый конструктор — римские цифры, морзе, транслит, статистика.

Всё считается локально, без сети.  Публичный API:

    TextKitError, handle
    to_roman, from_roman
    to_morse, from_morse
    transliterate
    text_stats, letter_stats, format_stats, format_letter_stats

``handle(text, *, now=None, cfg=None) -> str | None`` получает исходную фразу
с пунктуацией и регистром (после снятия обращения) и возвращает готовый
короткий русский ответ или ``None``, если фраза не относится к этим умениям.
``handle`` никогда не бросает исключений наружу и не пишет текст в логи.

Правила:
* Римские цифры — классическая запись 1..3999; ``from_roman`` принимает
  только каноническую запись (регистр не важен).
* Азбука Морзе — русские и латинские буквы, цифры.  Буквы разделяются
  пробелом, слова — ``" / "``.  Неподдерживаемые символы (пунктуация, эмодзи,
  буквы других алфавитов) при кодировании пропускаются; если поддерживаемых
  символов нет вовсе — ``TextKitError``.  При декодировании допустимы точки,
  тире (в т.ч. «−», «–», «—»), разделители ``/`` или ``|`` и любые пробелы.
  Результат — нижний регистр.  Если код неоднозначен (например, ``...`` —
  это и латинская ``s``, и русская ``с``), язык выбирается эвристикой по
  словарю и биграммам; можно задать явно ``from_morse(code, lang="ru")``
  или ``lang="en"``.
* Транслитерация сохраняет регистр (включая слова капсом) и все не-русские
  символы; «ъ» и «ь» не дают букв.
* Статистика считает слова как последовательности букв/цифр (дефис и
  апостроф внутри слова не разрывают слово), предложения — по группам
  ``. ! ? …`` (точка между цифрами не считается концом предложения).
  Скорость чтения — 180 слов/мин, речи — 120 слов/мин (2 слова/с).
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

__all__ = [
    "TextKitError",
    "handle",
    "to_roman",
    "from_roman",
    "MORSE_RU",
    "MORSE_LATIN",
    "MORSE_DIGITS",
    "to_morse",
    "from_morse",
    "TRANSLIT_MAP",
    "transliterate",
    "TextStats",
    "LetterStats",
    "text_stats",
    "letter_stats",
    "format_stats",
    "format_letter_stats",
    "READING_WPM",
    "SPEAKING_WPM",
]

READING_WPM = 180.0
SPEAKING_WPM = 120.0


class TextKitError(ValueError):
    """Понятная пользователю ошибка текстового конструктора."""


# ===========================================================================
# 1. Римские цифры
# ===========================================================================

_ROMAN_THOUSANDS = ("", "M", "MM", "MMM")
_ROMAN_HUNDREDS = ("", "C", "CC", "CCC", "CD", "D", "DC", "DCC", "DCCC", "CM")
_ROMAN_TENS = ("", "X", "XX", "XXX", "XL", "L", "LX", "LXX", "LXXX", "XC")
_ROMAN_ONES = ("", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX")
_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
_ROMAN_CHARS = frozenset("IVXLCDM")


def to_roman(n: int) -> str:
    """Перевести целое число 1..3999 в классическую римскую запись."""
    if isinstance(n, bool) or not isinstance(n, int):
        raise TextKitError("Римскими цифрами можно записать только целое число от 1 до 3999.")
    if not 1 <= n <= 3999:
        raise TextKitError(f"Число {n} нельзя записать римскими цифрами: допустимо от 1 до 3999.")
    return (
        _ROMAN_THOUSANDS[n // 1000]
        + _ROMAN_HUNDREDS[(n // 100) % 10]
        + _ROMAN_TENS[(n // 10) % 10]
        + _ROMAN_ONES[n % 10]
    )


def from_roman(s: str) -> int:
    """Перевести каноническую римскую запись в число (регистр не важен)."""
    if not isinstance(s, str):
        raise TextKitError("Римское число должно быть строкой.")
    raw = s.strip().upper()
    if not raw:
        raise TextKitError("Пустая строка — не римское число.")
    if any(ch not in _ROMAN_CHARS for ch in raw):
        shown = raw if len(raw) <= 24 else raw[:24] + "…"
        raise TextKitError(
            f"«{shown}» — не римское число: используйте латинские буквы I, V, X, L, C, D, M."
        )
    total = 0
    for i, ch in enumerate(raw):
        value = _ROMAN_VALUES[ch]
        if i + 1 < len(raw) and _ROMAN_VALUES[raw[i + 1]] > value:
            total -= value
        else:
            total += value
    if not 1 <= total <= 3999 or to_roman(total) != raw:
        shown = raw if len(raw) <= 24 else raw[:24] + "…"
        raise TextKitError(
            f"«{shown}» — не каноническая запись римского числа "
            f"(например, 4 пишется как IV, а не IIII; допустимо от I до MMMCMXCIX)."
        )
    return total


# ===========================================================================
# 2. Азбука Морзе
# ===========================================================================

MORSE_RU: dict[str, str] = {
    "а": ".-", "б": "-...", "в": ".--", "г": "--.", "д": "-..", "е": ".", "ё": ".",
    "ж": "...-", "з": "--..", "и": "..", "й": ".---", "к": "-.-", "л": ".-..", "м": "--",
    "н": "-.", "о": "---", "п": ".--.", "р": ".-.", "с": "...", "т": "-", "у": "..-",
    "ф": "..-.", "х": "....", "ц": "-.-.", "ч": "---.", "ш": "----", "щ": "--.-",
    "ъ": "--.--", "ы": "-.--", "ь": "-..-", "э": "..-..", "ю": "..--", "я": ".-.-",
}

MORSE_LATIN: dict[str, str] = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.", "G": "--.",
    "H": "....", "I": "..", "J": ".---", "K": "-.-", "L": ".-..", "M": "--", "N": "-.",
    "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.", "S": "...", "T": "-", "U": "..-",
    "V": "...-", "W": ".--", "X": "-..-", "Y": "-.--", "Z": "--..",
}

MORSE_DIGITS: dict[str, str] = {
    "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-",
    "5": ".....", "6": "-....", "7": "--...", "8": "---..", "9": "----.",
}

_MORSE_DASHES = frozenset({"-", "−", "–", "—"})


def to_morse(text: str) -> str:
    """Закодировать русский/латинский текст и цифры в азбуку Морзе."""
    if not isinstance(text, str):
        raise TextKitError("Текст для азбуки Морзе должен быть строкой.")
    words: list[str] = []
    current: list[str] = []
    for ch in text:
        if ch.isspace():
            if current:
                words.append(" ".join(current))
                current = []
            continue
        lower = ch.lower()
        if lower in MORSE_RU:
            current.append(MORSE_RU[lower])
        elif ch.upper() in MORSE_LATIN and ch.isalpha() and ch.isascii():
            current.append(MORSE_LATIN[ch.upper()])
        elif ch in MORSE_DIGITS:
            current.append(MORSE_DIGITS[ch])
        # else: неподдерживаемый символ (пунктуация, эмодзи и т.п.) — пропускаем
    if current:
        words.append(" ".join(current))
    if not words:
        raise TextKitError("В этом тексте нет букв или цифр для перевода в азбуку Морзе.")
    return " / ".join(words)


# Небольшие словари и биграммы только для выбора языка при декодировании.
_RU_WORDS = frozenset("""
привет мир пока здравствуй здравствуйте доброе добрый утро день вечер ночь
как дела дело хорошо плохо спасибо пожалуйста извини прости да нет это этот эта эти
я ты мы вы он она оно они меня тебя нас вас его её их мой моя моё мои твой ваш наш
люблю тебя меня свет солнце луна звезда небо вода хлеб дом кот кошка пёс пес собака
мама папа брат сестра друг друзья семья россия москва столица питер минск щука
молоко масло чай кофе сахар соль суп каша яблоко груша банан апельсин
книга школа работа время час минута секунда год месяц неделя сегодня завтра вчера
утром днём вечером ночью деньга деньги рубль рублей цена скидка процент
тест проверка сообщение текст слово слова буква цифра число вопрос ответ
морзе морзянка код шифр тайна секрет помощь помогите sos хелп
один одна два две три четыре пять шесть семь восемь девять десять сто тысяча
и в на с к у о по за из от до не но а или что где когда почему зачем кто
будет было есть был была были можно нужно надо очень много мало ещё уже
россия русский русская русские язык речь голос звук песня музыка
любовь счастье радость надежда вера сила воля ум сердце душа жизнь
еж елка еще её
""".split())

_EN_WORDS = frozenset("""
hello world sos help test mia good morning evening night day love peace cat dog home
house water bread sun moon star book school work time hour minute year code morse text
word words please thanks thank you yes no and or the a an is are am i we they he she it
to of in on at for from with my your friend friends russia moscow peter london
one two three four five six seven eight nine zero ten ok okay hi hey bye goodbye
welcome secret message decode encode red blue green black white big small fast slow
open close start stop go come here there now today tomorrow yesterday
what where when why who how this that these those have has had do does did can will
just very more much little good bad new old first last next back up down out over
man woman boy girl child people family mother father brother sister
apple banana orange milk tea coffee sugar salt soup porridge
""".split())

_RU_BIGRAMS = frozenset("""
ст но то на ен ов ни ра во ко ро по ос ор го пр ал ли ре от та ер те не ка ел ет ие
ва ты ла ле ть ин ом ан од им ил де ят ся ого его ать ить ой ый ий ая яя ое ее ые
ую юю ешь ер ол ло мо ма ам ми ит ви ив ве ак ки ик ок ск ку ук га аг ог жи иж зн
зо за аз аж жу уж ша аш ше еш ши иш чу уч ча ач ща ащ ца ац цы ых их ья ье ью
эн эф фе фу фы юл лю юб бя ба аб бе об су уд да ад до дн ня яс сн сл рн рт рс
рд рк рб рв рг рм рп рф рх рц рч рш рщ вз вс вн вл вп вр вт вк вб вг вд вж вм
вф вх вц вч вш вщ зв зб зд зл зм зр зу гд гл гр гн гм гв дв дл дм др дч дш дю
жд жн жр жм жг кл кр кн кв км кт кс кш кч лб лг лд лж лк лм лн лч лш ль мб мг
мд мж мк мл мн мр мс мт мч мш нб нв нг нд нж нз нк нл нм нр нс нт нч нш нщ
пк пл пм пн пс пт пф пч пш рб рв рг рд рж рз рк рл рм рн рп рс рт рф рх рц рч
рш рщ сб св сг сд сж ск сл см сн сп ср сс сф сх сц сч сш сщ тв тг тд тк тл тм
тн тр тс тф тх тц тч тш тщ фр фт хл хм хн хр хв цв цк чк чн чл чм чт шк шл
шм шн шр шт ще щи
""".split())

_EN_BIGRAMS = frozenset("""
th he in er an re nd on en at ou ed ha to or it is hi es ng st ar te se me as wa ne
al ld lo ll el la le ri ie ve co de ra ro li ch ea ce io oo ee ss tt ff rr nn pp cc
mm gg dd bb kk ea ow ou oi oy ai ay au aw ew ow ur ir er ar or
wo wor orl rld wo or ld rl
he el ll lo
so os
te es st
pl le ea as se
th ha an nk ks
go oo od
mo or rn ni in ng
he el lp p
co od de
me es ss sa ag ge
tr ru ut th
fr ri ie en nd
""".split())


def _morse_decode_maps() -> tuple[dict[str, str], dict[str, str]]:
    latin: dict[str, str] = {}
    for letter, code in MORSE_LATIN.items():
        latin[code] = letter.lower()
    for digit, code in MORSE_DIGITS.items():
        latin[code] = digit
    russian: dict[str, str] = {}
    for letter, code in MORSE_RU.items():
        russian.setdefault(code, letter)  # «.» -> «е» (ё не перетирает е)
    for digit, code in MORSE_DIGITS.items():
        russian[code] = digit
    return latin, russian


_MORSE_LATIN_REV, _MORSE_RU_REV = _morse_decode_maps()


def _score_word(word: str, lexicon: frozenset[str], bigrams: frozenset[str]) -> float:
    alpha = "".join(ch for ch in word if ch.isalpha())
    if not alpha:
        return 0.0
    score = 10.0 if (word in lexicon or alpha in lexicon) else 0.0
    pairs = len(alpha) - 1
    if pairs > 0:
        hits = sum(1 for i in range(pairs) if alpha[i:i + 2] in bigrams)
        score += hits - 0.5 * (pairs - hits)
    return score


def _choose_language_for_word(latin_word: str, russian_word: str) -> str:
    if latin_word == russian_word:
        return "latin"
    latin_score = _score_word(latin_word, _EN_WORDS, _EN_BIGRAMS)
    russian_score = _score_word(russian_word, _RU_WORDS, _RU_BIGRAMS)
    return "russian" if russian_score > latin_score else "latin"


def _normalize_morse_lang(lang: Any) -> str | None:
    if lang is None:
        return None
    if not isinstance(lang, str):
        raise TextKitError("Язык для расшифровки Морзе должен быть строкой: «ru» или «en».")
    value = lang.strip().lower()
    if value in ("", "auto", "авто"):
        return None
    if value in ("ru", "rus", "russian", "рус", "русский", "кириллица"):
        return "russian"
    if value in ("en", "eng", "english", "lat", "latin", "англ", "английский", "латиница"):
        return "latin"
    raise TextKitError(f"Неизвестный язык для расшифровки Морзе: «{lang}». Используйте «ru» или «en».")


def from_morse(text: str, *, lang: str | None = None) -> str:
    """Расшифровать код Морзе в текст в нижнем регистре.

    Разделители слов — ``/`` или ``|``; буквы разделяются одним или
    несколькими пробелами/переводами строк.  ``lang``: ``"ru"``/``"en"``
    или ``None`` (авто по словарю и биграммам).
    """
    if not isinstance(text, str):
        raise TextKitError("Код Морзе должен быть строкой.")
    forced = _normalize_morse_lang(lang)
    words: list[list[str]] = []
    current_word: list[str] = []
    current_code: list[str] = []

    def finish_code() -> None:
        if current_code:
            current_word.append("".join(current_code))
            current_code.clear()

    for ch in text:
        if ch.isspace():
            finish_code()
        elif ch in "/|":
            finish_code()
            if current_word:
                words.append(list(current_word))
                current_word.clear()
        elif ch == ".":
            current_code.append(".")
        elif ch in _MORSE_DASHES:
            current_code.append("-")
        else:
            raise TextKitError(
                "В коде Морзе допустимы только точки, тире, пробелы и разделители «/» или «|»."
            )
    finish_code()
    if current_word:
        words.append(current_word)
    if not words:
        raise TextKitError("Пустой код Морзе: нечего расшифровывать.")

    out_words: list[str] = []
    for codes in words:
        latin_chars: list[str] = []
        russian_chars: list[str] = []
        latin_ok = True
        russian_ok = True
        for code in codes:
            if code in _MORSE_LATIN_REV:
                latin_chars.append(_MORSE_LATIN_REV[code])
            else:
                latin_ok = False
            if code in _MORSE_RU_REV:
                russian_chars.append(_MORSE_RU_REV[code])
            else:
                russian_ok = False
            if code not in _MORSE_LATIN_REV and code not in _MORSE_RU_REV:
                raise TextKitError(
                    f"Неизвестный код Морзе: «{code}». Проверьте точки и тире."
                )
        if forced == "russian" and not russian_ok or forced == "latin" and not latin_ok:
            raise TextKitError("В коде есть символы, которых нет в выбранной азбуке Морзе.")
        if forced == "russian":
            out_words.append("".join(russian_chars))
        elif forced == "latin":
            out_words.append("".join(latin_chars))
        elif not latin_ok:
            out_words.append("".join(russian_chars))
        elif not russian_ok:
            out_words.append("".join(latin_chars))
        else:
            latin_word = "".join(latin_chars)
            russian_word = "".join(russian_chars)
            if _choose_language_for_word(latin_word, russian_word) == "russian":
                out_words.append(russian_word)
            else:
                out_words.append(latin_word)
    return " ".join(out_words)


# ===========================================================================
# 3. Транслитерация
# ===========================================================================

TRANSLIT_MAP: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

_RU_WORD_RUN_RE = re.compile(r"[А-Яа-яЁё]+")


def _transliterate_word(word: str) -> str:
    if len(word) > 1 and word.isupper():
        return "".join(TRANSLIT_MAP[ch.lower()].upper() for ch in word)
    parts: list[str] = []
    for ch in word:
        base = TRANSLIT_MAP[ch.lower()]
        if not base:
            continue
        if ch.isupper():
            parts.append(base[0].upper() + base[1:])
        else:
            parts.append(base)
    return "".join(parts)


def transliterate(text: str) -> str:
    """Транслитерировать русский текст латиницей, сохраняя регистр и прочее."""
    if not isinstance(text, str):
        raise TextKitError("Текст для транслитерации должен быть строкой.")
    return _RU_WORD_RUN_RE.sub(lambda m: _transliterate_word(m.group(0)), text)


# ===========================================================================
# 4. Статистика текста
# ===========================================================================

class TextStats(dict):
    """dict с полями статистики; поля доступны и как ключи, и как атрибуты."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class LetterStats(dict):
    """dict с полями letters/vowels/consonants (ключи и атрибуты)."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


_WORD_RE = re.compile(r"(?:\d+(?:[.,]\d+)+|[^\W_]+(?:[-'’][^\W_]+)*)", re.UNICODE)
_VOWELS = frozenset("аеёиоуыэюяaeiouy")


def _count_sentences(text: str) -> int:
    count = 0
    i = 0
    n = len(text)
    tail_has_content = False
    while i < n:
        ch = text[i]
        if ch in ".!?…":
            if (
                ch == "."
                and i > 0
                and i + 1 < n
                and text[i - 1].isdigit()
                and text[i + 1].isdigit()
            ):
                tail_has_content = True
                i += 1
                continue
            j = i
            while j < n and text[j] in ".!?…":
                j += 1
            while j < n and text[j] in "»\"')]}":
                j += 1
            count += 1
            tail_has_content = False
            i = j
            continue
        if not ch.isspace() and ch not in "»\"')]}":
            tail_has_content = True
        i += 1
    if tail_has_content:
        count += 1
    return count


def text_stats(text: str) -> TextStats:
    """Посчитать слова, символы, буквы, предложения и время чтения/речи."""
    if not isinstance(text, str):
        raise TextKitError("Текст для статистики должен быть строкой.")
    clean = text.strip()
    if not clean:
        raise TextKitError("Пустой текст — нечего считать.")
    words = len(_WORD_RE.findall(clean))
    chars_with_spaces = len(clean)
    chars_no_spaces = sum(1 for ch in clean if not ch.isspace())
    letters = sum(1 for ch in clean if ch.isalpha())
    sentences = _count_sentences(clean)
    reading_seconds = round(words * 60.0 / READING_WPM, 1)
    speaking_seconds = round(words * 60.0 / SPEAKING_WPM, 1)
    return TextStats(
        chars_with_spaces=chars_with_spaces,
        chars_no_spaces=chars_no_spaces,
        letters=letters,
        words=words,
        sentences=sentences,
        reading_seconds=reading_seconds,
        speaking_seconds=speaking_seconds,
    )


def letter_stats(text: str) -> LetterStats:
    """Посчитать буквы, гласные и согласные (ъ/ь — буквы, но не гласные/согласные)."""
    if not isinstance(text, str):
        raise TextKitError("Текст для подсчёта букв должен быть строкой.")
    if not text.strip():
        raise TextKitError("Пустой текст — нечего считать.")
    letters = vowels = consonants = 0
    for ch in text:
        if not ch.isalpha():
            continue
        low = ch.lower()
        letters += 1
        if low in _VOWELS:
            vowels += 1
        elif low in ("ъ", "ь"):
            continue
        else:
            consonants += 1
    return LetterStats(letters=letters, vowels=vowels, consonants=consonants)


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def format_stats(stats: dict) -> str:
    """Компактная строка статистики текста."""
    words = int(stats["words"])
    speaking = float(stats["speaking_seconds"])
    seconds = int(round(speaking))
    if words > 0 and seconds < 1:
        seconds = 1
    return (
        f"Слов: {words}, символов: {stats['chars_with_spaces']} "
        f"(без пробелов: {stats['chars_no_spaces']}), предложений: {stats['sentences']}. "
        f"Примерно {seconds} {_plural(seconds, 'секунду', 'секунды', 'секунд')} вслух."
    )


def format_letter_stats(text: str, stats: dict | None = None, *, word: bool = True) -> str:
    """Строка «В слове «...» N букв, V гласных и C согласных.»"""
    if stats is None:
        stats = letter_stats(text)
    letters = int(stats["letters"])
    vowels = int(stats["vowels"])
    consonants = int(stats["consonants"])
    if word:
        return (
            f"В слове «{text}» {letters} {_plural(letters, 'буква', 'буквы', 'букв')}, "
            f"{vowels} {_plural(vowels, 'гласная', 'гласные', 'гласных')} и "
            f"{consonants} {_plural(consonants, 'согласная', 'согласные', 'согласных')}."
        )
    return (
        f"В тексте «{text}» {letters} {_plural(letters, 'буква', 'буквы', 'букв')}: "
        f"{vowels} {_plural(vowels, 'гласная', 'гласные', 'гласных')} и "
        f"{consonants} {_plural(consonants, 'согласная', 'согласные', 'согласных')}."
    )


# ===========================================================================
# handle: разбор живых фраз
# ===========================================================================

_FLAGS = re.IGNORECASE | re.DOTALL
_QUOTE_PAIRS = {"«": "»", '"': '"', "“": "”", "„": "“", "'": "'", "`": "`"}


def _strip_outer_quotes(text: str) -> str:
    value = text.strip()
    if len(value) >= 2 and value[0] in _QUOTE_PAIRS and value[-1] == _QUOTE_PAIRS[value[0]]:
        return value[1:-1].strip()
    return value


def _clean_text_payload(raw: str) -> str:
    """Текст для транслита/статистики: обрезаем края и внешние кавычки."""
    return _strip_outer_quotes(raw.strip())


def _clean_word_payload(raw: str) -> str:
    value = _clean_text_payload(raw)
    value = re.sub(r"[?!.]+$", "", value).strip()
    return _strip_outer_quotes(value)


def _clean_code_payload(raw: str) -> str:
    """Код Морзе: сохраняем точки/тире/слэши, снимаем только края и «?!/». """
    value = _strip_outer_quotes(raw.strip())
    value = re.sub(r"[?!]+$", "", value).strip()
    return value


_ROMAN_FROM_PATTERNS = (
    r"^(?:переведи|переведите|перевести)\s+(?:римское\s+)?(?:число\s+)?(?P<v>\S+)\s+в\s+арабск(?:ие|ую|их|ой)?(?:\s+(?:цифры|цифрах|числа|число|запись|систему|системе))?\s*[?!.]*$",
    r"^(?:переведи|переведите|перевести)\s+(?P<v>\S+)\s+из\s+римск(?:ой|их)\s*(?:записи|системы|цифр)?\s+в\s+арабск(?:ие|ую|их|ой)?(?:\s+(?:цифры|числа|запись))?\s*[?!.]*$",
    r"^(?:переведи|переведите|перевести)\s+римск(?:ое|ую|ой|ие)\s+(?:число|запись|цифры)?\s*(?P<v>\S+)\s+в\s+арабск(?:ие|ую|их|ой)?(?:\s+(?:цифры|числа|запись))?\s*[?!.]*$",
    r"^расшифруй(?:те)?\s+римск(?:ое|ую|ие|ой)\s+(?:(?:число|запись|цифры)\s+)?(?P<v>\S+)\s*[?!.]*$",
    r"^расшифруй(?:те)?\s+(?:(?:число|запись)\s+)?(?P<v>[IVXLCDMivxlcdm]+)\s*[?!.]*$",
    r"^какое\s+(?:это\s+)?число\s+(?:у|в|соответствует|получается\s+из)\s+(?:римск(?:ого|ой|ому|ом)\s*(?:числа|числу|записи)?\s+)?(?P<v>\S+)\s*[?!.]*$",
    r"^(?P<v>[IVXLCDMivxlcdm]+)\s+в\s+арабск(?:ие|ую|их|ой)?(?:\s+(?:цифры|цифрах|числа|число))?\s*[?!.]*$",
    r"^(?P<v>[IVXLCDMivxlcdm]+)\s+арабскими(?:\s+цифрами)?\s*[?!.]*$",
    r"^сколько\s+(?:будет\s+)?(?P<v>[IVXLCDMivxlcdm]+)\s+в\s+арабск(?:ие|ую|их|ой)?(?:\s+(?:цифры|цифрах|числа|число))?\s*[?!.]*$",
)

_ROMAN_TO_PATTERNS = (
    r"^(?:переведи|переведите|перевести|преобразуй|преобразуйте|запиши|запишите|напиши|напишите|вырази|выразите|представь|представьте)\s+(?:число\s+)?(?P<v>.+?)\s+в\s+римск(?:ие|ую|их|ой)?(?:\s+(?:цифры|цифрах|цифрами|систему|системе|запись|записи|числа|число|виде))?\s*[?!.]*$",
    r"^(?:напиши|напишите|запиши|запишите|переведи|переведите|перевести|представь|представьте|вырази|выразите)\s+римскими(?:\s+цифрами|\s+числами)?\s*[:—–]?\s*(?P<v>.+?)\s*[?!.]*$",
    r"^(?:как\s+(?:будет|записать|написать|пишется|записывается)|запиши|напиши)\s+(?:число\s+)?(?P<v>.+?)\s+римскими(?:\s+цифрами)?\s*[?!.]*$",
    r"^римскими(?:\s+цифрами)?\s*[:—–]?\s*(?P<v>.+?)\s*[?!.]*$",
    r"^(?:число\s+)?(?P<v>\S+)\s+римскими(?:\s+цифрами)?\s*[?!.]*$",
)

_NUM_INT_RE = re.compile(r"^[+-]?\d+$")


def _roman_from_arabic_answer(payload: str) -> str:
    token = _strip_outer_quotes(payload.strip())
    token = re.sub(r"[?!.]+$", "", token).strip()
    if not _NUM_INT_RE.fullmatch(token):
        shown = token if len(token) <= 40 else token[:40] + "…"
        return (
            f"«{shown}» — не целое число. Римскими цифрами записывают целые числа от 1 до 3999."
        )
    number = int(token)
    try:
        roman = to_roman(number)
    except TextKitError as exc:
        return str(exc)
    return f"{number} римскими цифрами — {roman}."


def _roman_to_arabic_answer(payload: str) -> str:
    token = _strip_outer_quotes(payload.strip())
    token = re.sub(r"[?!.]+$", "", token).strip()
    try:
        number = from_roman(token)
    except TextKitError as exc:
        return str(exc)
    return f"{token.upper()} — это {number}."


def _handle_roman(raw: str) -> str | None:
    for pattern in _ROMAN_FROM_PATTERNS:
        match = re.match(pattern, raw, _FLAGS)
        if match:
            return _roman_to_arabic_answer(match.group("v"))
    for pattern in _ROMAN_TO_PATTERNS:
        match = re.match(pattern, raw, _FLAGS)
        if match:
            return _roman_from_arabic_answer(match.group("v"))
    return None


# --- Морзе ---

_MORSE_DECODE_PATTERNS = (
    r"^(?:переведи|переведите|перевести)\s+(?:сообщение\s+|текст\s+|код\s+)?(?:с|из|со)\s+(?:азбуки\s+)?морзе(?:\s*[:—–]\s*|\s+)(?P<code>.+?)\s*$",
    r"^(?:переведи|переведите|перевести)\s+(?:морзе\s+|морзянку\s+)?(?P<code>[.\-−–—/|\s]+?)\s+(?:в\s+(?:текст|буквы|слова|обычный\s+текст)|на\s+(?:русский|английский|латиницу))\s*[?!.]*$",
    r"^(?:расшифруй|расшифруйте|декодируй|декодируйте|разгадай|разгадайте)\s+(?:сообщение\s+|текст\s+|код\s+)?(?:морзе|морзянку|азбуку\s+морзе|код\s+морзе|с\s+морзе|из\s+морзе)(?:\s*[:—–]\s*|\s+)(?P<code>.+?)\s*$",
    r"^(?:расшифруй|расшифруйте|декодируй|декодируйте|разгадай|разгадайте)\s+(?P<code>[.\-−–—/|\s]+?)\s*[?!]*$",
    r"^(?:что\s+означает|что\s+зашифровано|что\s+здесь\s+написано)\s+(?:морзе\s+)?(?P<code>[.\-−–—/|\s]+?)\s*[?!]*$",
    r"^(?:морзе|морзянка|азбука\s+морзе)(?:\s*[:—–]\s*|\s+)(?P<code>[.\-−–—/|\s]+?)\s*[?!]*$",
)

_MORSE_ENCODE_PATTERNS = (
    r"^(?:закодируй|закодируйте|зашифруй|зашифруйте|переведи|переведите|перевести|запиши|запишите|напиши|напишите)\s+(?P<text>.+?)\s+(?:в|на)\s+(?:азбуку\s+морзе|азбуке\s+морзе|морзе|морзянку|код\s+морзе|язык\s+морзе)\s*[?!.]*$",
    r"^(?:закодируй|закодируйте|зашифруй|зашифруйте|переведи|переведите|перевести|запиши|запишите|напиши|напишите)\s+(?:морзянкой|морзе|азбукой\s+морзе|кодом\s+морзе)(?:\s*[:—–]\s*|\s+)(?P<text>.+?)\s*$",
    r"^(?:закодируй|закодируйте|зашифруй|зашифруйте|переведи|переведите|перевести|запиши|запишите|напиши|напишите)\s+(?:в|на)\s+(?:азбуку\s+морзе|морзе|морзянку|код\s+морзе)(?:\s*[:—–]\s*|\s+)(?P<text>.+?)\s*$",
    r"^как\s+(?:будет|записать|написать|пишется)\s+(?P<text>.+?)\s+(?:на\s+морзе|по-морзянке|азбукой\s+морзе|морзянкой|в\s+азбуке\s+морзе)\s*[?!.]*$",
    r"^(?:морзе|морзянка|азбука\s+морзе)(?:\s*[:—–]\s*|\s+)(?P<text>.+?)\s*$",
)


def _handle_morse(raw: str) -> str | None:
    for pattern in _MORSE_DECODE_PATTERNS:
        match = re.match(pattern, raw, _FLAGS)
        if match:
            code = _clean_code_payload(match.group("code"))
            try:
                decoded = from_morse(code)
            except TextKitError as exc:
                return str(exc)
            shown = " ".join(code.split())
            return f"«{shown}» по-морзянке — это {decoded}."
    for pattern in _MORSE_ENCODE_PATTERNS:
        match = re.match(pattern, raw, _FLAGS)
        if match:
            text = _clean_text_payload(match.group("text"))
            display = re.sub(r"[.!?]+$", "", text).strip() or text
            try:
                code = to_morse(text)
            except TextKitError as exc:
                return str(exc)
            return f"«{display}» по-морзянке: {code}"
    return None


# --- Транслитерация ---

_TRANSLIT_PATTERNS = (
    r"^транслит(?:ерация|ерировать|ерируй(?:те)?|ер|ом)?(?:\s*[:—–]\s*|\s+|$)(?P<text>.*)$",
    r"^(?:напиши|напишите|запиши|запишите|выведи|выведите|покажи|покажите)\s+(?:это\s+|текст\s+|слово\s+|фразу\s+)?(?:латиницей|по-латински|латинскими\s+буквами|транслитом)\b[\s:—–,]*(?P<text>.*)$",
    r"^(?:переведи|переведите|перевести)\s+(?:текст\s+|слово\s+|фразу\s+)?(?P<text>.+?)\s+(?:в|на)\s+(?:латиницу|латинский\s+алфавит|латинские\s+буквы|транслит)\s*[?!.]*$",
    r"^(?:переведи|переведите|перевести)\s+(?:в|на)\s+(?:латиницу|латинский\s+алфавит|латинские\s+буквы|транслит)(?:\s*[:—–]\s*|\s+)(?P<text>.+?)\s*$",
    r"^как\s+(?:(?:будет|пишется|записывается|звучит)\s+)?(?:по-латински|латиницей|на\s+латинице|на\s+латинском)\s*(?:(?:будет|пишется)\s+)?(?P<text>.*)$",
    r"^(?:переведи|переведите|перевести|напиши|напишите|запиши|запишите)\s+(?:по-латински|латиницей|транслитом)\b[\s:—–,]*(?P<text>.*)$",
)


def _handle_translit(raw: str) -> str | None:
    for pattern in _TRANSLIT_PATTERNS:
        match = re.match(pattern, raw, _FLAGS)
        if match:
            payload = _clean_text_payload(match.group("text"))
            payload = re.sub(r"[?!.]+$", "", payload).strip()
            if not payload:
                return "Напишите, что транслитерировать, например: «транслит Привет, Мия»."
            result = transliterate(payload)
            if not re.search(r"[А-Яа-яЁё]", payload):
                return f"{payload} → {result} (русских букв нет — текст оставлен как есть)."
            return f"{payload} → {result}"
    return None


# --- Статистика ---

_WORDS_FULL_PATTERNS = (
    r"^(?:сколько\s+слов|посчитай(?:те)?\s+слова?|подсчитай(?:те)?\s+слова?|сколько\s+всего\s+слов)\s+в\s+(?:этом\s+|данном\s+|моём\s+|моем\s+)?(?:тексте|предложении|фразе|сообщении|абзаце|записи|письме|стихотворении)\b(?:\s*[:—–]\s*|\s+|$)(?P<text>.*)$",
    r"^(?:сколько\s+(?:символов|знаков)|посчитай(?:те)?\s+(?:символы|знаки))\s+в\s+(?:этом\s+|данном\s+|моём\s+|моем\s+)?(?:тексте|предложении|фразе|сообщении|абзаце|записи|письме|стихотворении)\b(?:\s*[:—–]\s*|\s+|$)(?P<text>.*)$",
    r"^сколько\s+предложений\s+в\s+(?:этом\s+|данном\s+|моём\s+|моем\s+)?(?:тексте|фразе|сообщении|абзаце|записи|письме)\b(?:\s*[:—–]\s*|\s+|$)(?P<text>.*)$",
    r"^статистика\s+(?:текста|фразы|предложения|сообщения|записи)\b(?:\s*[:—–]\s*|\s+|$)(?P<text>.*)$",
    r"^(?:посчитай(?:те)?|подсчитай(?:те)?|покажи(?:те)?|проверь(?:те)?)\s+статистику(?:\s+текста)?\b(?:\s*[:—–]\s*|\s+|$)(?P<text>.*)$",
    r"^анализ\s+текста\b(?:\s*[:—–]\s*|\s+|$)(?P<text>.*)$",
)

_LETTERS_WORD_PATTERN = (
    r"^(?:сколько\s+(?:букв|гласных|согласных)(?:\s+букв)?|посчитай(?:те)?\s+(?:буквы|гласные|согласные)|подсчитай(?:те)?\s+(?:буквы|гласные|согласные))\s+в\s+слове\b(?:\s*[:—–]\s*|\s+|$)(?P<text>.*)$"
)
_LETTERS_TEXT_PATTERN = (
    r"^(?:сколько\s+(?:букв|гласных|согласных)(?:\s+букв)?|посчитай(?:те)?\s+(?:буквы|гласные|согласные)|подсчитай(?:те)?\s+(?:буквы|гласные|согласные))\s+в\s+(?:этом\s+|данном\s+)?(?:тексте|предложении|фразе|сообщении|абзаце|записи|письме|стихотворении)\b(?:\s*[:—–]\s*|\s+|$)(?P<text>.*)$"
)

_EMPTY_STATS_MESSAGE = "Пустой текст — нечего считать. Напишите текст после команды."


def _handle_stats(raw: str) -> str | None:
    for pattern in _WORDS_FULL_PATTERNS:
        match = re.match(pattern, raw, _FLAGS)
        if match:
            payload = _clean_text_payload(match.group("text"))
            if not payload:
                return _EMPTY_STATS_MESSAGE
            try:
                return format_stats(text_stats(payload))
            except TextKitError as exc:
                return str(exc)
    match = re.match(_LETTERS_WORD_PATTERN, raw, _FLAGS)
    if match:
        payload = _clean_word_payload(match.group("text"))
        if not payload:
            return "Напишите слово после команды, например: «сколько букв в слове молоко»."
        try:
            return format_letter_stats(payload, letter_stats(payload), word=True)
        except TextKitError as exc:
            return str(exc)
    match = re.match(_LETTERS_TEXT_PATTERN, raw, _FLAGS)
    if match:
        payload = _clean_text_payload(match.group("text"))
        if not payload:
            return _EMPTY_STATS_MESSAGE
        try:
            return format_letter_stats(payload, letter_stats(payload), word=False)
        except TextKitError as exc:
            return str(exc)
    return None


def _dispatch(raw: str) -> str | None:
    for handler in (_handle_roman, _handle_morse, _handle_translit, _handle_stats):
        result = handler(raw)
        if result is not None:
            return result
    return None


def handle(text: str, *, now: datetime | None = None, cfg: Any = None) -> str | None:
    """Обработать фразу для одной из четырёх текстовых команд.

    ``text`` — исходная фраза с пунктуацией и регистром.  Возвращает готовый
    ответ или ``None``, если фраза не наша.  Никогда не бросает исключений
    наружу и не логирует пользовательский текст.
    """
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    try:
        return _dispatch(raw)
    except TextKitError as exc:
        return str(exc)
    except Exception:  # noqa: BLE001 — handle не должен ронять вызывающий код
        return None
