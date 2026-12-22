"""Тесты идей блюд: app/brain/kitchenideas.py."""
from __future__ import annotations

import random
from pathlib import Path

import pytest

from app.brain import kitchenideas as ki


def _dish_names(reply: str) -> list[str]:
    names = []
    for line in reply.splitlines():
        if line.startswith("• ") and " — " in line:
            names.append(line[2:].split(" — ", 1)[0])
    return names


def _by_name(name: str) -> ki.Dish:
    for dish in ki.DISHES:
        if dish.name == name:
            return dish
    raise AssertionError(f"Неизвестное блюдо в ответе: {name}")


def test_dish_bank_is_valid():
    assert len(ki.DISHES) >= 16
    names = [dish.name for dish in ki.DISHES]
    assert len(names) == len(set(names))
    for dish in ki.DISHES:
        assert isinstance(dish, ki.Dish)
        assert dish.name.strip()
        assert dish.ingredients
        assert all(isinstance(item, str) and item.strip() for item in dish.ingredients)
        assert dish.meal in ki.MEALS
        assert len(dish.idea) > 20


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("курицы и риса", ["курица", "рис"]),
        ("курица, рис", ["курица", "рис"]),
        ("из яиц и сыра", ["яйцо", "сыр"]),
        ("картошки с грибами", ["картофель", "грибы"]),
        ("творог, банан и мёд", ["творог", "банан", "мёд"]),
        ("свежая капуста и морковь", ["капуста", "морковь"]),
        ("помидоры, огурцы, сыр", ["помидор", "огурец", "сыр"]),
    ],
)
def test_canonical_ingredients(text, expected):
    for item in expected:
        assert item in ki.canonical_ingredients(text)


def test_canonical_ingredients_deduplicates_and_ignores_noise():
    result = ki.canonical_ingredients("немного курицы, курицу и ещё риса")
    assert result == ["курица", "рис"]
    assert ki.canonical_ingredients("") == []
    assert ki.canonical_ingredients(None) == []  # type: ignore[arg-type]


def test_find_dishes_by_ingredients_ranking():
    dishes = ki.find_dishes(["курица", "рис"], rng=random.Random(1))
    assert len(dishes) == 3
    for dish in dishes:
        assert "курица" in dish.ingredients and "рис" in dish.ingredients
    egg_cheese = ki.find_dishes(["яйцо", "сыр"], rng=random.Random(1))
    assert egg_cheese[0].name == "Омлет с сыром"
    assert all("яйцо" in d.ingredients or "сыр" in d.ingredients for d in egg_cheese)
    assert ki.find_dishes(["ананас"], rng=random.Random(1)) == []


def test_find_dishes_by_meal_and_limit():
    breakfasts = ki.find_dishes(meal="завтрак", rng=random.Random(3))
    assert 1 <= len(breakfasts) <= 3
    assert all(dish.meal == "завтрак" for dish in breakfasts)
    dinners = ki.find_dishes(meal="ужин", limit=2, rng=random.Random(3))
    assert len(dinners) == 2 and all(dish.meal == "ужин" for dish in dinners)
    snacks = ki.find_dishes(meal="полдник", rng=random.Random(3))
    assert all(dish.meal == "перекус" for dish in snacks)
    with pytest.raises(ki.KitchenError):
        ki.find_dishes(limit=0)


def test_find_dishes_exclude_and_determinism():
    first = ki.find_dishes(["курица", "рис"], rng=random.Random(9))
    second = ki.find_dishes(["курица", "рис"], rng=random.Random(9))
    assert [d.name for d in first] == [d.name for d in second]
    excluded = [d.name for d in first]
    more = ki.find_dishes(["курица", "рис"], rng=random.Random(9), exclude=excluded)
    assert not ({d.name for d in more} & set(excluded))
    random_a = ki.find_dishes(rng=random.Random(11))
    random_b = ki.find_dishes(rng=random.Random(11))
    assert [d.name for d in random_a] == [d.name for d in random_b]
    assert len(random_a) == 3


@pytest.mark.parametrize(
    ("phrase", "expected_names"),
    [
        ("что приготовить из курицы и риса?",
         ["Куриный плов", "Жареный рис с курицей и яйцом", "Куриные тефтели с рисом"]),
        ("что приготовить из яиц и сыра?", ["Омлет с сыром"]),
        ("что приготовить из авокадо?", ["Тост с авокадо и яйцом"]),
        ("что приготовить из творога и ягод?", ["Творог с ягодами и мёдом", "Сырники"]),
    ],
)
def test_handle_ingredients(phrase, expected_names):
    ki.reset_state(seed=42)
    reply = ki.handle(phrase)
    assert reply is not None
    assert reply.startswith("Идеи блюд:")
    names = _dish_names(reply)
    assert 1 <= len(names) <= 3
    assert names[0] in expected_names
    for name in names:
        dish = _by_name(name)
        assert any(ing in dish.ingredients for ing in dish.ingredients)  # блюдо из банка
    if "курицы и риса" in phrase:
        assert set(names) <= set(expected_names)


@pytest.mark.parametrize(
    ("phrase", "meal"),
    [
        ("что приготовить на ужин?", "ужин"),
        ("что приготовить на завтрак?", "завтрак"),
        ("идеи для завтрака", "завтрак"),
        ("идеи для ужина", "ужин"),
        ("идеи для обеда", "обед"),
        ("что приготовить на обед?", "обед"),
        ("идеи для десерта", "десерт"),
        ("идеи для перекуса", "перекус"),
        ("что приготовить на полдник?", "перекус"),
    ],
)
def test_handle_meal_selection(phrase, meal):
    ki.reset_state(seed=42)
    reply = ki.handle(phrase)
    assert reply is not None
    names = _dish_names(reply)
    assert 2 <= len(names) <= 3
    assert all(_by_name(name).meal == meal for name in names)


def test_handle_more_returns_different_dishes():
    ki.reset_state(seed=42)
    first = ki.handle("что приготовить из курицы и риса?")
    second = ki.handle("ещё идеи")
    assert first and second
    first_names = _dish_names(first)
    second_names = _dish_names(second)
    assert second.startswith("Ещё идеи блюд:")
    assert not (set(first_names) & set(second_names))
    assert all("курица" in _by_name(n).ingredients or "рис" in _by_name(n).ingredients
               for n in second_names)
    # Третий заход: подходящие блюда закончились — понятное сообщение.
    third = ki.handle("ещё")
    assert third == "Больше идей по этому запросу у меня пока нет."
    # Новый запрос начинает подборку заново.
    fresh = ki.handle("идеи для завтрака")
    assert fresh is not None
    assert all(_by_name(n).meal == "завтрак" for n in _dish_names(fresh))


def test_handle_more_is_deterministic_with_seed():
    def scenario():
        ki.reset_state(seed=123)
        return [ki.handle("что приготовить на ужин?"),
                ki.handle("ещё идеи"),
                ki.handle("ещё идеи")]
    assert scenario() == scenario()


def test_handle_more_without_state_is_none():
    ki.reset_state(seed=1)
    assert ki.handle("ещё идеи") is None
    assert ki.handle("ещё") is None
    assert ki.handle("другие рецепты") is None


def test_handle_unknown_ingredients_is_message():
    ki.reset_state(seed=42)
    reply = ki.handle("что приготовить из ананаса и киви?")
    assert isinstance(reply, str)
    assert "нет готовых идей" in reply
    assert ki.handle("ещё идеи") == "Больше идей по этому запросу у меня пока нет."


def test_handle_extra_phrases():
    ki.reset_state(seed=42)
    for phrase in ("подскажи, что приготовить из сыра и помидоров?",
                   "что можно приготовить из риса?",
                   "идеи блюд из макарон",
                   "предложи что приготовить на ужин",
                   "что на ужин?"):
        reply = ki.handle(phrase)
        assert isinstance(reply, str) and reply.startswith("Идеи блюд:")


@pytest.mark.parametrize(
    "phrase",
    ["", "   ", "привет", "какая погода?", "сколько времени?", "2 + 2",
     "посчитай слова в тексте", "расскажи анекдот", "ужин", None, 42],
)
def test_handle_foreign_returns_none(phrase):
    ki.reset_state(seed=1)
    assert ki.handle(phrase) is None  # type: ignore[arg-type]


def test_handle_never_raises_on_weird_input():
    ki.reset_state(seed=1)
    for phrase in ["что приготовить из " + "курицы, " * 500 + "риса?",
                   "идеи для " + "ужина " * 300, "что приготовить из " + "!" * 200,
                   "ещё " * 200, "что приготовить из 12345"]:
        reply = ki.handle(phrase)
        assert reply is None or isinstance(reply, str)


def test_no_medical_promises_and_locality():
    for dish in ki.DISHES:
        text = (dish.name + " " + dish.idea).lower()
        for banned in ("лечит", "полезно для здоровья", "диет", "похуд", "калори"):
            assert banned not in text
    source = Path(ki.__file__).read_text(encoding="utf-8").lower()
    for banned in ("requests", "urllib", "socket", "httpx", "logging", "eval(", "exec("):
        assert banned not in source
    assert "compile(" not in source.replace("re.compile(", "")
