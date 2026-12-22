"""Мия 3.1: рандомайзер — монетка, кубики, число, выбор. Без сети."""
from __future__ import annotations

import random
import re

import pytest

from app.brain import randomizer as rz
from app.brain.randomizer import (
    RandomizerError,
    choose_option,
    coin_side,
    flip_coin,
    format_dice,
    handle,
    parse_choices,
    parse_coin,
    parse_dice,
    parse_range,
    random_number,
    roll_dice,
    roll_die,
)


class StubRng:
    """Детерминированная заглушка random.Random."""

    def __init__(self, ints=(), choice_index=0, randrange_value=0):
        self.ints = list(ints)
        self.choice_index = choice_index
        self.randrange_value = randrange_value
        self.calls = []

    def randint(self, low, high):
        self.calls.append(("randint", low, high))
        if self.ints:
            return self.ints.pop(0)
        return low

    def choice(self, seq):
        self.calls.append(("choice", list(seq)))
        return seq[self.choice_index % len(seq)]

    def randrange(self, stop):
        self.calls.append(("randrange", stop))
        return self.randrange_value


# --------------------------------------------------------------- монетка
def test_coin_side_uses_rng_and_returns_heads_or_tails():
    assert coin_side(StubRng(randrange_value=0)) == "Орёл"
    assert coin_side(StubRng(randrange_value=1)) == "Решка"
    assert flip_coin(StubRng(randrange_value=0)) == "Орёл!"
    assert flip_coin(StubRng(randrange_value=1)) == "Решка!"


def test_coin_side_seeded_is_always_one_of_two():
    for seed in range(30):
        rng = random.Random(seed)
        assert coin_side(rng) in {"Орёл", "Решка"}
        assert flip_coin(rng) in {"Орёл!", "Решка!"}


@pytest.mark.parametrize(
    "text",
    ["брось монетку", "Подбрось монету!", "кинь монетку, пожалуйста", "Орёл или решка?", "  МОНЕТКА  "],
)
def test_parse_coin_accepts_phrases(text):
    assert parse_coin(text) is True


@pytest.mark.parametrize("text", ["брось кубик", "привет", "", None, 42, "монетка в кармане"])
def test_parse_coin_rejects_other_phrases(text):
    assert parse_coin(text) is False


# ----------------------------------------------------------------- кубики
def test_roll_die_range_and_injection():
    stub = StubRng(ints=[4])
    assert roll_die(6, stub) == 4
    assert stub.calls == [("randint", 1, 6)]
    for seed in range(20):
        rng = random.Random(seed)
        assert 1 <= roll_die(20, rng) <= 20
    assert roll_die(6) in range(1, 7)


def test_roll_dice_returns_values_and_validates():
    stub = StubRng(ints=[2, 5])
    assert roll_dice(2, 6, stub) == [2, 5]
    assert stub.calls == [("randint", 1, 6), ("randint", 1, 6)]
    for seed in range(10):
        values = roll_dice(2, 6, random.Random(seed))
        assert len(values) == 2 and all(1 <= v <= 6 for v in values)
    for count in (0, -1, 11, 100):
        with pytest.raises(RandomizerError):
            roll_dice(count)
    for sides in (0, 1, 1001):
        with pytest.raises(RandomizerError):
            roll_dice(1, sides)
    with pytest.raises(ValueError):
        roll_dice("2")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("брось кубик", (1, 6)),
        ("кинь кубик!", (1, 6)),
        ("Брось, пожалуйста, два кубика", (2, 6)),
        ("кинь 2 кубика", (2, 6)),
        ("брось три кубика", (3, 6)),
        ("подбрось игральный кубик", (1, 6)),
        ("брось кости", (1, 6)),
        ("брось d20", (1, 20)),
        ("кубик d20", (1, 20)),
        ("кинь d100", (1, 100)),
        ("d6", (1, 6)),
        ("брось кубик d20", (1, 20)),
        ("брось 20 кубиков", (20, 6)),
    ],
)
def test_parse_dice_variants(text, expected):
    assert parse_dice(text) == expected


@pytest.mark.parametrize("text", ["брось монетку", "привет", "", None, 42, "кубик льда", "d"])
def test_parse_dice_rejects_other_phrases(text):
    assert parse_dice(text) is None


def test_format_dice_single_two_and_many():
    assert format_dice([4]) == "Выпало 4."
    assert format_dice([17], 20) == "Выпало 17 (d20)."
    two = format_dice([3, 5])
    assert "3" in two and "5" in two and "Сумма: 8" in two
    many = format_dice([1, 2, 3])
    assert "1, 2, 3" in many and "Сумма: 6" in many
    with pytest.raises(RandomizerError):
        format_dice([])


# ---------------------------------------------------------- случайное число
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("случайное число от 1 до 100", (1, 100)),
        ("Загадай число от 10 до 20!", (10, 20)),
        ("загадай мне число от -5 до 5", (-5, 5)),
        ("случайное число от 7 до 7 включительно", (7, 7)),
        ("дай случайное число от 100 до 1", (100, 1)),
        ("выбери число от 3 до 9", (3, 9)),
    ],
)
def test_parse_range_variants(text, expected):
    assert parse_range(text) == expected


@pytest.mark.parametrize(
    "text",
    ["привет", "", None, 42, "от 1 до 100", "загадай загадку", "число от 1.5 до 3", "случайное число от 1"],
)
def test_parse_range_rejects_other_phrases(text):
    assert parse_range(text) is None


def test_random_number_inclusive_bounds_and_injection():
    stub = StubRng(ints=[15])
    assert random_number(10, 20, stub) == 15
    assert stub.calls == [("randint", 10, 20)]
    assert random_number(7, 7, StubRng(ints=[7])) == 7
    for seed in range(30):
        assert 10 <= random_number(10, 20, random.Random(seed)) <= 20
        assert -3 <= random_number(-3, 3, random.Random(seed)) <= 3
    with pytest.raises(RandomizerError):
        random_number(10, 5)
    with pytest.raises(RandomizerError):
        random_number("1", 5)  # type: ignore[arg-type]


# ------------------------------------------------------------------ выбор
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("выбери из пицца, суши, паста", ["пицца", "суши", "паста"]),
        ("Выбери одно из: пицца, суши или паста!", ["пицца", "суши", "паста"]),
        ("жребий: пицца или суши", ["пицца", "суши"]),
        ("жребий: «пицца», «суши» или «паста»", ["пицца", "суши", "паста"]),
        ("выбери из: пицца или суши?", ["пицца", "суши"]),
        ("выбери: чай, кофе", ["чай", "кофе"]),
        ("выбери из вариантов: да, нет, может быть", ["да", "нет", "может быть"]),
        ("выбери одно из пицца, суши, паста", ["пицца", "суши", "паста"]),
        ("выбери из пицца, или суши", ["пицца", "суши"]),
        ("выбери из пицца", ["пицца"]),
        ("жребий", []),
    ],
)
def test_parse_choices_variants(text, expected):
    assert parse_choices(text) == expected


@pytest.mark.parametrize(
    "text",
    ["привет", "", None, 42, "выбери мне музыку", "выбери приложение", "какой-то текст"],
)
def test_parse_choices_rejects_other_phrases(text):
    assert parse_choices(text) is None


def test_choose_option_uses_rng_and_validates():
    stub = StubRng(choice_index=1)
    assert choose_option(["пицца", "суши", "паста"], stub) == "суши"
    assert stub.calls == [("choice", ["пицца", "суши", "паста"])]
    with pytest.raises(RandomizerError):
        choose_option(["пицца"])
    with pytest.raises(RandomizerError):
        choose_option([])
    with pytest.raises(RandomizerError):
        choose_option(["  ", ""])


# ----------------------------------------------------------------- handle
def test_handle_coin(monkeypatch):
    monkeypatch.setattr(rz, "RNG", StubRng(randrange_value=0))
    assert handle("Брось монетку!") == "Орёл!"
    monkeypatch.setattr(rz, "RNG", StubRng(randrange_value=1))
    assert handle("подбрось монету, пожалуйста") == "Решка!"


def test_handle_dice_single_two_d20_and_errors(monkeypatch):
    monkeypatch.setattr(rz, "RNG", random.Random(7))
    one = handle("кинь кубик")
    assert re.fullmatch(r"Выпало [1-6]\.", one)
    two = handle("брось два кубика")
    nums = [int(n) for n in re.findall(r"\d+", two)]
    assert len(nums) == 3 and all(1 <= n <= 6 for n in nums[:2]) and nums[2] == nums[0] + nums[1]
    assert "Сумма" in two
    d20 = handle("брось d20")
    m = re.search(r"Выпало (\d+) \(d20\)\.", d20)
    assert m and 1 <= int(m.group(1)) <= 20
    bad = handle("брось d1")
    assert bad and "d2" in bad and "d1000" in bad
    assert handle("брось d1001")
    assert handle("брось 20 кубиков")


def test_handle_number(monkeypatch):
    monkeypatch.setattr(rz, "RNG", StubRng(ints=[42, 42]))
    assert handle("случайное число от 1 до 100") == "Случайное число: 42."
    assert handle("Загадай число от 10 до 20!") == "Случайное число: 42."
    inverted = handle("случайное число от 10 до 5")
    assert inverted and "нижняя" in inverted.lower()
    for seed in range(10):
        monkeypatch.setattr(rz, "RNG", random.Random(seed))
        reply = handle("загадай число от 10 до 20")
        assert 10 <= int(re.search(r"\d+", reply).group()) <= 20


def test_handle_choice_and_invalid_choice(monkeypatch):
    monkeypatch.setattr(rz, "RNG", StubRng(choice_index=1))
    assert handle("выбери из пицца, суши, паста") == "Мой выбор: суши."
    monkeypatch.setattr(rz, "RNG", StubRng(choice_index=0))
    assert handle("жребий: пицца или суши") == "Мой выбор: пицца."
    hint = handle("выбери из пицца")
    assert hint and "два варианта" in hint.lower()


@pytest.mark.parametrize(
    "text",
    ["", "   ", None, 123, ["брось монетку"], "расскажи шутку", "какая погода", "привет"],
)
def test_handle_returns_none_for_foreign_or_empty(text):
    assert handle(text) is None


def test_handle_accepts_now_cfg_and_never_raises(monkeypatch):
    from datetime import datetime

    assert handle("брось монетку", now=datetime(2026, 12, 21, 12, 0), cfg=object()) in {"Орёл!", "Решка!"}

    class BrokenRng:
        def randint(self, *a, **k):
            raise RuntimeError("секретный текст")

    monkeypatch.setattr(rz, "RNG", BrokenRng())
    assert handle("брось кубик") is None
    assert handle("привет") is None


def test_handle_does_not_log_user_text(caplog):
    import logging

    marker = "секретный-запрос-выбора-98765"
    with caplog.at_level(logging.DEBUG):
        assert handle(f"выбери из {marker}, другой") is not None
    assert marker not in caplog.text
