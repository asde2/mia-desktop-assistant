"""Мия 3.2: идеи блюд из простых продуктов.

Публичный API:
    KitchenError, Dish, DISHES
    canonical_ingredients(text) -> list[str]
    find_dishes(ingredients=None, *, meal=None, limit=3, rng=None, exclude=())
    reset_state(seed=None)
    handle(text, *, now=None, cfg=None) -> str | None

Без медицинских и диетических обещаний: просто вкусные идеи и короткие шаги.
"""
from __future__ import annotations

import random
import re
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

__all__ = [
    "KitchenError",
    "Dish",
    "DISHES",
    "MEALS",
    "canonical_ingredients",
    "find_dishes",
    "reset_state",
    "handle",
]


class KitchenError(ValueError):
    """Ошибка подбора блюд."""


@dataclass(frozen=True)
class Dish:
    """Простое блюдо: название, ключевые продукты, приём пищи и короткая идея."""

    name: str
    ingredients: tuple[str, ...]
    meal: str
    idea: str


MEALS = ("завтрак", "обед", "ужин", "перекус", "десерт")

DISHES: list[Dish] = [
    Dish("Куриный плов", ("курица", "рис", "лук", "морковь", "специи"), "обед",
         "Обжарьте курицу с луком и морковью, добавьте рис, залейте водой и готовьте под крышкой до готовности."),
    Dish("Жареный рис с курицей и яйцом", ("рис", "курица", "яйцо", "лук", "морковь", "соус"), "ужин",
         "Обжарьте курицу с луком и морковью, добавьте варёный рис и яйцо и прогрейте пару минут на сильном огне."),
    Dish("Куриные тефтели с рисом", ("курица", "рис", "лук", "яйцо"), "ужин",
         "Смешайте фарш с варёным рисом и луком, слепите тефтели и потушите 20 минут в томатном соусе."),
    Dish("Рисовая каша с молоком", ("рис", "молоко", "масло", "сахар"), "завтрак",
         "Сварите рис в воде до полуготовности, влейте молоко, добавьте сахар и масло и варите ещё 10 минут."),
    Dish("Омлет с сыром", ("яйцо", "сыр", "молоко", "масло"), "завтрак",
         "Взбейте яйца с молоком, вылейте на разогретую сковороду, посыпьте сыром и готовьте под крышкой 3–4 минуты."),
    Dish("Сырники", ("творог", "яйцо", "мука", "сахар"), "завтрак",
         "Смешайте творог с яйцом, мукой и сахаром, сформируйте лепёшки и обжарьте по паре минут с каждой стороны."),
    Dish("Овсянка с бананом", ("овсянка", "молоко", "банан", "мёд"), "завтрак",
         "Сварите овсянку на молоке, добавьте кружочки банана и немного мёда."),
    Dish("Греческий салат", ("огурец", "помидор", "сыр", "маслины", "масло"), "ужин",
         "Нарежьте огурец, помидоры и сыр крупными кубиками, добавьте маслины и заправьте маслом."),
    Dish("Паста с сыром и чесноком", ("макароны", "сыр", "чеснок", "масло"), "ужин",
         "Отварите макароны, обжарьте чеснок в масле, смешайте с пастой и щедро посыпьте тёртым сыром."),
    Dish("Картофельное пюре с котлетой", ("картофель", "мясо", "лук", "молоко"), "обед",
         "Сварите картофель и разомните с молоком, а из фарша с луком слепите котлеты и обжарьте до румяной корочки."),
    Dish("Овощной суп", ("картофель", "морковь", "лук", "капуста"), "обед",
         "Нарежьте овощи, залейте водой, доведите до кипения и варите 20 минут; посолите и добавьте зелень."),
    Dish("Борщ", ("свёкла", "капуста", "картофель", "морковь", "лук", "мясо"), "обед",
         "Сварите бульон из мяса, добавьте картофель и капусту, а свёклу с морковью и луком заранее потушите и отправьте в кастрюлю."),
    Dish("Блины", ("мука", "молоко", "яйцо", "сахар"), "завтрак",
         "Взбейте молоко с яйцом и сахаром, вмешайте муку и жарьте тонкие блины на разогретой сковороде."),
    Dish("Тост с авокадо и яйцом", ("хлеб", "авокадо", "яйцо"), "завтрак",
         "Подсушите хлеб, разомните авокадо вилкой, намажьте на тост и сверху положите яйцо по вкусу."),
    Dish("Творог с ягодами и мёдом", ("творог", "ягоды", "мёд"), "перекус",
         "Выложите творог в миску, добавьте ягоды и полейте мёдом."),
    Dish("Грибной крем-суп", ("грибы", "лук", "сливки", "картофель"), "ужин",
         "Обжарьте грибы с луком, добавьте картофель и воду, сварите до мягкости, пробейте блендером и влейте сливки."),
    Dish("Рыбные котлеты", ("рыба", "картофель", "лук", "яйцо"), "ужин",
         "Пропустите рыбу с луком через мясорубку, добавьте яйцо и тёртый картофель, сформируйте котлеты и обжарьте."),
    Dish("Тушёная капуста с грибами", ("капуста", "грибы", "лук", "морковь"), "ужин",
         "Обжарьте лук с морковью и грибами, добавьте нашинкованную капусту, немного воды и тушите до мягкости."),
    Dish("Шарлотка с яблоками", ("яблоко", "мука", "яйцо", "сахар"), "десерт",
         "Взбейте яйца с сахаром, вмешайте муку, выложите в форму ломтики яблок, залейте тестом и выпекайте 35–40 минут."),
    Dish("Бананово-ягодный смузи", ("банан", "ягоды", "йогурт", "молоко"), "перекус",
         "Пробейте банан и ягоды блендером с йогуртом и молоком — вкусный быстрый перекус."),
    Dish("Картофельная запеканка с сыром", ("картофель", "сыр", "молоко", "яйцо"), "ужин",
         "Выложите тонкие кружочки картофеля слоями, залейте смесью молока с яйцом, посыпьте сыром и запекайте до золотистой корочки."),
    Dish("Оладьи из кабачков", ("кабачок", "яйцо", "мука", "чеснок"), "обед",
         "Натрите кабачок, смешайте с яйцом, мукой и чесноком и обжарьте небольшие оладьи до румяности."),
    Dish("Куриный суп с макаронами", ("курица", "макароны", "морковь", "лук", "картофель"), "обед",
         "Сварите курицу, добавьте нарезанный картофель, морковь и лук, а за 7 минут до готовности — макароны."),
    Dish("Творожная запеканка с ягодами", ("творог", "яйцо", "ягоды", "сахар"), "десерт",
         "Смешайте творог с яйцом и сахаром, выложите в форму, сверху разложите ягоды и запекайте 30 минут при 180 градусах."),
]

_CANONICAL: tuple[str, ...] = tuple(sorted({ing for dish in DISHES for ing in dish.ingredients}))

# Частые падежи, синонимы и разговорные варианты продуктов.
_ALIASES: dict[str, str] = {
    "курица": "курица", "курицы": "курица", "курицу": "курица", "курицей": "курица",
    "курице": "курица", "курятина": "курица", "курятины": "курица",
    "куриное": "курица", "куриная": "курица", "куриного": "курица", "куриной": "курица",
    "куриные": "курица", "куриных": "курица", "филе": "курица",
    "яйцо": "яйцо", "яйца": "яйцо", "яиц": "яйцо", "яйцом": "яйцо", "яйце": "яйцо",
    "яички": "яйцо", "яичек": "яйцо", "яичный": "яйцо",
    "огурец": "огурец", "огурца": "огурец", "огурцы": "огурец", "огурцов": "огурец",
    "огурцом": "огурец", "огурчики": "огурец",
    "помидор": "помидор", "помидоры": "помидор", "помидоров": "помидор",
    "помидора": "помидор", "томат": "помидор", "томаты": "помидор", "томатов": "помидор",
    "картофель": "картофель", "картофеля": "картофель", "картофелем": "картофель",
    "картошка": "картофель", "картошки": "картофель", "картошку": "картофель",
    "картошечка": "картофель",
    "макароны": "макароны", "макарон": "макароны", "макаронами": "макароны",
    "паста": "макароны", "пасты": "макароны", "спагетти": "макароны",
    "грибы": "грибы", "грибов": "грибы", "грибами": "грибы", "грибной": "грибы",
    "грибной суп": "грибы", "шампиньоны": "грибы", "шампиньонов": "грибы",
    "ягоды": "ягоды", "ягод": "ягоды", "ягодами": "ягоды", "ягодки": "ягоды",
    "рыба": "рыба", "рыбы": "рыба", "рыбу": "рыба", "рыбой": "рыба", "рыбное": "рыба",
    "рыбной": "рыба", "рыбные": "рыба", "филе рыбы": "рыба",
    "кабачок": "кабачок", "кабачка": "кабачок", "кабачки": "кабачок",
    "кабачков": "кабачок",
    "мясо": "мясо", "мяса": "мясо", "мясом": "мясо", "фарш": "мясо", "фарша": "мясо",
    "фаршем": "мясо", "говядина": "мясо", "говядины": "мясо", "свинина": "мясо",
    "свинины": "мясо", "куриный фарш": "мясо",
    "свёкла": "свёкла", "свекла": "свёкла", "свёклы": "свёкла", "свеклы": "свёкла",
    "свеклу": "свёкла", "бурак": "свёкла",
    "соевый": "соус", "соевого": "соус", "соевый соус": "соус",
    "оливки": "маслины", "оливок": "маслины", "маслин": "маслины",
    "сладкое": "десерт", "сладкого": "десерт",
}

_STOPWORDS = frozenset("""
и с со из без на в во для у меня нас есть осталось остались осталась немного немножко
кусок кусочек пара несколько грамм г гр кг стакан ложка столовая чайная щепотка по вкусу
любой любая любые свежий свежая свежие варёный вареный варёная жареный жареная копчёный
копченый солёный соленый сладкий молотый консервированный можно что нибудь что-нибудь
приготовить пожалуйста блюдо блюда рецепт рецепты идея идеи вариант варианты ужин обед ещё еще
завтрак перекус десерт вечер утро день
""".split())

_ENDINGS = ("ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими", "ых", "их", "ая", "яя",
            "ое", "ее", "ые", "ие", "ую", "юю", "ой", "ей", "ом", "ем", "ам", "ям", "ах",
            "ях", "ов", "ев", "ью", "ия", "ии", "ию", "а", "я", "о", "е", "ё", "ы", "и",
            "ь", "у", "ю", "й")


def _stem(word: str) -> str:
    token = word.lower().replace("ё", "е")
    if len(token) <= 3:
        return token
    for ending in _ENDINGS:
        if token.endswith(ending) and len(token) - len(ending) >= 3:
            return token[:-len(ending)]
    return token


def _looks_like(candidate: str, canonical: str) -> bool:
    if candidate == canonical:
        return True
    sc = _stem(canonical)
    st = _stem(candidate)
    if st and sc and st == sc:
        return True
    if len(st) >= 4 and len(sc) >= 4 and (sc.startswith(st) or st.startswith(sc)):
        return True
    return False


def _token_to_canonical(token: str) -> str:
    token = token.lower().replace("ё", "е")
    alias = _ALIASES.get(token)
    if alias is not None:
        return alias.replace("ё", "е")
    for canonical in _CANONICAL:
        if _looks_like(token, canonical):
            return canonical
    return token


def canonical_ingredients(text: str) -> list[str]:
    """Выделить из фразы продукты и привести их к каноническим названиям."""
    if not isinstance(text, str):
        return []
    tokens = re.findall(r"[А-Яа-яЁёA-Za-z]+", text.lower())
    out: list[str] = []
    for token in tokens:
        if token in _STOPWORDS or len(token) < 2:
            continue
        canonical = _token_to_canonical(token)
        if canonical not in out:
            out.append(canonical)
    return out


def _ingredient_matches(user: str, canonical: str) -> bool:
    return _looks_like(user, canonical)


def find_dishes(
    ingredients: str | Iterable[str] | None = None,
    *,
    meal: str | None = None,
    limit: int = 3,
    rng: random.Random | None = None,
    exclude: Iterable[str] = (),
) -> list[Dish]:
    """Подобрать блюда по продуктам (≥1 совпадение) или по приёму пищи/случайно."""
    rand = rng if rng is not None else random.Random()
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise KitchenError("Количество идей должно быть целым числом от 1.")
    excluded = {str(name).strip().casefold() for name in exclude}
    pool = [dish for dish in DISHES if dish.name.casefold() not in excluded]
    meal_key = None
    if meal:
        meal_raw = str(meal).strip().lower().replace("ё", "е")
        mapping = {
            "завтрак": "завтрак", "завтрака": "завтрак", "утро": "завтрак",
            "обед": "обед", "обеда": "обед", "день": "обед",
            "ужин": "ужин", "ужина": "ужин", "вечер": "ужин",
            "перекус": "перекус", "перекуса": "перекус", "полдник": "перекус",
            "десерт": "десерт", "десерта": "десерт", "сладкое": "десерт",
        }
        meal_key = mapping.get(meal_raw, meal_raw)
        pool = [dish for dish in pool if dish.meal == meal_key]

    if isinstance(ingredients, str):
        wanted = canonical_ingredients(ingredients)
    elif ingredients is None:
        wanted = []
    else:
        wanted = []
        for item in ingredients:
            for canonical in canonical_ingredients(str(item)):
                if canonical not in wanted:
                    wanted.append(canonical)

    if not wanted:
        shuffled = list(pool)
        rand.shuffle(shuffled)
        return shuffled[:limit]

    scored: list[tuple[int, Dish]] = []
    for dish in pool:
        matched = 0
        for user in wanted:
            if any(_ingredient_matches(user, canon) for canon in dish.ingredients):
                matched += 1
        if matched:
            scored.append((matched, dish))
    # Сортировка устойчивая: при равном числе совпадений порядок банка сохраняется.
    scored.sort(key=lambda item: -item[0])
    return [dish for _, dish in scored[:limit]]


# ---------------------------------------------------------------------------
# handle
# ---------------------------------------------------------------------------

_rng = random.Random()
_recent: deque[str] = deque(maxlen=12)
_last_query: dict[str, Any] | None = None

_FOLLOW_UP_RE = re.compile(
    r"^(?:ещё|еще|давай\s+ещё|давай\s+еще|другие|другой|давай\s+другие)"
    r"(?:\s+(?:идеи|рецепты|варианты|блюда|идеи\s+блюд|варианты\s+блюд|рецепты\s+блюд))?\s*$",
    re.IGNORECASE,
)
_VERB_PREFIX = r"(?:(?:подскажи|скажи|предложи|дай|покажи)(?:-ка)?(?:\s+пожалуйста)?[,\s]+)?"
_COMMAND_PATTERNS = (
    re.compile(
        _VERB_PREFIX + r"что\s+(?:мне\s+|нам\s+|можно\s+|лучше\s+|же\s+)?(?:приготовить|сварить|испечь|сделать|поесть|съесть)(?P<rest>.*)$",
        re.IGNORECASE,
    ),
    re.compile(_VERB_PREFIX + r"(?:идеи|варианты)\s+(?:для\s+|блюд\s+)?(?P<rest>.*)$", re.IGNORECASE),
    re.compile(r"^что\s+(?:у\s+нас\s+)?на\s+(?P<rest>.*)$", re.IGNORECASE),
    re.compile(_VERB_PREFIX + r"предложи\s+(?:что-нибудь|блюда|идеи)(?P<rest>.*)$", re.IGNORECASE),
)
_MEAL_RES = (
    ("завтрак", re.compile(r"\b(?:завтрак\w*|утр\w*)\b", re.IGNORECASE)),
    ("обед", re.compile(r"\b(?:обед\w*|днём|днем)\b", re.IGNORECASE)),
    ("ужин", re.compile(r"\b(?:ужин\w*|вечер\w*)\b", re.IGNORECASE)),
    ("перекус", re.compile(r"\b(?:перекус\w*|перекусить|полдник\w*)\b", re.IGNORECASE)),
    ("десерт", re.compile(r"\b(?:десерт\w*|сладк\w*|выпечк\w*)\b", re.IGNORECASE)),
)


def reset_state(seed: int | None = None) -> None:
    """Сбросить историю и последний запрос; при желании задать seed для rng."""
    global _rng, _last_query
    _rng = random.Random(seed)
    _recent.clear()
    _last_query = None


def _extract_query(rest: str) -> tuple[str | None, list[str], str]:
    text = rest.strip(" ?!.,;:—–-\"'«»")
    meal: str | None = None
    for name, pattern in _MEAL_RES:
        if pattern.search(text):
            meal = name
            break
    ing_raw = ""
    match = re.search(
        r"\bиз\s+(?P<ing>.+?)(?=\s+(?:на|для)\s+(?:завтрак|обед|ужин|перекус|десерт|утро|вечер)\w*\b|$)",
        text,
        re.IGNORECASE,
    )
    if match:
        ing_raw = match.group("ing")
    else:
        match = re.search(
            r"\bс\s+(?P<ing>.+?)(?=\s+на\s+(?:завтрак|обед|ужин|перекус|десерт)\w*\b|$)",
            text,
            re.IGNORECASE,
        )
        if match and not any(p.fullmatch(match.group("ing").strip(" .!?")) for _, p in _MEAL_RES):
            ing_raw = match.group("ing")
    parts: list[str] = []
    if ing_raw:
        for chunk in re.split(r"\s*(?:,|;|\s+и\s+|\s+или\s+|\s+плюс\s+|\s+с\s+)\s*", ing_raw.strip(" .!?")):
            chunk = chunk.strip(" .!?")
            if chunk and not any(p.fullmatch(chunk) for _, p in _MEAL_RES):
                parts.append(chunk)
    return meal, parts, ing_raw.strip(" .!?")


def _format_ideas(dishes: list[Dish], *, more: bool) -> str:
    if not dishes:
        return "Больше идей по этому запросу у меня пока нет."
    title = "Ещё идеи блюд:" if more else "Идеи блюд:"
    lines = [title]
    for dish in dishes:
        lines.append(f"• {dish.name} — {dish.idea}")
    return "\n".join(lines)


def handle(text: str, *, now: datetime | None = None, cfg: Any = None) -> str | None:
    """Подобрать идеи блюд по фразе или вернуть ``None`` для чужой фразы."""
    global _last_query
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    try:
        normalized = re.sub(r"\s+", " ", raw.lower().replace("ё", "е")).strip()
        if _FOLLOW_UP_RE.match(normalized):
            if _last_query is None:
                return None
            dishes = find_dishes(
                _last_query["ingredients"],
                meal=_last_query["meal"],
                limit=3,
                rng=_rng,
                exclude=_recent,
            )
            if not dishes:
                return "Больше идей по этому запросу у меня пока нет."
            _recent.extend(dish.name for dish in dishes)
            return _format_ideas(dishes, more=True)

        rest: str | None = None
        for pattern in _COMMAND_PATTERNS:
            match = pattern.match(raw.strip())
            if match:
                rest = match.group("rest")
                break
        if rest is None:
            return None
        meal, parts, ing_raw = _extract_query(rest)
        if "блюд" in rest.lower() or "рецепт" in rest.lower():
            # «идеи блюд ...» — уже команда; убедимся, что это не случайная фраза.
            pass
        ingredients_text = " ".join(parts)
        canonical = canonical_ingredients(ingredients_text) if parts else []
        _recent.clear()  # новый запрос — начинаем подборку заново
        if parts and not canonical:
            _last_query = {"ingredients": ingredients_text, "meal": meal}
            return "Из этих продуктов у меня нет готовых идей. Попробуйте курицу, рис, яйца, сыр или овощи."
        dishes = find_dishes(
            canonical if canonical else None,
            meal=meal,
            limit=3,
            rng=_rng,
            exclude=_recent,
        )
        if not dishes:
            if canonical:
                _last_query = {"ingredients": canonical, "meal": meal}
                return "Из этих продуктов у меня нет готовых идей. Попробуйте курицу, рис, яйца, сыр или овощи."
            return "Для такого приёма пищи у меня пока нет идей — попробуйте спросить про ужин или завтрак."
        _last_query = {"ingredients": canonical if canonical else None, "meal": meal}
        _recent.extend(dish.name for dish in dishes)
        return _format_ideas(dishes, more=False)
    except Exception:  # noqa: BLE001 — handle не должен ронять вызывающий код
        return None
