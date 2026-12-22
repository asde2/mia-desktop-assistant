"""Мия 3.7: подготовка текста для Silero.

Silero молча пропускает цифры и латиницу, поэтому числа, время, даты, деньги,
проценты и английские слова заранее записываются русскими словами.
"""
from __future__ import annotations

import re

_ONES_M = ("", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_ONES_F = ("", "одна", "две") + _ONES_M[3:]
_TEENS = ("десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
          "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать")
_TENS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят",
         "семьдесят", "восемьдесят", "девяносто")
_HUNDREDS = ("", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот",
             "семьсот", "восемьсот", "девятьсот")
_SCALES = (
    (10 ** 9, ("миллиард", "миллиарда", "миллиардов"), False),
    (10 ** 6, ("миллион", "миллиона", "миллионов"), False),
    (10 ** 3, ("тысяча", "тысячи", "тысяч"), True),
)
_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
           "августа", "сентября", "октября", "ноября", "декабря")
_DAYS = ("", "первое", "второе", "третье", "четвёртое", "пятое", "шестое", "седьмое",
         "восьмое", "девятое", "десятое", "одиннадцатое", "двенадцатое", "тринадцатое",
         "четырнадцатое", "пятнадцатое", "шестнадцатое", "семнадцатое", "восемнадцатое",
         "девятнадцатое", "двадцатое", "двадцать первое", "двадцать второе",
         "двадцать третье", "двадцать четвёртое", "двадцать пятое", "двадцать шестое",
         "двадцать седьмое", "двадцать восьмое", "двадцать девятое", "тридцатое",
         "тридцать первое")
# единица -> (формы, женский род)
_UNITS: dict[str, tuple[tuple[str, str, str], bool]] = {
    "%": (("процент", "процента", "процентов"), False),
    "₽": (("рубль", "рубля", "рублей"), False),
    "руб.": (("рубль", "рубля", "рублей"), False),
    "руб": (("рубль", "рубля", "рублей"), False),
    "$": (("доллар", "доллара", "долларов"), False),
    "€": (("евро", "евро", "евро"), False),
    "°c": (("градус", "градуса", "градусов"), False),
    "°": (("градус", "градуса", "градусов"), False),
    "км/ч": (("километр в час", "километра в час", "километров в час"), False),
    "м/с": (("метр в секунду", "метра в секунду", "метров в секунду"), False),
    "км": (("километр", "километра", "километров"), False),
    "кг": (("килограмм", "килограмма", "килограммов"), False),
    "см": (("сантиметр", "сантиметра", "сантиметров"), False),
    "мм": (("миллиметр", "миллиметра", "миллиметров"), False),
    "гб": (("гигабайт", "гигабайта", "гигабайт"), False),
    "мб": (("мегабайт", "мегабайта", "мегабайт"), False),
    "тб": (("терабайт", "терабайта", "терабайт"), False),
    "gb": (("гигабайт", "гигабайта", "гигабайт"), False),
    "mb": (("мегабайт", "мегабайта", "мегабайт"), False),
    "мин.": (("минута", "минуты", "минут"), True),
    "мин": (("минута", "минуты", "минут"), True),
}
_FEMININE_NEXT = ("минут", "секунд", "тысяч", "недел", "задач", "замет", "строк",
                  "страниц", "книг", "штук", "верси", "ошиб", "вкладк", "пап")

_WORDS = {
    "deepseek": "дипсик", "telegram": "телеграм", "discord": "дискорд", "windows": "виндоус",
    "chrome": "хром", "google": "гугл", "youtube": "ютуб", "python": "пайтон",
    "whatsapp": "вотсап", "claude": "клод", "word": "ворд", "excel": "эксель",
    "powerpoint": "пауэрпоинт", "steam": "стим", "code": "код", "visual": "вижуал",
    "studio": "студио", "github": "гитхаб", "wi-fi": "вайфай", "wifi": "вайфай",
    "bluetooth": "блютуз", "online": "онлайн", "offline": "офлайн", "ok": "окей",
    "okay": "окей", "email": "имейл", "chatgpt": "чат джипити", "openai": "опен эй ай",
    "davinci": "давинчи", "resolve": "резолв", "android": "андроид", "iphone": "айфон",
    "apple": "эпл", "microsoft": "майкрософт", "edge": "эдж", "firefox": "файрфокс",
    "java": "джава", "javascript": "джаваскрипт", "linux": "линукс", "pdf": "пэ дэ эф",
    "usb": "ю эс би", "powershell": "пауэршелл", "silero": "силеро", "piper": "пайпер",
}
_LETTERS = dict(zip(
    "abcdefghijklmnopqrstuvwxyz",
    ("эй", "би", "си", "ди", "и", "эф", "джи", "эйч", "ай", "джей", "кей", "эл", "эм",
     "эн", "оу", "пи", "кью", "ар", "эс", "ти", "ю", "ви", "дабл ю", "икс", "уай", "зет"),
))
_DIGRAPHS = (("sch", "ш"), ("tch", "ч"), ("sh", "ш"), ("ch", "ч"), ("th", "т"), ("ph", "ф"),
             ("ck", "к"), ("oo", "у"), ("ee", "и"), ("ea", "и"), ("ou", "ау"), ("ay", "эй"),
             ("ai", "эй"), ("qu", "кв"), ("wh", "в"), ("kh", "х"), ("zh", "ж"), ("ts", "ц"))
_SINGLE = dict(zip("abcdefghijklmnopqrstuvwxyz",
                   "а б к д е ф г х и дж к л м н о п к р с т у в в кс и з".split()))


def plural(count: int, forms: tuple[str, str, str]) -> str:
    n = abs(int(count)) % 100
    if 11 <= n <= 14:
        return forms[2]
    n %= 10
    return forms[0] if n == 1 else forms[1] if 2 <= n <= 4 else forms[2]


def _under_1000(n: int, feminine: bool) -> list[str]:
    out = [_HUNDREDS[n // 100]]
    n %= 100
    if 10 <= n < 20:
        out.append(_TEENS[n - 10])
    else:
        out += [_TENS[n // 10], (_ONES_F if feminine else _ONES_M)[n % 10]]
    return [word for word in out if word]


def number_words(value: int, feminine: bool = False) -> str:
    n = int(value)
    if n == 0:
        return "ноль"
    out = ["минус"] if n < 0 else []
    n = abs(n)
    if n >= 10 ** 12:
        return " ".join(out + [number_words(int(d)) for d in str(n)])
    for scale, forms, fem in _SCALES:
        count, n = divmod(n, scale)
        if count:
            if not (count == 1 and scale == 1000):
                out += _under_1000(count, fem)
            out.append(plural(count, forms))
    return " ".join(out + _under_1000(n, feminine))


def _decimal_words(whole: str, frac: str) -> str:
    frac = frac.rstrip("0")
    if not frac:
        return number_words(int(whole))
    if len(frac) > 3:
        return f"{number_words(int(whole))} и " + " ".join(number_words(int(d)) for d in frac)
    names = {1: ("десятая", "десятых", "десятых"), 2: ("сотая", "сотых", "сотых"),
             3: ("тысячная", "тысячных", "тысячных")}[len(frac)]
    w = int(whole)
    whole_name = plural(w, ("целая", "целых", "целых"))
    return (f"{number_words(w, True)} {whole_name} "
            f"{number_words(int(frac), True)} {plural(int(frac), names)}")


def _time(match: re.Match[str]) -> str:
    hour, minute = int(match.group(1)), int(match.group(2))
    if minute == 0:
        return f"{number_words(hour)} {plural(hour, ('час', 'часа', 'часов'))}"
    lead = "ноль " if minute < 10 else ""
    return f"{number_words(hour)} {lead}{number_words(minute)}"


def _date(match: re.Match[str]) -> str:
    day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return match.group(0)
    # Год опускаем: «двадцать второе декабря» звучит естественнее, чем полная дата.
    del year
    return f"{_DAYS[day]} {_MONTHS[month - 1]}"


def _latin(match: re.Match[str]) -> str:
    word = match.group(0)
    low = word.lower()
    if low in _WORDS:
        return _WORDS[low]
    if len(word) == 1 or (word.isupper() and len(word) <= 5):
        return " ".join(_LETTERS.get(ch, "") for ch in low).strip()
    out, i = "", 0
    if len(low) > 3 and low.endswith("e") and low[-2] not in "aeiou":
        low = low[:-1]
    while i < len(low):
        for source, target in _DIGRAPHS:
            if low.startswith(source, i):
                out += target
                i += len(source)
                break
        else:
            out += _SINGLE.get(low[i], "")
            i += 1
    return out


_UNIT_ALT = "|".join(sorted((re.escape(u) for u in _UNITS), key=len, reverse=True))
_NUM = r"(?<![\w.,])([-−]?)(\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,](\d+))?"
_UNIT_RE = re.compile(_NUM + rf"\s?({_UNIT_ALT})(?![a-zа-яё])", re.IGNORECASE)
_PREFIX_MONEY = re.compile(r"([$€₽])\s?(\d+(?:[.,]\d+)?)")
_PLAIN_RE = re.compile(_NUM + r"(?=(\s+[а-яё]+)?)", re.IGNORECASE)
_ABBR = (
    (re.compile(r"\bт\.\s?е\.", re.I), "то есть"), (re.compile(r"\bт\.\s?к\.", re.I), "так как"),
    (re.compile(r"\bи т\.\s?д\.", re.I), "и так далее."), (re.compile(r"\bи т\.\s?п\.", re.I), "и тому подобное."),
    (re.compile(r"\bи др\.", re.I), "и другие."), (re.compile(r"\bнапр\.", re.I), "например"),
    (re.compile(r"№\s?"), "номер "), (re.compile(r"\s&\s"), " и "),
)


def _int(text: str) -> int:
    return int(re.sub(r"\D", "", text) or 0)


def _with_unit(match: re.Match[str]) -> str:
    sign, whole, frac, unit = match.groups()
    forms, feminine = _UNITS[unit.lower()]
    minus = "минус " if sign else ""
    if frac and frac.strip("0"):
        return f"{minus}{_decimal_words(str(_int(whole)), frac)} {forms[1]}"
    n = _int(whole)
    return f"{minus}{number_words(n, feminine)} {plural(n, forms)}"


def _plain(match: re.Match[str]) -> str:
    sign, whole, frac, following = match.groups()
    minus = "минус " if sign else ""
    digits = re.sub(r"\D", "", whole)
    if frac:
        return minus + _decimal_words(str(int(digits)), frac)
    if len(digits) > 1 and digits.startswith("0") or len(digits) > 12:
        return minus + " ".join(number_words(int(d)) for d in digits)
    feminine = bool(following) and following.strip().lower().startswith(_FEMININE_NEXT)
    return minus + number_words(int(digits), feminine)


def normalize(text: str) -> str:
    """Текст, который Silero прочитает полностью."""
    text = str(text or "")
    # Иероглифы и пиньинь с тонами рядом с русской записью вслух не нужны.
    text = re.sub(r"[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]+", " ", text)
    text = re.sub(r"[A-Za-z']*[\u00c0-\u024f\u1e00-\u1eff][A-Za-z'\u00c0-\u024f\u1e00-\u1eff]*", " ", text)
    for pattern, replacement in _ABBR:
        text = pattern.sub(replacement, text)
    text = re.sub(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b", _date, text)
    text = re.sub(r"\d+(?:\.\d+){2,}", lambda m: m.group(0).replace(".", " "), text)  # версии, IP
    text = re.sub(r"(?<=[A-Za-z])-(?=\d)", " ", text)  # GPT-5
    text = re.sub(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)", _time, text)
    text = _PREFIX_MONEY.sub(r"\2\1", text)
    text = re.sub(r"(?<=\d)\s?[–—-]\s?(?=\d)", " — ", text)
    text = _UNIT_RE.sub(_with_unit, text)
    text = _PLAIN_RE.sub(_plain, text)
    # «v5», «3.7.1»: всё, что осталось цифрами, — по группам.
    text = re.sub(r"\d+", lambda m: f" {number_words(int(m.group(0)[:12]))} ", text)
    text = re.sub(r"[A-Za-z]+(?:-[A-Za-z]+)*",
                  lambda m: _latin(m) if m.group(0).lower() in _WORDS
                  else re.sub(r"[A-Za-z]+", _latin, m.group(0)), text)
    text = text.replace("+", " плюс ").replace("=", " равно ").replace("/", " ")
    text = re.sub(r"[^а-яёА-ЯЁ .,!?…:;—–\-]", " ", text)
    text = re.sub(r"\s+([.,!?…:;])", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


__all__ = ["normalize", "number_words", "plural"]
