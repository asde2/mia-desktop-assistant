"""Тесты генератора имён: app/brain/namegen.py."""
from __future__ import annotations

import random
import re
from pathlib import Path

import pytest

from app.brain import namegen as ng


def _variants(reply: str) -> list[str]:
    body = reply.split(":", 1)[1].strip()
    body = body.split(". Торговые марки")[0].rstrip(".")
    return [part.strip() for part in body.split(",") if part.strip()]


@pytest.mark.parametrize("category", ["cat", "dog", "project", "hero", "nick"])
def test_generate_names_five_unique(category):
    names = ng.generate_names(category, 5, rng=random.Random(1))
    assert len(names) == 5
    assert all(isinstance(name, str) and name.strip() for name in names)
    assert len({name.casefold() for name in names}) == 5


def test_generate_names_is_deterministic_with_rng():
    first = ng.generate_names("cat", 5, rng=random.Random(123))
    second = ng.generate_names("cat", 5, rng=random.Random(123))
    other = ng.generate_names("cat", 5, rng=random.Random(124))
    assert first == second
    assert first != other


def test_generate_names_count_and_exclude():
    names = ng.generate_names("dog", 3, rng=random.Random(7))
    assert len(names) == 3
    more = ng.generate_names("dog", 5, rng=random.Random(7), exclude=names)
    assert not set(more) & set(names)
    assert len(set(more)) == 5
    with pytest.raises(ng.NameGenError):
        ng.generate_names("cat", 0)
    with pytest.raises(ng.NameGenError):
        ng.generate_names("cat", 31)
    with pytest.raises(ng.NameGenError):
        ng.generate_names("cat", 2.5)  # type: ignore[arg-type]
    with pytest.raises(ng.NameGenError):
        ng.generate_names("dragon", 5)


def test_generate_names_accepts_russian_aliases():
    assert len(ng.generate_names("кот", 5, rng=random.Random(1))) == 5
    assert len(ng.generate_names("собака", 5, rng=random.Random(1))) == 5
    assert len(ng.generate_names("проект", 5, rng=random.Random(1))) == 5
    assert len(ng.generate_names("герой", 5, rng=random.Random(1))) == 5
    assert len(ng.generate_names("ник", 5, rng=random.Random(1))) == 5
    assert len(ng.generate_names("nickname", 5, rng=random.Random(1))) == 5


def test_generate_names_does_not_touch_module_state():
    ng.reset_state(99)
    before = ng.handle("придумай имя для кота")
    ng.generate_names("cat", 5, rng=random.Random(5))
    after = ng.handle("ещё")
    assert before is not None and after is not None and before != after


@pytest.mark.parametrize(
    ("phrase", "category_word"),
    [
        ("придумай имя для кота", "кота"),
        ("Придумай имя для кошки!", "кота"),
        ("имя для питомца", "кота"),
        ("идеи имён для собаки", "собаки"),
        ("придумай кличку для пса", "собаки"),
        ("название для проекта", "проекта"),
        ("придумай название для компании", "проекта"),
        ("придумай имя для персонажа", "персонажа"),
        ("придумай имя для героя", "персонажа"),
        ("придумай ник", "ника"),
        ("придумай никнейм для игры", "ника"),
        ("как назвать кошку?", "кота"),
    ],
)
def test_handle_categories(phrase, category_word):
    ng.reset_state(seed=42)
    reply = ng.handle(phrase)
    assert reply is not None
    assert category_word in reply.lower()
    variants = _variants(reply)
    assert len(variants) == 5
    assert len({v.casefold() for v in variants}) == 5
    if "проект" in category_word:
        assert "торговые марки" in reply.lower()


def test_handle_more_gives_new_variants_and_is_deterministic():
    ng.reset_state(seed=7)
    first = ng.handle("придумай имя для кота")
    second = ng.handle("ещё")
    third = ng.handle("давай ещё варианты")
    assert first and second and third
    assert second.startswith("Ещё")
    assert third.startswith("Ещё")
    sets = [set(_variants(reply)) for reply in (first, second, third)]
    assert not (sets[0] & sets[1])
    assert not (sets[1] & sets[2])
    assert len(sets[2]) == 5

    ng.reset_state(seed=7)
    assert ng.handle("придумай имя для кота") == first
    assert ng.handle("ещё") == second
    assert ng.handle("давай ещё варианты") == third


def test_handle_more_other_phrases():
    ng.reset_state(seed=5)
    first = ng.handle("название для проекта")
    for follow in ("ещё", "другие имена", "ещё варианты", "ещё названия"):
        reply = ng.handle(follow)
        assert reply is not None and reply.startswith("Ещё названия для проекта")
        assert not (set(_variants(first)) & set(_variants(reply)))


def test_handle_more_without_state_is_none():
    ng.reset_state(seed=1)
    assert ng.handle("ещё") is None
    assert ng.handle("ещё варианты") is None
    assert ng.handle("другие имена") is None


def test_reset_state_clears_history():
    ng.reset_state(seed=3)
    ng.handle("придумай ник")
    ng.reset_state()
    assert ng.handle("ещё") is None
    assert ng.handle("ещё имена") is None


@pytest.mark.parametrize(
    "phrase",
    ["", "   ", "привет", "у меня есть кот", "какая погода?", "сколько времени?",
     "2 + 2", "расскажи анекдот", "кот", "собака", "назови число", None, 42],
)
def test_handle_foreign_returns_none(phrase):
    ng.reset_state(seed=1)
    assert ng.handle(phrase) is None  # type: ignore[arg-type]


def test_handle_never_raises_on_weird_input():
    ng.reset_state(seed=1)
    for phrase in ["придумай имя для " + "кота " * 500, "название для " + "!" * 300,
                   "придумай ник \x00", "ещё " * 200]:
        reply = ng.handle(phrase)
        assert reply is None or isinstance(reply, str)


def test_source_has_no_network_or_dynamic_execution():
    source = Path(ng.__file__).read_text(encoding="utf-8")
    for banned in ("requests", "urllib", "socket", "httpx", "logging", "eval(", "exec("):
        assert banned not in source
    assert "compile(" not in source.replace("re.compile(", "")
    assert not re.search(r"\bprint\(", source)
