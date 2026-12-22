"""Мия 3.2: хокку и поздравления — локальные банки, без сети."""
from __future__ import annotations

import logging
import random
import re

import pytest

from app.brain import creative
from app.brain.creative import (
    CONGRATULATIONS,
    THEME_BANKS,
    CreativeError,
    RNG,
    build_congratulation,
    compose_haiku,
    detect_occasion,
    detect_theme,
    handle,
    is_haiku_request,
    normalize_address,
    parse_congratulation,
    reset_state,
)

_SENT_END_RE = re.compile(r"[.!?…]+(?:[»\"”)]+)?(?=\s|$)")
_VOWELS = set("аеёиоуыэюя")


class BrokenRng:
    def choice(self, seq):
        raise RuntimeError("секретный текст пользователя")

    def randrange(self, n):
        raise RuntimeError("секретный текст пользователя")


@pytest.fixture(autouse=True)
def _clean_state():
    reset_state()
    yield
    reset_state()


def _sentences(text: str) -> int:
    return len(_SENT_END_RE.findall(text))


# ------------------------------------------------------------------- хокку
THEME_LIST = ["осень", "зима", "весна", "лето", "море", "ночь", "утро", "дождь",
              "лес", "звёзды", "город", "снег", "дорога", "тишина"]


def test_theme_banks_cover_all_themes_and_are_nonempty():
    assert set(THEME_BANKS) == set(THEME_LIST) | {"общий"}
    for theme, bank in THEME_BANKS.items():
        for part in ("line1", "line2", "line3"):
            assert isinstance(bank[part], list) and len(bank[part]) >= 3, (theme, part)
            assert all(isinstance(line, str) and line.strip() for line in bank[part])
        # Первая строка несёт ключевое слово темы (кроме общего банка).
        if theme != "общий":
            assert all(theme in line.lower() for line in bank["line1"]), theme


def test_theme_banks_are_rhythmic_enough():
    for theme, bank in THEME_BANKS.items():
        for i, line in enumerate(bank["line1"]):
            assert 3 <= sum(ch in _VOWELS for ch in line.lower()) <= 6, (theme, i, line)
        for i, line in enumerate(bank["line2"]):
            assert 5 <= sum(ch in _VOWELS for ch in line.lower()) <= 9, (theme, i, line)
        for i, line in enumerate(bank["line3"]):
            assert 2 <= sum(ch in _VOWELS for ch in line.lower()) <= 6, (theme, i, line)


def test_compose_haiku_returns_three_nonempty_lines():
    for theme in THEME_LIST + [None, "общий", "неизвестная тема"]:
        poem = compose_haiku(theme, random.Random(1))
        lines = poem.split("\n")
        assert len(lines) == 3
        assert all(line.strip() for line in lines)
        assert poem == poem.strip()


def test_compose_haiku_known_themes_include_theme_word():
    for theme in THEME_LIST:
        for seed in range(5):
            poem = compose_haiku(theme, seed=seed).lower()
            assert theme in poem, (theme, seed, poem)


def test_compose_haiku_unknown_theme_uses_general_bank():
    general_lines = set(THEME_BANKS["общий"]["line1"])
    for seed in range(10):
        poem = compose_haiku("про единорога", seed=seed)
        assert poem.split("\n")[0] in general_lines
    # detect_theme не находит тему — compose тоже уходит в общий банк.
    assert compose_haiku("единорог", seed=3) == compose_haiku(None, seed=3)


def test_compose_haiku_seed_and_rng_determinism():
    assert compose_haiku("море", seed=42) == compose_haiku("море", random.Random(42))
    assert compose_haiku("лес", seed=7) == compose_haiku("лес", seed=7)
    variants = {compose_haiku("ночь", seed=s) for s in range(12)}
    assert len(variants) >= 2


def test_compose_haiku_avoids_previous():
    previous = compose_haiku("осень", seed=0)
    for seed in range(20):
        assert compose_haiku("осень", seed=seed, previous=previous) != previous


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("хокку про осень", "осень"),
        ("Хокку про осень!", "осень"),
        ("придумай трёхстрочное стихотворение о море", "море"),
        ("сочини хокку об осени", "осень"),
        ("хокку о ночи", "ночь"),
        ("хокку про звёзды", "звёзды"),
        ("хокку про звёздах", "звёзды"),
        ("хокку на тему зимы", "зима"),
        ("стихотворение про дождь", "дождь"),
        ("хокку про лес", "лес"),
        ("хокку про снег", "снег"),
        ("хокку про город", "город"),
        ("хокку про дорогу", "дорога"),
        ("хокку про тишину", "тишина"),
        ("хокку про лето", "лето"),
        ("хокку про весну", "весна"),
        ("хокку про утро", "утро"),
        ("осеннее хокку", "осень"),
        ("хокку про кота", None),
        ("хокку", None),
        ("", None),
        (None, None),
        (42, None),
    ],
)
def test_detect_theme(text, expected):
    assert detect_theme(text) == expected


@pytest.mark.parametrize(
    "text",
    ["сочини хокку", "Хокку про осень!", "ещё хокку", "придумай трёхстрочное стихотворение о море",
     "напиши три строки о дожде", "хокку"],
)
def test_is_haiku_request_true(text):
    assert is_haiku_request(text) is True


@pytest.mark.parametrize(
    "text",
    ["", None, "поздравь маму с днём рождения", "расскажи стихотворение",
     "расскажи анекдот", "что хорошего случилось сегодня?", 42],
)
def test_is_haiku_request_false(text):
    assert is_haiku_request(text) is False


def test_handle_haiku_phrases(monkeypatch):
    monkeypatch.setattr(creative, "RNG", random.Random(5))
    for phrase in ("сочини хокку", "Хокку про осень!", "придумай трёхстрочное стихотворение о море"):
        reply = handle(phrase, now=None, cfg=object())
        assert reply is not None and len(reply.split("\n")) == 3
    assert "осень" in handle("хокку про осень").lower()
    assert "море" in handle("придумай трёхстрочное стихотворение о море").lower()
    assert "звёзд" in handle("хокку про звёзды").lower()


def test_handle_more_haiku_does_not_repeat_and_keeps_theme(monkeypatch):
    monkeypatch.setattr(creative, "RNG", random.Random(3))
    first = handle("хокку про осень")
    second = handle("ещё хокку")
    third = handle("ещё хокку")
    assert first and second and third
    assert len({first, second, third}) == 3
    assert all("осень" in text.lower() for text in (first, second, third))
    # без предыдущей темы «ещё хокку» даёт общий банк
    reset_state()
    general = handle("ещё хокку")
    assert general and general.split("\n")[0] in THEME_BANKS["общий"]["line1"]


def test_handle_haiku_deterministic_with_seeded_rng():
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(creative, "RNG", random.Random(11))
        reset_state()
        a = handle("хокку про лес")
        monkeypatch.setattr(creative, "RNG", random.Random(11))
        reset_state()
        b = handle("хокку про лес")
        assert a == b
    finally:
        monkeypatch.undo()


# ----------------------------------------------------------- поздравления
EXPECTED_OCCASIONS = {
    "день рождения", "новый год", "8 марта", "23 февраля", "свадьба",
    "юбилей", "выпускной", "1 сентября", "хорошего дня",
}


def test_congratulation_bank_has_all_occasions_and_variants():
    assert set(CONGRATULATIONS) == EXPECTED_OCCASIONS
    for key, bank in CONGRATULATIONS.items():
        assert 2 <= len(bank) <= 3, key
        assert len(set(bank)) == len(bank)
        for template in bank:
            assert "{g}" in template


def test_congratulation_templates_are_warm_two_or_three_sentences():
    forbidden = ("дурак", "глуп", "толст", "пьян", "смерт", "болезн", "старост", "урод")
    for key, bank in CONGRATULATIONS.items():
        for variant in range(len(bank)):
            with_addr = build_congratulation(key, "Аня", variant)
            without = build_congratulation(key, None, variant)
            for text in (with_addr, without):
                assert "{g}" not in text
                assert 2 <= _sentences(text) <= 3, (key, variant, text, _sentences(text))
                assert text[0].isupper() or text.startswith("Аня")
                assert not any(word in text.lower() for word in forbidden), text
            assert with_addr.startswith("Аня, ")
            assert without[0].isupper()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("поздравь маму с днём рождения", "день рождения"),
        ("Поздравление с Новым годом!", "новый год"),
        ("придумай поздравление коллеге с юбилеем", "юбилей"),
        ("поздравь Аню с выпускным", "выпускной"),
        ("поздравь маму с 8 Марта", "8 марта"),
        ("поздравь папу с 23 февраля", "23 февраля"),
        ("поздравление с днём свадьбы", "свадьба"),
        ("поздравь бабушку с 1 сентября", "1 сентября"),
        ("поздравь с днём знаний", "1 сентября"),
        ("поздравь друга с днём рождения", "день рождения"),
        ("поздравь маму просто так", None),
        ("расскажи анекдот", None),
        ("", None),
        (None, None),
    ],
)
def test_detect_occasion(text, expected):
    assert detect_occasion(text) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("маму", "Мама"), ("Мама", "Мама"), ("папе", "Папа"), ("бабушку", "Бабушка"),
        ("дедушке", "Дедушка"), ("друга", "Друг"), ("подруге", "Подруга"),
        ("коллеге", "Коллега"), ("сестру", "Сестра"), ("брату", "Брат"),
        ("Аню", "Аня"), ("Ане", "Аня"), ("Аня", "Аня"), ("Машу", "Маша"),
        ("Саше", "Саша"), ("Марину", "Марина"), ("Артёма", "Артём"), ("Диме", "Дима"),
        ("любимую маму", "Мама"), ("моего друга", "Друг"), ("", None), (None, None), (42, None),
    ],
)
def test_normalize_address(value, expected):
    assert normalize_address(value) == expected


@pytest.mark.parametrize(
    ("text", "occasion", "address", "more"),
    [
        ("поздравь маму с днём рождения", "день рождения", "Мама", False),
        ("Поздравление с Новым годом!", "новый год", None, False),
        ("придумай поздравление коллеге с юбилеем", "юбилей", "Коллега", False),
        ("поздравь Аню с выпускным", "выпускной", "Аня", False),
        ("поздравь Аню", None, "Аня", False),
        ("поздравь с днём рождения маму", "день рождения", "Мама", False),
        ("поздравление для мамы с 8 марта", "8 марта", "Мама", False),
        ("поздравь папу с 23 февраля", "23 февраля", "Папа", False),
        ("поздравь друга с днём рождения", "день рождения", "Друг", False),
        ("поздравь подругу со свадьбой", "свадьба", "Подруга", False),
        ("поздравь маму просто так", None, "Мама", False),
        ("поздравь ещё раз маму с днём рождения", "день рождения", "Мама", False),
        ("поздравь меня с днём рождения", "день рождения", None, False),
        ("ещё поздравление", None, None, True),
        ("давай ещё поздравление", None, None, True),
        ("поздравление", None, None, False),
        ("поздравь", None, None, False),
    ],
)
def test_parse_congratulation(text, occasion, address, more):
    parsed = parse_congratulation(text)
    assert parsed is not None
    assert parsed == {"occasion": occasion, "address": address, "more": more}


@pytest.mark.parametrize(
    "text",
    ["", None, 42, "расскажи анекдот", "я тебя поздравляю", "поздравляю с праздником",
     "доброе утро", "спасибо"],
)
def test_parse_congratulation_returns_none_for_non_requests(text):
    assert parse_congratulation(text) is None


def test_build_congratulation_variants_and_arguments():
    first = build_congratulation("день рождения", "маму", 0)
    assert first.startswith("Мама, ") and "днём рождения" in first
    second = build_congratulation("юбилей", "Аню", 1)
    assert second.startswith("Аня, ") and "юбилеем" in second
    # разные варианты различаются
    assert len({build_congratulation("новый год", None, i) for i in range(3)}) == 3
    # None / пустой повод → универсальное поздравление
    assert "дня" in build_congratulation(None, None, 0).lower() or "настроения" in build_congratulation(None, None, 2)
    # можно передать повод словами
    assert "свадьбы" in build_congratulation("с днём свадьбы", None, 0)
    with pytest.raises(CreativeError):
        build_congratulation("полёт на Марс", None, 0)
    assert issubclass(CreativeError, ValueError)


def test_handle_congratulations_examples(monkeypatch):
    monkeypatch.setattr(creative, "RNG", random.Random(1))
    reply = handle("поздравь маму с днём рождения")
    assert reply and reply.startswith("Мама, ") and "днём рождения" in reply
    assert 2 <= _sentences(reply) <= 3

    reply = handle("поздравление с Новым годом")
    assert reply and "Новым годом" in reply and not reply.startswith("None")

    reply = handle("придумай поздравление коллеге с юбилеем")
    assert reply and reply.startswith("Коллега, ") and "юбилеем" in reply

    reply = handle("поздравь Аню с выпускным")
    assert reply and reply.startswith("Аня, ") and "выпускным" in reply


def test_handle_more_congratulation_gives_next_variant(monkeypatch):
    monkeypatch.setattr(creative, "RNG", random.Random(2))
    first = handle("поздравь маму с днём рождения")
    second = handle("ещё поздравление")
    third = handle("ещё поздравление")
    fourth = handle("ещё поздравление")
    assert first and second and third and fourth
    assert len({first, second, third}) == 3
    assert fourth == first  # три варианта по кругу
    for text in (second, third, fourth):
        assert text.startswith("Мама, ") and "днём рождения" in text


def test_handle_repeated_explicit_request_differs(monkeypatch):
    monkeypatch.setattr(creative, "RNG", random.Random(4))
    first = handle("поздравь Аню с выпускным")
    second = handle("поздравь Аню с выпускным")
    assert first and second and first != second
    # «ещё» без контекста даёт универсальное поздравление без падения
    reset_state()
    generic = handle("ещё поздравление")
    assert generic and 2 <= _sentences(generic) <= 3


def test_handle_generic_and_no_address(monkeypatch):
    monkeypatch.setattr(creative, "RNG", random.Random(3))
    generic = handle("поздравление")
    assert generic and any(generic == build_congratulation("хорошего дня", None, i) for i in range(3))
    no_addr = handle("поздравь с 8 Марта")
    assert no_addr and "8 Марта" in no_addr and not no_addr.startswith(",")


# ---------------------------------------------------------------- границы
@pytest.mark.parametrize(
    "text",
    ["", "   ", None, 42, ["хокку"], "расскажи сказку", "привет", "мне грустно",
     "что хорошего случилось сегодня?", "покажи счёт", "как моё настроение"],
)
def test_handle_foreign_phrases_return_none(text):
    assert handle(text) is None


def test_handle_accepts_now_cfg_and_never_raises(monkeypatch):
    from datetime import datetime

    assert handle("сочини хокку", now=datetime(2026, 12, 21), cfg=object()) is not None
    monkeypatch.setattr(creative, "RNG", BrokenRng())
    assert handle("сочини хокку про осень") is None
    assert handle("поздравь маму с днём рождения") is None
    assert handle(None) is None


def test_reset_state_clears_memory(monkeypatch):
    monkeypatch.setattr(creative, "RNG", random.Random(8))
    first = handle("поздравь маму с днём рождения")
    poem = handle("хокку про осень")
    assert first and poem
    reset_state()
    assert creative._STATE["last_haiku"] is None and creative._STATE["last_theme"] is None
    assert creative._STATE["cong_occasion"] is None and creative._STATE["cong_variant"] is None


def test_handle_does_not_log_user_text(caplog, monkeypatch):
    marker = "секретный-текст-поздравления-98765"
    with caplog.at_level(logging.DEBUG):
        handle(f"расскажи сказку про {marker}")
        handle("поздравь маму с днём рождения")
        handle("хокку про осень")
        monkeypatch.setattr(creative, "RNG", BrokenRng())
        reset_state()
        assert handle("сочини хокку") is None
    assert marker not in caplog.text
    assert marker not in repr(caplog.records)
