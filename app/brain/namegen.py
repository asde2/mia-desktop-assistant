"""Мия 3.2: генератор имён — коты, собаки, проекты, персонажи, ники.

Публичный API:
    NameGenError, CATEGORIES
    generate_names(category, count=5, *, rng=None, exclude=())
    reset_state(seed=None)
    handle(text, *, now=None, cfg=None) -> str | None

Имена собираются локально из небольших банков по разным техникам (классика,
ласковые, «вкусные», неожиданные и т.п.).  Свободу торговых марок генератор
не проверяет и не гарантирует.
"""
from __future__ import annotations

import random
import re
from collections import deque
from datetime import datetime
from typing import Any, Iterable

__all__ = ["NameGenError", "CATEGORIES", "generate_names", "reset_state", "handle"]

CATEGORIES: dict[str, str] = {
    "cat": "кот / кошка",
    "dog": "собака",
    "project": "проект / компания / бренд",
    "hero": "персонаж / герой",
    "nick": "ник / никнейм",
}

_RECENT_LIMIT = 20


class NameGenError(ValueError):
    """Ошибка генератора имён (неизвестная категория, плохое число вариантов)."""


def _unique(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


_CAT_BANKS = [
    ["Барсик", "Мурзик", "Пушок", "Снежок", "Рыжик", "Уголёк", "Васька", "Мурка",
     "Тишка", "Персик", "Зефир", "Марсик", "Симба", "Лаки"],
    ["Лапушка", "Бусинка", "Сонечка", "Кнопа", "Пуся", "Муся", "Ася", "Нюша",
     "Клякса", "Плюшка", "Ириска", "Карамелька", "Милаша", "Мася"],
    ["Барон", "Граф", "Сэр Пушок", "Лорд Барсик", "Мистер Мур", "Герцог",
     "Профессор Лапыч", "Капитан Уголёк", "Король Рыжик", "Дон Мурзик"],
    ["Пельмень", "Капкейк", "Кекс", "Сырник", "Круассан", "Вафля", "Мармелад",
     "Зефирка", "Корица", "Оливка", "Тоффи", "Пряник"],
    ["Космос", "Пиксель", "Квант", "Ракета", "Комета", "Метеор", "Норд", "Феникс",
     "Тайфун", "Шторм", "Вектор", "Орбита"],
]

_DOG_BANKS = [
    ["Рекс", "Шарик", "Бим", "Блэк", "Джек", "Тайсон", "Цезарь", "Найда", "Лайка",
     "Моська", "Тузик", "Полкан", "Ральф", "Дик"],
    ["Буся", "Батон", "Плюша", "Соня", "Мила", "Лапа", "Пухля", "Кнопа", "Тоша",
     "Нюша", "Рыся", "Кроша", "Плюшка", "Кнопа"],
    ["Гром", "Грей", "Арчи", "Оскар", "Лео", "Макс", "Ричи", "Фараон", "Зевс",
     "Титан", "Аякс", "Норд", "Бакс", "Ураган"],
    ["Пончик", "Кекс", "Вафля", "Круассан", "Сырник", "Мармелад", "Тоффи",
     "Корица", "Оливка", "Крекер", "Зефир", "Изюм"],
    ["Пиксель", "Ракета", "Комета", "Шторм", "Феникс", "Космос", "Тайфун",
     "Вектор", "Орбита", "Квант", "Метеор", "Эверест", "Байкал", "Сатурн"],
]

_PROJECT_ROOTS = ["Нова", "Вектор", "Код", "Луч", "Орбита", "Сфера", "Пиксель",
                  "Квант", "Поток", "Маяк", "Контур", "Импульс"]
_PROJECT_SUFFIXES = ["Лаб", "Тех", "Софт", "Студия", "Про", "Хаб", "Воркс", "Плюс"]

_PROJECT_BANKS = [
    ["Нова", "Вектор", "Луч", "Квант", "Орбита", "Сириус", "Пиксель", "Сфера",
     "Поток", "Маяк", "Контур", "Импульс", "Аксиома", "Гранит"],
    [f"{root}{suffix}" for root in _PROJECT_ROOTS for suffix in _PROJECT_SUFFIXES],
    ["BrightLab", "NeuroFox", "CloudNest", "PixelWave", "DataHarbor", "GreenCode",
     "SoftPeak", "MindBridge", "QuickStack", "BlueOrbit", "NovaWorks", "SmartKite"],
    ["Северный код", "Тихий офис", "Умный дом", "Быстрый старт", "Новый вектор",
     "Ясный день", "Лёгкий шаг", "Точный расчёт", "Свежий взгляд", "Добрый сигнал"],
    ["Мия Софт", "НейроЛавка", "Код-Компас", "Цифровой Маяк", "Лаборатория Идей",
     "Студия Поток", "Офис Будущего", "Мастерская Пиксель", "Квантовая Полка",
     "Уютный Код"],
]

_HERO_BANKS = [
    ["Ая Лунная", "Кай Ветрокрылый", "Мира Звёздная", "Тень Севера", "Лира Тихая",
     "Рэй Огненный", "Нокс Полночный", "Ирис Туманная", "Ян Странник", "Зара Искра",
     "Феликс Хранитель", "Астра Летняя", "Ворон Тёмный", "Ева Морозная",
     "Лео Сердце Ветра"],
    ["Страж Рассвета", "Хранитель Ключей", "Мастер Теней", "Рыцарь Луны",
     "Ведьма Тумана", "Королева Искр", "Пилот Комет", "Охотник за Звёздами",
     "Лекарь Ветров", "Хроникёр Снов", "Кузнец Грома", "Проводник Эха"],
    ["Рин", "Кай", "Нокс", "Вэйл", "Зар", "Тарн", "Эш", "Лис", "Яр", "Мор",
     "Крон", "Фэй"],
    ["Бублик Отважный", "Соня Грозная", "Пирожок Бесстрашный", "Кот-Барон Тимофей",
     "Чайник Всемогущий", "Капитан Тапок", "Профессор Плюшка", "Рыцарь Котлета",
     "Леди Корица", "Сэр Пельмень", "Мисс Варенье", "Дядюшка Кактус"],
    ["Элларион", "Тиамата", "Кассиан", "Морвейн", "Азалия", "Иллирика", "Дориан",
     "Селеста", "Фабиан", "Нимфира", "Альвин", "Эсмеральда"],
]

_NICK_BANKS = [
    [f"{word}{number}" for word in ["neon", "pixel", "luna", "fox", "zero", "moon",
                                     "star", "cyber", "shadow", "tiger"]
     for number in ["2077", "404", "13", "77", "2000", "xx"]],
    ["neon_fox", "pixel_cat", "luna_wolf", "cyber_moon", "snow_fox", "dark_pixel",
     "star_kid", "cozy_cat", "blue_tiger", "magic_owl", "quiet_storm", "lucky_byte"],
    ["Тихий_Лис", "Ночной_Пиксель", "Космо_Кот", "Лунный_Чай", "Сонный_Енот",
     "Рыжий_Ветер", "Кибер_Ёж", "Пиксель_Ня", "Мятный_Шторм", "Тёплый_Код",
     "Звёздный_Пончик", "Тайный_Кот"],
    ["кот_в_наушниках", "сонный_программист", "чай_с_корицей", "квантовый_пельмень",
     "капитан_очевидность", "добрый_хакер", "пиксельная_сова", "луна_на_связи",
     "хлебушек_2010", "котлета_с_сюрпризом", "ёжик_в_тумане", "борщ_космонавта"],
    ["n3on", "p1xel", "lun4", "f0x", "z3ro", "m00n", "st4r", "k1t", "dr4k0",
     "m1a", "v0id", "j4zz", "qu1et", "sn0w", "r4in", "bl1nk"],
]

_BANKS: dict[str, list[list[str]]] = {
    "cat": [_unique(bank) for bank in _CAT_BANKS],
    "dog": [_unique(bank) for bank in _DOG_BANKS],
    "project": [_unique(bank) for bank in _PROJECT_BANKS],
    "hero": [_unique(bank) for bank in _HERO_BANKS],
    "nick": [_unique(bank) for bank in _NICK_BANKS],
}

_ALIASES: dict[str, str] = {
    "cat": "cat", "кот": "cat", "кошка": "cat", "коты": "cat", "кошки": "cat",
    "питомец": "cat", "питомцы": "cat",
    "dog": "dog", "собака": "dog", "собаки": "dog", "пёс": "dog", "пес": "dog",
    "doggy": "dog",
    "project": "project", "проект": "project", "компания": "project",
    "бренд": "project", "стартап": "project", "студия": "project",
    "hero": "hero", "персонаж": "hero", "герой": "hero", "героиня": "hero",
    "nick": "nick", "ник": "nick", "никнейм": "nick", "nickname": "nick",
    "псевдоним": "nick",
}


def _resolve_category(category: str) -> str:
    if not isinstance(category, str):
        raise NameGenError("Категория должна быть строкой: cat, dog, project, hero или nick.")
    key = category.strip().lower().replace("ё", "е")
    if key in _ALIASES:
        return _ALIASES[key]
    raise NameGenError(
        f"Неизвестная категория «{category}». Доступно: {', '.join(CATEGORIES)}."
    )


def generate_names(
    category: str,
    count: int = 5,
    *,
    rng: random.Random | None = None,
    exclude: Iterable[str] = (),
) -> list[str]:
    """Сгенерировать ``count`` имён категории (чистая функция при заданном rng).

    ``exclude`` — имена, которые не нужно повторять.  Варианты берутся по
    очереди из разных техник (банков), поэтому подборка получается разной.
    """
    cat = _resolve_category(category)
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise NameGenError("Количество вариантов должно быть целым числом от 1.")
    if count > 30:
        raise NameGenError("За один раз могу предложить не больше 30 вариантов.")
    rand = rng if rng is not None else random.Random()
    banks = _BANKS[cat]
    used = {str(item).strip().casefold() for item in exclude}
    order = list(range(len(banks)))
    rand.shuffle(order)
    result: list[str] = []
    while len(result) < count:
        progressed = False
        for bank_index in order:
            if len(result) >= count:
                break
            candidates = [name for name in banks[bank_index] if name.casefold() not in used]
            if not candidates:
                continue
            choice = rand.choice(candidates)
            result.append(choice)
            used.add(choice.casefold())
            progressed = True
        if not progressed:
            break
    if len(result) < count:
        raise NameGenError("Не осталось новых вариантов — попробуйте другую категорию.")
    return result


# ---------------------------------------------------------------------------
# handle
# ---------------------------------------------------------------------------

_rng = random.Random()
_last_category: str | None = None
_recent: dict[str, deque[str]] = {key: deque(maxlen=_RECENT_LIMIT) for key in CATEGORIES}

_HANDLE_TITLES = {
    "cat": ("Имена для кота", "Ещё имена для кота"),
    "dog": ("Имена для собаки", "Ещё имена для собаки"),
    "project": ("Названия для проекта", "Ещё названия для проекта"),
    "hero": ("Имена для персонажа", "Ещё имена для персонажа"),
    "nick": ("Варианты ника", "Ещё варианты ника"),
}

_DISCLAIMER_PROJECT = " Торговые марки не проверяю — название стоит проверить перед использованием."

_CATEGORY_PATTERNS: tuple[tuple[str, str], ...] = (
    ("nick", r"(?:ник(?:нейм)?\w*|псевдоним\w*|nick\w*)"),
    ("project", r"(?:проект\w*|компани\w*|бренд\w*|стартап\w*|студи\w*|сервис\w*|бизнес\w*|магазин\w*|приложени\w*)"),
    ("dog", r"(?:собак\w*|пёс\w*|пес\w*|пс[ауео]\w*|щен(?:ок|к\w*|ят\w*)|друг\w*\s+человека)"),
    ("cat", r"(?:кот(?:а|у|ом|е|и|ов|ик\w*|ён\w*|ен\w*)?|кош\w*|питом\w*|мурлык\w*)"),
    ("hero", r"(?:персонаж\w*|геро\w*|героин\w*|злоде\w*|волшебниц\w*|волшебник\w*|рыцар\w*|ведьм\w*|богатыр\w*)"),
)

_FOLLOW_UP_RE = re.compile(
    r"^(?:ещё|еще|давай\s+ещё|давай\s+еще|другие|другой|давай\s+другие)"
    r"(?:\s+(?:варианты|имена|идеи|названия|ники|никнеймы|имена|варианты\s+имён|варианты\s+имен))?\s*$",
    re.IGNORECASE,
)
_INTENT_RE = re.compile(
    r"^(?:придумай(?:те)?|предложи(?:те)?|дай(?:те)?|подбери(?:те)?|выдай(?:те)?|"
    r"покажи(?:те)?|накидай(?:те)?|назови(?:те)?|нужно|нужны|нужен|хочу|давай(?:те)?|"
    r"как\s+назвать|идеи|варианты|имя|имена|кличка|клички|название|названия|ник|никнейм|никнеймы)\b",
    re.IGNORECASE,
)


def reset_state(seed: int | None = None) -> None:
    """Сбросить историю и последнюю категорию; при желании задать seed для rng."""
    global _rng, _last_category
    _rng = random.Random(seed)
    _last_category = None
    for key in _recent:
        _recent[key].clear()


def _detect_category(normalized: str) -> str | None:
    if "питом" in normalized and not re.search(r"собак|пёс|пес", normalized):
        return "cat"
    for category, pattern in _CATEGORY_PATTERNS:
        if re.search(pattern, normalized, re.IGNORECASE):
            return category
    return None


def _reply(category: str, names: list[str], *, more: bool) -> str:
    title = _HANDLE_TITLES[category][1 if more else 0]
    text = f"{title}: {', '.join(names)}."
    if category == "project":
        text += _DISCLAIMER_PROJECT
    return text


def handle(text: str, *, now: datetime | None = None, cfg: Any = None) -> str | None:
    """Ответить подборкой из 5 имён или вернуть ``None`` для чужой фразы."""
    global _last_category
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    try:
        normalized = re.sub(r"\s+", " ", raw.lower().replace("ё", "е")).strip(" ?!.,;:—–-\"'«»")
        more = bool(_FOLLOW_UP_RE.match(normalized))
        if more:
            if _last_category is None:
                return None
            category = _last_category
        else:
            category = _detect_category(normalized)
            if category is None:
                return None
            if not _INTENT_RE.search(normalized):
                return None
            # «имя для проекта» и т.п. без глагола — намерение уже выражено словом имя/название/ник.
            if not re.search(r"(?:имя|имена|кличк|назван|ник|идеи|варианты|как\s+назвать)", normalized):
                return None
        try:
            names = generate_names(
                category, 5, rng=_rng, exclude=set(_recent[category])
            )
        except NameGenError as exc:
            return str(exc)
        _recent[category].extend(names)
        _last_category = category
        return _reply(category, names, more=more)
    except Exception:  # noqa: BLE001 — handle не должен ронять вызывающий код
        return None
