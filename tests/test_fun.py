"""Мия 3.1: шутки, цитаты, комплименты и тосты — банки, дата и handle."""
from __future__ import annotations

import logging
import random
import re
from datetime import date, datetime, timedelta

import pytest

from app.brain import fun
from app.brain.fun import (
    COMPLIMENTS,
    JOKES,
    QUOTES,
    TOASTS,
    format_quote,
    handle,
    joke_of_day,
    quote_of_day,
    random_compliment,
    random_joke,
    random_quote,
    random_toast,
)

_SENT_END_RE = re.compile(r"[.!?…]+(?:[»\"”)]+)?(?=\s|$)")


def _sentences(text: str) -> int:
    return len(_SENT_END_RE.findall(text))


# ------------------------------------------------------------------- банки
def test_banks_sizes_and_no_empty_or_duplicates():
    assert len(JOKES) >= 15
    assert len(QUOTES) >= 15
    assert len(COMPLIMENTS) >= 15
    assert len(TOASTS) >= 10
    for bank in (JOKES, COMPLIMENTS, TOASTS):
        assert all(isinstance(x, str) and x.strip() for x in bank)
        assert len(set(bank)) == len(bank)
    for quote in QUOTES:
        assert isinstance(quote, dict)
        assert quote["text"].strip() and quote["author"].strip()
    assert len({(q["text"], q["author"]) for q in QUOTES}) == len(QUOTES)
    # Разные авторы и народные мудрости — не один человек на весь банк.
    assert len({q["author"] for q in QUOTES}) >= 8


def test_every_entry_is_short_one_to_three_sentences():
    for bank in (JOKES, COMPLIMENTS, TOASTS):
        for text in bank:
            assert 1 <= _sentences(text) <= 3, (text, _sentences(text))
    for quote in QUOTES:
        formatted = format_quote(quote)
        assert 1 <= _sentences(formatted) <= 3, formatted
        assert quote["author"] in formatted and quote["text"] in formatted
        assert formatted.startswith("«") and "» — " in formatted


def test_compliments_are_not_about_appearance():
    forbidden = ("красив", "фигур", "лицо", "глаза", "волос", "вес", "стройн", "внешност")
    for text in COMPLIMENTS:
        low = text.lower()
        assert not any(word in low for word in forbidden), text


def test_all_bank_answers_are_nonempty():
    rng = random.Random(42)
    for _ in range(40):
        assert random_joke(rng) in JOKES
        assert random_compliment(rng) in COMPLIMENTS
        assert random_toast(rng) in TOASTS
        q = random_quote(rng)
        assert q.startswith("«") and "» — " in q
        assert any(q == format_quote(item) for item in QUOTES)


# -------------------------------------------------------------- случай и дата
def test_random_functions_are_deterministic_with_seeded_rng():
    for fn in (random_joke, random_compliment, random_toast, random_quote):
        assert fn(random.Random(7)) == fn(random.Random(7))
    seq1 = [random_joke(random.Random(1)) for _ in range(5)]
    seq2 = [random_joke(random.Random(1)) for _ in range(5)]
    assert seq1 == seq2


def test_joke_of_day_is_deterministic_by_date_not_time():
    morning = datetime(2026, 12, 21, 8, 0)
    late = datetime(2026, 12, 21, 23, 59)
    assert joke_of_day(morning) == joke_of_day(late) == joke_of_day(date(2026, 12, 21))
    assert joke_of_day("2026-12-21") == joke_of_day(morning)
    assert joke_of_day(morning) in JOKES
    assert quote_of_day(morning) == quote_of_day(late) == quote_of_day(date(2026, 12, 21))
    assert quote_of_day("2026-12-21T08:00:00") == quote_of_day(morning)


def test_joke_and_quote_of_day_vary_across_dates():
    start = date(2026, 12, 21)
    jokes = [joke_of_day(start + timedelta(days=i)) for i in range(10)]
    quotes = [quote_of_day(start + timedelta(days=i)) for i in range(10)]
    assert len(set(jokes)) >= 8
    assert len(set(quotes)) >= 8
    assert joke_of_day(start) != joke_of_day(start + timedelta(days=1))
    assert quote_of_day(start) != quote_of_day(start + timedelta(days=1))


def test_joke_of_day_cycles_without_crash_for_far_dates():
    for d in (date(2000, 1, 1), date(2035, 6, 15), date(1999, 12, 31)):
        assert joke_of_day(d) in JOKES
        assert quote_of_day(d).startswith("«")


def test_date_helpers_tolerate_odd_now_values():
    # сейчас/мусор не должны ронять чистые функции
    for bad in (None, "не дата", object(), [], 10 ** 30):
        assert joke_of_day(bad) in JOKES
        assert quote_of_day(bad).startswith("«")


def test_format_quote_without_author():
    assert format_quote({"text": "Просто мысль.", "author": ""}) == "«Просто мысль.»"
    assert format_quote({"text": " Мысль. ", "author": " Кто-то "}) == "«Мысль.» — Кто-то"


# --------------------------------------------------------------- handle: фразы
@pytest.mark.parametrize(
    "phrase",
    ["расскажи шутку", "Пошути!", "анекдот", "Расскажи, пожалуйста, анекдот",
     "рассмеши меня", "скажи шутку", "давай пошути"],
)
def test_handle_random_jokes(phrase, monkeypatch):
    monkeypatch.setattr(fun, "RNG", random.Random(3))
    reply = handle(phrase)
    assert reply in JOKES


@pytest.mark.parametrize(
    "phrase",
    ["скажи комплимент", "похвали меня", "Сделай комплимент, пожалуйста!",
     "комплимент", "скажи мне комплимент"],
)
def test_handle_compliments(phrase, monkeypatch):
    monkeypatch.setattr(fun, "RNG", random.Random(5))
    reply = handle(phrase)
    assert reply in COMPLIMENTS


@pytest.mark.parametrize(
    "phrase",
    ["скажи тост", "тост", "Произнеси тост!", "предложи тост", "Тост, пожалуйста"],
)
def test_handle_toasts(phrase, monkeypatch):
    monkeypatch.setattr(fun, "RNG", random.Random(9))
    reply = handle(phrase)
    assert reply in TOASTS


def test_handle_joke_of_day_uses_now():
    now = datetime(2026, 12, 21, 19, 0)
    assert handle("шутка дня", now=now) == joke_of_day(now)
    assert handle("Расскажи шутку дня!", now=now) == joke_of_day(now)
    other = datetime(2026, 12, 22, 19, 0)
    assert handle("шутка дня", now=other) != handle("шутка дня", now=now)


@pytest.mark.parametrize(
    "phrase",
    ["цитата дня", "Мудрая цитата!", "вдохнови меня", "скажи цитату дня",
     "мудрость дня", "цитата"],
)
def test_handle_quotes_are_day_deterministic(phrase):
    now = datetime(2026, 12, 21, 12, 0)
    first = handle(phrase, now=now)
    second = handle(phrase, now=now)
    assert first == second == quote_of_day(now)
    assert first.startswith("«") and "» — " in first
    assert any(first == format_quote(item) for item in QUOTES)


def test_handle_random_replies_depend_on_module_rng(monkeypatch):
    monkeypatch.setattr(fun, "RNG", random.Random(77))
    expected_joke = random_joke(random.Random(77))
    assert handle("расскажи шутку") == expected_joke
    monkeypatch.setattr(fun, "RNG", random.Random(77))
    expected_toast = random_toast(random.Random(77))
    assert handle("скажи тост") == expected_toast


@pytest.mark.parametrize(
    "phrase",
    [
        "", "   ", None, 42, ["анекдот"], "расскажи сказку", "как дела",
        "мне грустно", "похвали мой пирог", "тост с сыром", "вдохновение",
        "цитата из книги", "шутка про кота", "включи музыку",
    ],
)
def test_handle_foreign_phrases_return_none(phrase):
    assert handle(phrase) is None


def test_handle_accepts_now_cfg_and_never_raises(monkeypatch):
    assert handle("шутка дня", now=datetime(2026, 1, 1), cfg=object()) in JOKES

    class BrokenRng:
        def choice(self, seq):
            raise RuntimeError("секретный текст пользователя")

    monkeypatch.setattr(fun, "RNG", BrokenRng())
    assert handle("расскажи шутку") is None
    assert handle("скажи комплимент") is None
    assert handle(None) is None


def test_handle_never_logs_user_text(caplog):
    marker = "секретная-фраза-для-логов-98765"
    with caplog.at_level(logging.DEBUG):
        assert handle(f"расскажи шутку {marker}") is None
        assert handle("расскажи анекдот") in JOKES
        assert handle(marker) is None
    assert marker not in caplog.text
    assert marker not in repr(caplog.records)
