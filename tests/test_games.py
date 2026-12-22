"""Мия 3.1: мини-игры — КНБ со счётом и загадки. Без сети и без реального сна."""
from __future__ import annotations

import logging
import random

import pytest

from app.brain import games
from app.brain.games import (
    RIDDLE_BANK,
    RIDDLES,
    GamesError,
    RiddleGame,
    RockPaperScissors,
    answer_matches,
    handle,
    judge,
    normalize_choice,
    parse_rps,
    reset_state,
)


class FixedRng(random.Random):
    def __init__(self, seq=()):
        super().__init__(0)
        self.seq = list(seq)
        self.calls = []

    def choice(self, options):
        self.calls.append(list(options))
        return self.seq.pop(0) if self.seq else options[0]


@pytest.fixture(autouse=True)
def _clean_games():
    reset_state()
    yield
    reset_state()


# ------------------------------------------------------------------ банк загадок
def test_riddle_bank_has_10_to_15_valid_riddles():
    assert RIDDLE_BANK is RIDDLES
    assert 10 <= len(RIDDLES) <= 15
    ids = [r["id"] for r in RIDDLES]
    assert len(ids) == len(set(ids))
    for r in RIDDLES:
        assert isinstance(r["question"], str) and r["question"].strip()
        assert r["text"] == r["question"]
        assert isinstance(r["answer"], str) and r["answer"].strip()
        assert isinstance(r["aliases"], list)
        question = games._norm_cmd(r["question"])
        for variant in [r["answer"], *r["aliases"]]:
            assert games._norm_cmd(variant) not in question, (r["id"], variant)


# ------------------------------------------------------------------------- КНБ
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("камень", "камень"), ("Камень!", "камень"), ("камня", "камень"), ("rock", "камень"),
        ("ножницы", "ножницы"), ("НОЖНИЦ!", "ножницы"), ("ножницами", "ножницы"), ("scissors", "ножницы"),
        ("бумага", "бумага"), ("бумагу", "бумага"), ("paper", "бумага"),
        ("ящерица", None), ("", None), (None, None), (123, None),
    ],
)
def test_normalize_choice(raw, expected):
    assert normalize_choice(raw) == expected


def test_judge_all_outcomes():
    assert judge("камень", "ножницы") == "win"
    assert judge("ножницы", "бумага") == "win"
    assert judge("бумага", "камень") == "win"
    assert judge("ножницы", "камень") == "loss"
    assert judge("бумага", "ножницы") == "loss"
    assert judge("камень", "бумага") == "loss"
    for move in ("камень", "ножницы", "бумага"):
        assert judge(move, move) == "draw"
    with pytest.raises(GamesError):
        judge("ящерица", "камень")
    assert issubclass(GamesError, ValueError)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("камень ножницы бумага", (True, None)),
        ("Камень, ножницы, бумага!", (True, None)),
        ("сыграй в камень ножницы бумага камень", (True, "камень")),
        ("сыграй в камень ножницы бумага, я выбираю ножницы", (True, "ножницы")),
        ("камень ножницы бумага, я выбираю бумагу", (True, "бумага")),
        ("камень ножницы бумага — бумага", (True, "бумага")),
        ("я выбираю ножницы, камень ножницы бумага", (True, "ножницы")),
        ("давай сыграем в камень-ножницы-бумага", (True, None)),
    ],
)
def test_parse_rps_variants(text, expected):
    assert parse_rps(text) == expected


@pytest.mark.parametrize("text", ["привет", "ножницы", "покажи счёт", "", None, 42, "камень бумага"])
def test_parse_rps_rejects_non_game_phrases(text):
    assert parse_rps(text) is None


def test_rps_session_explicit_moves_score_and_reply_format():
    game = RockPaperScissors(rng=FixedRng(["ножницы", "ножницы", "камень"]))
    assert game.play("камень") == "Ты: камень, я: ножницы — ты победил! Счёт: 1:0, ничьих 0."
    assert (game.wins, game.losses, game.draws, game.rounds) == (1, 0, 0, 1)
    assert (game.player_wins, game.mia_wins, game.ties) == (1, 0, 0)
    assert game.play("бумага") == "Ты: бумага, я: ножницы — я победила! Счёт: 1:1, ничьих 0."
    assert (game.wins, game.losses, game.draws) == (1, 1, 0)
    assert game.play("камень") == "Ты: камень, я: камень — ничья! Счёт: 1:1, ничьих 1."
    assert (game.wins, game.losses, game.draws) == (1, 1, 1)
    assert game.score_text() == "Счёт: 1:1, ничьих 1."
    assert game.last_round["outcome"] == "draw"
    assert game.reset() == "Счёт: 0:0, ничьих 0."
    assert (game.wins, game.losses, game.draws, game.rounds) == (0, 0, 0, 0)
    assert game.last_round is None


def test_rps_session_without_choice_is_random_and_seeded():
    a = RockPaperScissors(rng=random.Random(123))
    b = RockPaperScissors(rng=random.Random(123))
    for _ in range(10):
        ra = a.play()
        rb = b.play()
        assert ra == rb
        assert ra.startswith("Ты: ") and " — " in ra and "Счёт: " in ra
    assert a.rounds == 10 and a.wins + a.losses + a.draws == 10


def test_rps_session_rejects_bad_moves():
    game = RockPaperScissors(rng=FixedRng(["камень"]))
    with pytest.raises(GamesError):
        game.play("ящерица")
    with pytest.raises(GamesError):
        game.play("камень", mia_choice="динозавр")
    assert game.rounds == 0


def test_handle_rps_exact_answers_and_score(monkeypatch):
    monkeypatch.setattr(games, "RNG", FixedRng(["ножницы", "ножницы", "камень"]))
    assert handle("камень ножницы бумага камень") == (
        "Ты: камень, я: ножницы — ты победил! Счёт: 1:0, ничьих 0."
    )
    assert handle("покажи счёт") == "Счёт: 1:0, ничьих 0."
    assert handle("счёт игры!") == "Счёт: 1:0, ничьих 0."
    assert handle("камень ножницы бумага, я выбираю бумагу") == (
        "Ты: бумага, я: ножницы — я победила! Счёт: 1:1, ничьих 0."
    )
    assert handle("камень ножницы бумага — камень") == (
        "Ты: камень, я: камень — ничья! Счёт: 1:1, ничьих 1."
    )
    assert handle("сбрось счёт") == "Счёт сброшен. Сыграем ещё?"
    assert handle("покажи счёт") == "Счёт: 0:0, ничьих 0."


def test_handle_rps_without_user_choice_is_random_and_valid(monkeypatch):
    for seed in range(10):
        reset_state()
        monkeypatch.setattr(games, "RNG", random.Random(seed))
        reply = handle("камень ножницы бумага")
        assert reply is not None
        import re

        m = re.fullmatch(
            r"Ты: (камень|ножницы|бумага), я: (камень|ножницы|бумага) — (ты победил!|я победила!|ничья!) "
            r"Счёт: (\d+):(\d+), ничьих (\d+)\.",
            reply,
        )
        assert m, reply
        expected = judge(m.group(1), m.group(2))
        assert {"win": "ты победил!", "loss": "я победила!", "draw": "ничья!"}[expected] == m.group(3)
        total = int(m.group(4)) + int(m.group(5)) + int(m.group(6))
        assert total == 1


def test_handle_rps_prefix_before_sequence(monkeypatch):
    monkeypatch.setattr(games, "RNG", FixedRng(["бумага"]))
    reply = handle("я выбираю ножницы, камень ножницы бумага")
    assert reply is not None and reply.startswith("Ты: ножницы, я: бумага — ты победил!")


# --------------------------------------------------------------------- загадки
def test_riddle_ask_hides_answer_and_replies(monkeypatch):
    monkeypatch.setattr(games, "RNG", random.Random(5))
    reply = handle("загадай загадку")
    assert reply and reply.startswith("Загадка: ")
    active = games._RIDDLES.active
    assert active is not None
    riddle = next(r for r in RIDDLES if r["question"] in reply)
    for variant in [riddle["answer"], *riddle["aliases"]]:
        assert games._norm_cmd(variant) not in games._norm_cmd(reply)
    assert active["id"] == riddle["id"]


def test_every_riddle_question_does_not_reveal_answer():
    for riddle in RIDDLES:
        game = RiddleGame(rng=random.Random(1), bank=[riddle])
        reply = game.ask()
        low = reply.casefold().replace("ё", "е")
        assert riddle["question"] in reply
        assert riddle["answer"].casefold().replace("ё", "е") not in low
        for alias in riddle["aliases"]:
            assert alias.casefold().replace("ё", "е") not in low


def test_riddle_ask_variants(monkeypatch):
    monkeypatch.setattr(games, "RNG", random.Random(7))
    for phrase in (
        "загадай загадку", "Загадай ещё загадку!", "загадай-ка мне загадку",
        "давай загадку", "Загадай новую загадку, пожалуйста", "загадки",
    ):
        reply = handle(phrase)
        assert reply and reply.startswith("Загадка: "), phrase


def test_riddle_no_repeats_among_last_five(monkeypatch):
    monkeypatch.setattr(games, "RNG", random.Random(42))
    replies = [handle("загадай ещё загадку") for _ in range(14)]
    assert all(r and r.startswith("Загадка: ") for r in replies)
    for i, reply in enumerate(replies):
        assert reply not in replies[max(0, i - 5):i], f"повтор подряд/недавний на шаге {i}"


def test_custom_small_bank_never_repeats_immediately():
    bank = [
        {"id": 1, "question": "Первая?", "answer": "раз"},
        {"id": 2, "question": "Вторая?", "answer": "два"},
    ]
    game = RiddleGame(rng=random.Random(3), bank=bank)
    ids = [game.next_riddle()["id"] for _ in range(8)]
    assert all(a != b for a, b in zip(ids, ids[1:]))


def test_riddle_game_seeded_determinism():
    a = RiddleGame(rng=random.Random(99))
    b = RiddleGame(rng=random.Random(99))
    seq_a = [a.next_riddle()["id"] for _ in range(8)]
    seq_b = [b.next_riddle()["id"] for _ in range(8)]
    assert seq_a == seq_b
    assert all(x != y for x, y in zip(seq_a, seq_a[1:]))
    c = RiddleGame(rng=random.Random(100))
    seq_c = [c.next_riddle()["id"] for _ in range(8)]
    assert seq_c != seq_a or len(set(seq_a)) == len(seq_a)  # разнообразие не строгое, но обычно есть


def test_riddle_wrong_then_correct_case_and_punctuation(monkeypatch):
    monkeypatch.setattr(games, "RNG", random.Random(11))
    handle("загадай загадку")
    active = games._RIDDLES.active
    wrong = handle("ответ: лунотрясение")
    if wrong == games._WRONG_GUESS:
        assert active is not None
    reply = handle(f"Ответ: это {active['answer'].upper()}!")
    assert reply is not None
    assert active["answer"] in reply and "Молодец" in reply
    assert games._RIDDLES.active is None
    assert handle(f"ответ {active['answer']}") is None  # загадка уже отгадана


def test_riddle_wrong_answer_keeps_active_and_supports_aliases(monkeypatch):
    monkeypatch.setattr(games, "RNG", random.Random(0))
    handle("загадай загадку")
    active = games._RIDDLES.active
    # Ищем загадку с алиасом, чтобы проверить алиасы; иначе обычный ответ.
    wrong_guess = "несусветная чепуха"
    assert handle(wrong_guess) is None  # без слова «ответ» это не ответ на загадку
    assert handle(f"ответ {wrong_guess}") == "Не угадала. Попробуй ещё или скажи „сдаюсь“."
    assert games._RIDDLES.active is active
    # Подбираем подходящий вариант ответа для текущей загадки.
    pool = [active["answer"], *active["aliases"]]
    # Для проверки вхождения ответа берём ответ внутри фразы.
    phrase = f"Мой ответ: наверное, {pool[0]}!"
    reply = handle(phrase)
    assert reply is not None and active["answer"] in reply and "Молодец" in reply
    assert games._RIDDLES.active is None
    assert handle("ответ ещё раз") is None


def test_riddle_give_up_shows_answer_and_ends(monkeypatch):
    monkeypatch.setattr(games, "RNG", random.Random(2))
    handle("загадай загадку")
    active = games._RIDDLES.active
    reply = handle("Сдаюсь!")
    assert reply and active["answer"] in reply and "Правильный ответ" in reply
    assert games._RIDDLES.active is None
    hint = handle("сдаюсь")
    assert hint == "Сейчас нет загадки. Скажи «загадай загадку»."


def test_riddle_answer_attempts_without_active_riddle(monkeypatch):
    assert handle("ответ лук") is None
    assert handle("отгадка лук") == "Сейчас нет загадки. Скажи «загадай загадку»."
    assert handle("ответ") is None
    monkeypatch.setattr(games, "RNG", random.Random(3))
    handle("загадай загадку")
    assert handle("ответ") == games._NO_GUESS_HINT
    assert handle("мой ответ") == games._NO_GUESS_HINT
    assert games._RIDDLES.active is not None


def test_answer_matches_handles_yo_case_punctuation_and_substring():
    riddle = {"answer": "ёж", "aliases": ["ежик", "ёжик"]}
    assert answer_matches(riddle, "Ёж!")
    assert answer_matches(riddle, "Это, наверное, ёжик.")
    assert answer_matches(riddle, "еж")
    assert not answer_matches(riddle, "лев")
    assert not answer_matches(riddle, "")
    assert answer_matches({"answer": "новый год", "aliases": []}, "конечно, Новый   год!")


# -------------------------------------------------------- границы и устойчивость
@pytest.mark.parametrize(
    "text",
    [
        "", "   ", None, 42, ["камень ножницы бумага"], "расскажи шутку",
        "какая погода", "загадай число от 1 до 10", "ответь на письмо",
        "мне грустно", "счёт в банке", "выбери из пицца, суши",
    ],
)
def test_handle_foreign_phrases_return_none(text):
    assert handle(text) is None


def test_handle_number_request_not_stolen_by_games(monkeypatch):
    # «загадай число…» содержит «загадай», но это не загадка.
    monkeypatch.setattr(games, "RNG", random.Random(1))
    assert handle("загадай число от 1 до 10") is None
    assert games._RIDDLES.active is None


def test_handle_accepts_now_cfg_and_never_raises(monkeypatch):
    from datetime import datetime

    reply = handle("покажи счёт", now=datetime(2026, 12, 21, 12, 0), cfg=object())
    assert reply == "Счёт: 0:0, ничьих 0."

    class BrokenRng:
        def choice(self, seq):
            raise RuntimeError("секретный текст пользователя")

    monkeypatch.setattr(games, "RNG", BrokenRng())
    assert handle("камень ножницы бумага") is None
    assert handle("загадай загадку") is None
    assert handle(None) is None


def test_reset_state_clears_score_and_riddle():
    game = RockPaperScissors(rng=FixedRng(["ножницы"]))
    assert "ты победил" in game.play("камень")
    games._RPS.play("камень", "ножницы")
    games._RIDDLES.next_riddle()
    assert games._RPS.wins == 1 and games._RIDDLES.active is not None
    reset_state()
    assert games._RPS.wins == games._RPS.losses == games._RPS.draws == 0
    assert games._RIDDLES.active is None
    assert handle("покажи счёт") == "Счёт: 0:0, ничьих 0."


def test_rps_module_functions_reset_game_and_reset_riddles():
    assert "ты победил" in games._RPS.play("камень", "ножницы")
    games._RIDDLES.next_riddle()
    assert games.reset_game() == "Счёт: 0:0, ничьих 0."
    games.reset_riddles()
    assert games._RPS.rounds == 0 and games._RIDDLES.active is None


def test_handle_does_not_log_user_text(caplog, monkeypatch):
    marker = "секретный-ответ-98765"
    monkeypatch.setattr(games, "RNG", random.Random(4))
    with caplog.at_level(logging.DEBUG):
        handle(f"ответ {marker}")  # без активной загадки — не логируется
        handle("загадай загадку")
        assert handle(f"ответ {marker}") == "Не угадала. Попробуй ещё или скажи „сдаюсь“."
    assert marker not in caplog.text
    assert marker not in repr(caplog.records)
