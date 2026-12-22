"""Тесты Мии 3.1: калькулятор дат, мировое время, праздники и погодные окна.

Везде фиксированный ``now``; сеть для погодных окон — только monkeypatch
``weather.window_answer``. Никаких реальных запросов и сна.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from app.brain import timefacts, weather
from app.brain.timefacts import (
    CITIES,
    HOLIDAYS,
    find_city,
    handle,
    holidays_on,
    next_holiday,
    upcoming_holidays,
    world_time,
)

# Понедельник, 21 декабря 2026, 14:00 — локальное наивное время.
NOW = datetime(2026, 12, 21, 14, 0)


def ask(text: Any, *, now: datetime | None = NOW, cfg: Any = None) -> str | None:
    return handle(text, now=now, cfg=cfg)


@pytest.fixture(autouse=True)
def block_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Никаких реальных HTTP-запросов: даже случайный вызов weather упадёт."""

    def deny(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("в тестах timefacts запрещены реальные сетевые запросы")

    monkeypatch.setattr(weather.requests, "get", deny)
    monkeypatch.setattr(weather.requests.Session, "request", deny)


# --------------------------------------------------------------------------- #
# калькулятор дат: «сколько дней до …»
# --------------------------------------------------------------------------- #


def test_days_until_8_march_exact() -> None:
    assert ask("сколько дней до 8 марта") == "До 8 марта 2027 года — 77 дней."


def test_days_until_new_year_phrases() -> None:
    assert ask("сколько осталось до нового года") == "До Нового года — 11 дней."
    assert ask("сколько дней до нового года") == "До Нового года — 11 дней."
    assert ask("сколько дней осталось до нового года") == "До Нового года — 11 дней."


def test_days_until_explicit_year() -> None:
    assert ask("сколько дней до 1 января 2027") == "До 1 января 2027 года — 11 дней."


def test_days_until_future_in_current_year_has_no_year_in_answer() -> None:
    assert ask("сколько дней до 25 декабря") == "До 25 декабря — 4 дня."
    assert ask("сколько дней до 1 марта") == "До 1 марта 2027 года — 70 дней."


def test_days_until_today_is_zero() -> None:
    assert ask("сколько дней до 21 декабря") == "До 21 декабря — 0 дней: это уже сегодня."


def test_days_until_explicit_past_date_says_it_passed() -> None:
    assert ask("сколько дней до 1 января 2026") == (
        "Эта дата уже прошла: 1 января 2026 года было 354 дня назад."
    )
    assert "уже прошла" in (ask("сколько дней до 8 марта 2026") or "")


def test_days_until_leap_day_without_year_picks_next_leap_year() -> None:
    assert ask("сколько дней до 29 февраля") == "До 29 февраля 2028 года — 435 дней."
    assert ask("сколько дней до 29 февраля 2028") == "До 29 февраля 2028 года — 435 дней."
    later = ask("сколько дней до 29 февраля", now=datetime(2027, 3, 1, 10, 0))
    assert later == "До 29 февраля 2028 года — 365 дней."


def test_days_until_feb_29_in_non_leap_year_explains() -> None:
    reply = ask("сколько дней до 29 февраля 2027")
    assert reply is not None
    assert "29 февраля 2027 года" in reply
    assert "не високосный" in reply


@pytest.mark.parametrize(
    "phrase",
    [
        "сколько дней до 8.03.2027",
        "сколько дней до 08.03.2027",
        "сколько дней до 8 марта 2027",
        "сколько дней до 2027-03-08",
        "сколько дней до 8.03",
        "сколько дней до 8 марта",
        "сколько дней до 8.03.27",
    ],
)
def test_days_until_accepts_date_formats(phrase: str) -> None:
    reply = ask(phrase)
    assert reply is not None and "77" in reply, reply
    assert "8 марта 2027 года" in reply


def test_days_until_relative_words() -> None:
    assert ask("сколько дней до завтра") == "До 22 декабря 2026 года — 1 день."
    assert ask("сколько дней до послезавтра") == "До 23 декабря 2026 года — 2 дня."
    reply = ask("сколько дней до вчера")
    assert reply is not None and "уже прошла" in reply and "1 день назад" in reply


def test_invalid_dates_are_friendly_messages_not_exceptions() -> None:
    for phrase in (
        "сколько дней до 32.01.2026",
        "сколько дней до 31 февраля",
        "сколько дней до 31.04.2026",
        "сколько дней до 0 января",
        "сколько дней до 1.13.2026",
    ):
        reply = ask(phrase)
        assert isinstance(reply, str), phrase
        assert "Такой даты нет" in reply, (phrase, reply)
    assert "Проверь день и месяц" in (ask("сколько дней до 31 февраля") or "")


# --------------------------------------------------------------------------- #
# «между», «через», «назад», «прошло»
# --------------------------------------------------------------------------- #


def test_days_between_without_years_uses_current_year() -> None:
    assert ask("сколько дней между 1 января и 9 мая") == (
        "Между 1 января и 9 мая — 128 дней."
    )


def test_days_between_without_years_rolls_second_date_to_next_year() -> None:
    assert ask("сколько дней между 25 декабря и 10 января") == (
        "Между 25 декабря 2026 года и 10 января 2027 года — 16 дней."
    )


def test_days_between_explicit_years_and_leap_year() -> None:
    assert ask("сколько дней между 1 января 2028 и 1 марта 2028") == (
        "Между 1 января 2028 года и 1 марта 2028 года — 60 дней."
    )
    assert ask("сколько дней между 1 января 2027 и 9 мая 2027") == (
        "Между 1 января 2027 года и 9 мая 2027 года — 128 дней."
    )


def test_days_between_accepts_ot_do_and_swaps_reversed_dates() -> None:
    assert ask("сколько дней от 1 января до 9 мая") == (
        "Между 1 января и 9 мая — 128 дней."
    )
    assert ask("сколько дней между 9 мая 2027 и 1 января 2027") == (
        "Между 1 января 2027 года и 9 мая 2027 года — 128 дней."
    )


def test_days_between_missing_year_takes_year_from_the_other_date() -> None:
    assert ask("сколько дней между 25 декабря 2026 и 10 января") == (
        "Между 25 декабря 2026 года и 10 января 2027 года — 16 дней."
    )
    assert ask("сколько дней между 25 декабря и 10 января 2027") == (
        "Между 25 декабря 2026 года и 10 января 2027 года — 16 дней."
    )


def test_days_between_invalid_date_is_friendly() -> None:
    reply = ask("сколько дней между 31 февраля и 1 марта")
    assert reply is not None and "Такой даты нет" in reply


def test_date_in_10_days_exact() -> None:
    assert ask("какая дата через 10 дней") == (
        "Через 10 дней будет 31 декабря 2026 года, четверг."
    )
    assert ask("какое число будет через 10 дней") == (
        "Через 10 дней будет 31 декабря 2026 года, четверг."
    )


def test_date_5_days_ago_exact() -> None:
    assert ask("какая дата была 5 дней назад") == (
        "5 дней назад было 16 декабря 2026 года, среда."
    )
    assert ask("какая дата была пять дней назад") == (
        "5 дней назад было 16 декабря 2026 года, среда."
    )


def test_date_shift_words_weeks_and_year_rollover() -> None:
    assert ask("какая дата через неделю") == (
        "Через 7 дней будет 28 декабря 2026 года, понедельник."
    )
    assert ask("какая дата через десять дней") == (
        "Через 10 дней будет 31 декабря 2026 года, четверг."
    )
    assert ask("какая дата через 1 день") == (
        "Через 1 день будет 22 декабря 2026 года, вторник."
    )
    reply = ask("какая дата через 20 дней")
    assert reply is not None and "10 января 2027 года" in reply and "воскресенье" in reply


def test_days_since_september_first_exact() -> None:
    assert ask("сколько дней прошло с 1 сентября") == (
        "С 1 сентября прошло 111 дней."
    )
    assert ask("сколько прошло с 1 сентября") == (
        "С 1 сентября прошло 111 дней."
    )
    assert ask("сколько дней прошло с 01.09.2026") == (
        "С 1 сентября 2026 года прошло 111 дней."
    )


def test_days_since_leap_day_and_future_date() -> None:
    assert ask("сколько дней прошло с 29 февраля") == (
        "С 29 февраля 2024 года прошло 1026 дней."
    )
    reply = ask("сколько дней прошло с 1 января 2027")
    assert reply is not None and "ещё впереди" in reply and "11 дней" in reply


def test_days_since_today_is_zero() -> None:
    assert ask("сколько дней прошло с 21 декабря") == (
        "21 декабря — это сегодня: 0 дней."
    )


def test_days_ago_with_named_date() -> None:
    assert ask("сколько дней назад было 1 сентября") == (
        "1 сентября было 111 дней назад."
    )
    assert ask("сколько дней назад было 8 марта") == "8 марта было 288 дней назад."
    assert ask("сколько дней назад был 1 января 2026") == (
        "1 января 2026 года было 354 дня назад."
    )


# --------------------------------------------------------------------------- #
# день недели
# --------------------------------------------------------------------------- #


def test_weekday_historical_date() -> None:
    assert ask("какой день недели был 9 мая 1945") == "9 мая 1945 года — среда."
    assert ask("какой день недели был 31 декабря 1999") == (
        "31 декабря 1999 года — пятница."
    )


def test_weekday_explicit_year() -> None:
    assert ask("какой день недели 1 сентября 2026") == (
        "1 сентября 2026 года — вторник."
    )


def test_weekday_without_year_uses_current_year() -> None:
    assert ask("какой день недели 1 сентября") == "1 сентября 2026 года — вторник."
    assert ask("какой день недели был 1 сентября") == (
        "1 сентября 2026 года — вторник."
    )


def test_weekday_without_year_future_uses_nearest_future() -> None:
    assert ask("какой день недели будет 1 сентября") == (
        "1 сентября 2027 года — среда."
    )


def test_weekday_relative_today() -> None:
    assert ask("какой день недели сегодня") == "21 декабря 2026 года — понедельник."


def test_weekday_invalid_date_is_friendly() -> None:
    reply = ask("какой день недели был 31.02.2026")
    assert reply is not None and "Такой даты нет" in reply


# --------------------------------------------------------------------------- #
# возраст
# --------------------------------------------------------------------------- #


def test_age_exact_phrases() -> None:
    assert ask("сколько мне лет, если я родился 14 марта 1990") == "Тебе 36 лет."
    assert ask("сколько лет человеку, родившемуся 14.03.1990") == (
        "Человеку, родившемуся 14 марта 1990 года, — 36 лет."
    )


def test_age_iso_birth_date() -> None:
    assert ask("сколько лет человеку, родившемуся 1990-03-14") == (
        "Человеку, родившемуся 14 марта 1990 года, — 36 лет."
    )


def test_age_birthday_today_and_tomorrow() -> None:
    assert ask("сколько мне лет, если я родился 21 декабря 2000") == "Тебе 26 лет."
    assert ask("сколько мне лет, если я родился 22 декабря 2000") == "Тебе 25 лет."
    assert ask(
        "сколько мне лет, если я родился 22 декабря 2000", now=datetime(2026, 12, 22, 8, 0)
    ) == "Тебе 26 лет."


def test_age_feb_29_counts_from_march_first_in_non_leap_year() -> None:
    phrase = "сколько мне лет, если я родился 29 февраля 2000"
    assert ask(phrase, now=datetime(2026, 2, 28, 12, 0)) == "Тебе 25 лет."
    assert ask(phrase, now=datetime(2026, 3, 1, 12, 0)) == "Тебе 26 лет."


@pytest.mark.parametrize(
    ("birth", "years", "expected"),
    [
        ("2025-12-21", 1, "Тебе 1 год."),
        ("2024-12-21", 2, "Тебе 2 года."),
        ("2001-12-21", 5, "Тебе 25 лет."),
    ],
)
def test_age_plural_forms(birth: str, years: int, expected: str) -> None:
    reply = ask(f"сколько лет человеку, родившемуся {birth}")
    assert reply is not None
    assert expected.split(" ", 1)[1] in reply, (reply, years)


def test_age_future_birth_or_missing_year_is_friendly() -> None:
    future = ask("сколько мне лет, если я родился 14 марта 2030")
    assert future is not None and "в будущем" in future
    no_year = ask("сколько мне лет, если я родился 14 марта")
    assert no_year is not None and "нужен год рождения" in no_year
    invalid = ask("сколько лет человеку, родившемуся 31.02.1990")
    assert invalid is not None and "Такой даты нет" in invalid


# --------------------------------------------------------------------------- #
# мировое время: фиксированные стандартные смещения UTC
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("который час в Токио", "В Токио сейчас 03:00 (UTC+9)."),
        ("сколько времени в Нью-Йорке", "В Нью-Йорке сейчас 13:00 (UTC-5)."),
        ("время в Лондоне", "В Лондоне сейчас 18:00 (UTC+0)."),
        ("который час в Москве", "В Москве сейчас 21:00 (UTC+3)."),
        ("сколько времени в Дели", "В Дели сейчас 23:30 (UTC+5:30)."),
        ("сколько времени в Сиднее", "В Сиднее сейчас 04:00 (UTC+10)."),
        ("который час в Сан-Франциско", "В Сан-Франциско сейчас 10:00 (UTC-8)."),
        ("который час в Рио-де-Жанейро", "В Рио-де-Жанейро сейчас 15:00 (UTC-3)."),
        ("который час в Стамбуле", "В Стамбуле сейчас 21:00 (UTC+3)."),
        ("который час в Пекине", "В Пекине сейчас 02:00 (UTC+8)."),
        ("Который час в Токио?", "В Токио сейчас 03:00 (UTC+9)."),
        (
            "Скажи, пожалуйста, который час в Токио",
            "В Токио сейчас 03:00 (UTC+9).",
        ),
        ("сколько времени сейчас в Токио", "В Токио сейчас 03:00 (UTC+9)."),
        ("который сейчас час в Токио", "В Токио сейчас 03:00 (UTC+9)."),
    ],
)
def test_world_time_with_aware_utc_now(phrase: str, expected: str) -> None:
    aware = datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)
    assert ask(phrase, now=aware) == expected


def test_world_time_naive_now_is_treated_as_system_local() -> None:
    naive = datetime(2026, 12, 21, 14, 0)
    utc = naive.astimezone(timezone.utc)
    tokyo = (utc + timedelta(hours=9)).strftime("%H:%M")
    assert ask("который час в Токио", now=naive) == f"В Токио сейчас {tokyo} (UTC+9)."


@pytest.mark.parametrize(
    "phrase",
    [
        "который час",
        "сколько времени",
        "который сейчас час",
        "который час в Атлантиде",
        "сколько времени в Марселе",
        "время в пути",
        "сколько времени в неделе",
    ],
)
def test_world_time_not_ours_or_unknown_city_returns_none(phrase: str) -> None:
    aware = datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)
    assert ask(phrase, now=aware) is None


def test_cities_table_has_standard_offsets_without_dst() -> None:
    assert len(CITIES) >= 30
    expected = {
        "Москва": 3.0,
        "Лондон": 0.0,
        "Париж": 1.0,
        "Берлин": 1.0,
        "Рим": 1.0,
        "Мадрид": 1.0,
        "Нью-Йорк": -5.0,
        "Чикаго": -6.0,
        "Денвер": -7.0,
        "Лос-Анджелес": -8.0,
        "Сан-Франциско": -8.0,
        "Токио": 9.0,
        "Пекин": 8.0,
        "Шанхай": 8.0,
        "Сингапур": 8.0,
        "Сеул": 9.0,
        "Дубай": 4.0,
        "Дели": 5.5,
        "Сидней": 10.0,
        "Мельбурн": 10.0,
        "Каир": 2.0,
        "Стамбул": 3.0,
        "Киев": 2.0,
        "Минск": 3.0,
        "Алматы": 5.0,
        "Тбилиси": 4.0,
        "Ереван": 4.0,
        "Баку": 4.0,
        "Рио-де-Жанейро": -3.0,
    }
    for city, offset in expected.items():
        assert CITIES[city] == offset, city


def test_find_city_and_world_time_helpers() -> None:
    assert find_city("Нью-Йорке") == "Нью-Йорк"
    assert find_city("в токио") == "Токио"
    assert find_city("Атлантида") is None
    aware = datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)
    assert world_time("Токио", now=aware) == "В Токио сейчас 03:00 (UTC+9)."
    assert world_time("Атлантида", now=aware) is None


def test_world_time_docstring_declares_fixed_offsets_without_dst() -> None:
    doc = timefacts.__doc__ or ""
    assert "zoneinfo" in doc and "tzdata" in doc
    assert "фиксированные" in doc.lower() and "летнее время" in doc.lower()


# --------------------------------------------------------------------------- #
# календарь праздников
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("month", "day", "needle"),
    [
        (1, 1, "Новый год"),
        (1, 7, "Рождество"),
        (2, 23, "День защитника Отечества"),
        (3, 8, "Международный женский день"),
        (5, 1, "Праздник Весны и Труда"),
        (5, 9, "День Победы"),
        (6, 12, "День России"),
        (11, 4, "День народного единства"),
        (12, 31, "Канун Нового года"),
        (3, 1, "Всемирный день кошек"),
        (10, 1, "Международный день музыки"),
        (10, 4, "Всемирный день животных"),
        (11, 20, "Всемирный день ребёнка"),
        (12, 21, "День рождения Мии"),
    ],
)
def test_holidays_table_has_expected_dates(month: int, day: int, needle: str) -> None:
    names = holidays_on(date(2026, month, day))
    assert any(needle in name for name in names), (month, day, names)
    assert HOLIDAYS[(month, day)] == tuple(names)


def test_holidays_on_regular_day_is_empty() -> None:
    assert holidays_on(date(2026, 12, 22)) == []
    assert holidays_on(datetime(2026, 12, 22, 12, 0)) == []
    assert holidays_on(date(2026, 12, 21)) == ["День рождения Мии (3.1)"]


def test_upcoming_holidays_and_next_holiday_helpers() -> None:
    assert upcoming_holidays(date(2026, 12, 28), 7) == [
        (date(2026, 12, 31), ["Канун Нового года"]),
        (date(2027, 1, 1), ["Новый год"]),
    ]
    assert upcoming_holidays(date(2026, 12, 22), 7) == []
    assert next_holiday(date(2026, 12, 21)) == (
        date(2026, 12, 21),
        ["День рождения Мии (3.1)"],
    )
    assert next_holiday(date(2026, 12, 21), include_today=False) == (
        date(2026, 12, 31),
        ["Канун Нового года"],
    )


def test_holiday_today_birthday_exact() -> None:
    assert ask("какой сегодня праздник") == (
        "Сегодня, 21 декабря: День рождения Мии (3.1)."
    )
    assert ask("что празднуют сегодня") == (
        "Сегодня, 21 декабря: День рождения Мии (3.1)."
    )
    assert ask("какие праздники сегодня") == (
        "Сегодня, 21 декабря: День рождения Мии (3.1)."
    )


def test_holiday_today_none_reports_nearest() -> None:
    reply = ask("какой сегодня праздник", now=datetime(2026, 12, 22, 9, 0))
    assert reply == (
        "Сегодня в моём календаре праздников нет. "
        "Ближайший — 31 декабря 2026 года: Канун Нового года (через 9 дней)."
    )


def test_holiday_tomorrow_none_reports_nearest() -> None:
    reply = ask("какие праздники завтра")
    assert reply == (
        "Завтра, 22 декабря, в моём календаре праздников нет. "
        "Ближайший — 31 декабря 2026 года: Канун Нового года (через 10 дней)."
    )
    tomorrow = ask("какие праздники завтра", now=datetime(2026, 12, 20, 9, 0))
    assert tomorrow == "Завтра, 21 декабря: День рождения Мии (3.1)."


def test_holiday_after_tomorrow() -> None:
    reply = ask("какие праздники послезавтра", now=datetime(2026, 12, 19, 9, 0))
    assert reply == "Послезавтра, 21 декабря: День рождения Мии (3.1)."


def test_holiday_this_week_current_window() -> None:
    assert ask("какие праздники на этой неделе") == (
        "На этой неделе: 21 декабря — День рождения Мии (3.1)."
    )
    assert ask("какие праздники на неделе") == (
        "На этой неделе: 21 декабря — День рождения Мии (3.1)."
    )


def test_holiday_this_week_crosses_new_year() -> None:
    reply = ask("какие праздники на этой неделе", now=datetime(2026, 12, 28, 10, 0))
    assert reply == (
        "На этой неделе: 31 декабря — Канун Нового года; "
        "1 января 2027 года — Новый год."
    )


def test_holiday_this_week_none_reports_nearest() -> None:
    reply = ask("какие праздники на этой неделе", now=datetime(2026, 12, 8, 10, 0))
    assert reply == (
        "На этой неделе в моём календаре праздников нет. "
        "Ближайший — 21 декабря 2026 года: День рождения Мии (3.1) (через 13 дней)."
    )


def test_holiday_nearest_includes_today() -> None:
    assert ask("какой ближайший праздник") == (
        "Ближайший праздник — сегодня, 21 декабря: День рождения Мии (3.1)."
    )


def test_holiday_next_is_strictly_after_today() -> None:
    assert ask("когда следующий праздник") == (
        "Следующий праздник — 31 декабря 2026 года: Канун Нового года (через 10 дней)."
    )
    assert ask("какой следующий праздник") == (
        "Следующий праздник — 31 декабря 2026 года: Канун Нового года (через 10 дней)."
    )


def test_holiday_nearest_from_regular_day() -> None:
    reply = ask("какой ближайший праздник", now=datetime(2026, 12, 22, 12, 0))
    assert reply == (
        "Ближайший праздник — 31 декабря 2026 года: Канун Нового года (через 9 дней)."
    )


def test_holiday_year_rollover() -> None:
    new_year_eve = datetime(2026, 12, 31, 12, 0)
    assert ask("какой сегодня праздник", now=new_year_eve) == (
        "Сегодня, 31 декабря: Канун Нового года."
    )
    assert ask("какой ближайший праздник", now=new_year_eve) == (
        "Ближайший праздник — сегодня, 31 декабря: Канун Нового года."
    )
    assert ask("когда следующий праздник", now=new_year_eve) == (
        "Следующий праздник — 1 января 2027 года: Новый год (через 1 день)."
    )
    assert ask("какой сегодня праздник", now=datetime(2027, 1, 1, 0, 5)) == (
        "Сегодня, 1 января: Новый год."
    )


@pytest.mark.parametrize(
    ("day", "needle"),
    [
        (datetime(2026, 3, 8, 12, 0), "Международный женский день"),
        (datetime(2026, 2, 23, 12, 0), "День защитника Отечества"),
        (datetime(2026, 5, 9, 12, 0), "День Победы"),
        (datetime(2026, 11, 4, 12, 0), "День народного единства"),
        (datetime(2027, 1, 7, 12, 0), "Рождество"),
        (datetime(2026, 3, 1, 12, 0), "Всемирный день кошек"),
        (datetime(2026, 10, 1, 12, 0), "Международный день музыки"),
        (datetime(2026, 10, 4, 12, 0), "Всемирный день животных"),
        (datetime(2026, 11, 20, 12, 0), "Всемирный день ребёнка"),
    ],
)
def test_holiday_today_for_various_dates(day: datetime, needle: str) -> None:
    reply = ask("какой сегодня праздник", now=day)
    assert reply is not None and needle in reply, (day, reply)


# --------------------------------------------------------------------------- #
# погодные окна через handle (сеть только фейковая/monkeypatch)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "phrase",
    [
        "когда лучше выйти гулять",
        "когда не будет дождя",
        "есть ли сухое окно",
        "погодное окно",
        "когда можно погулять",
        "когда лучше выйти на прогулку",
        "когда будет сухо",
        "в какое время лучше гулять",
        "Скажи, когда лучше выйти гулять?",
    ],
)
def test_weather_window_phrases_call_window_answer(
    phrase: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, int]] = []

    def fake_window_answer(city: str = "", hours: int = 3, **kwargs: Any) -> str:
        calls.append((city, hours))
        return "В Москве лучшее окно для прогулки: с 14:00 до 17:00, облачно, вероятность осадков до 20%."

    monkeypatch.setattr(weather, "window_answer", fake_window_answer)
    reply = ask(phrase)
    assert reply == (
        "В Москве лучшее окно для прогулки: с 14:00 до 17:00, облачно, "
        "вероятность осадков до 20%."
    )
    assert calls == [("Москва", 3)], phrase


def test_weather_window_uses_city_from_cfg_and_parses_hours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, int]] = []

    def fake_window_answer(city: str = "", hours: int = 3, **kwargs: Any) -> str:
        calls.append((city, hours))
        return f"Окно для {city} на {hours} ч."

    monkeypatch.setattr(weather, "window_answer", fake_window_answer)
    assert ask("есть ли сухое окно", cfg=SimpleNamespace(city="Казань")) == "Окно для Казань на 3 ч."
    assert ask("есть ли сухое окно на 4 часа", cfg={"city": "Сочи"}) == "Окно для Сочи на 4 ч."
    assert ask("когда лучше выйти гулять", cfg=None) == "Окно для Москва на 3 ч."
    assert ask("погодное окно", cfg={"city": ""}) == "Окно для Москва на 3 ч."
    assert calls == [("Казань", 3), ("Сочи", 4), ("Москва", 3), ("Москва", 3)]


def test_weather_window_error_becomes_friendly_text(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> str:
        raise weather.WeatherError(
            "не удалось связаться с сервисом погоды (прогноз) — проверь интернет-соединение"
        )

    monkeypatch.setattr(weather, "window_answer", boom)
    reply = ask("когда лучше выйти гулять")
    assert reply is not None
    assert reply.startswith("Не получилось проверить погодное окно:")
    assert "связаться с сервисом погоды" in reply


def test_weather_window_unexpected_error_is_friendly_and_not_leaked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("секретные-данные")

    monkeypatch.setattr(weather, "window_answer", boom)
    reply = ask("есть ли сухое окно")
    assert reply is not None
    assert "Не получилось проверить погодное окно" in reply
    assert "секретные-данные" not in reply


def test_weather_disabled_in_cfg_returns_note_without_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("нельзя звать weather.window_answer при weather_enabled=False")

    monkeypatch.setattr(weather, "window_answer", forbidden)
    cfg = SimpleNamespace(city="Казань", weather_enabled=False)
    assert ask("когда лучше выйти гулять", cfg=cfg) == "Погода сейчас отключена в настройках."


def test_non_weather_phrases_do_not_touch_weather(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("погода не должна вызываться для этой фразы")

    monkeypatch.setattr(weather, "window_answer", forbidden)
    aware = datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)
    assert ask("сколько дней до 8 марта") == "До 8 марта 2027 года — 77 дней."
    assert ask("который час в Токио", now=aware) == "В Токио сейчас 03:00 (UTC+9)."
    assert ask("какой сегодня праздник") == (
        "Сегодня, 21 декабря: День рождения Мии (3.1)."
    )


# --------------------------------------------------------------------------- #
# устойчивость handle
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "phrase",
    [
        "",
        "   ",
        "привет",
        "какая сегодня дата",
        "какой сегодня день",
        "расскажи о погоде",
        "2+2",
        "сколько дней до",
        "какой день недели",
        "сколько мне лет",
        "ляля тополя",
        None,
        42,
        ["сколько дней до 8 марта"],
    ],
)
def test_handle_returns_none_for_foreign_or_incomplete_phrases(phrase: Any) -> None:
    assert ask(phrase) is None


@pytest.mark.parametrize(
    "phrase",
    [
        "сколько дней до 99.99.9999",
        "какая дата через 999999999999 дней",
        "сколько дней между и и",
        "который час в Нью-Йорк",
        "какие праздники в космосе",
        "сколько дней до 29.02.0001",
    ],
)
def test_handle_never_raises_on_weird_input(phrase: str) -> None:
    reply = handle(phrase, now=NOW)
    assert reply is None or isinstance(reply, str)


def test_handle_does_not_log_user_text(caplog: pytest.LogCaptureFixture) -> None:
    secret = "секретный_токен_12345"
    with caplog.at_level(logging.DEBUG, logger="timefacts"):
        handle(f"сколько дней до 8 марта {secret}", now=NOW)
        handle(f"какой день недели был 9 мая 1945 {secret}", now=NOW)
        handle(f"{secret} привет", now=NOW)
        handle(f"который час в {secret}", now=NOW)
    assert secret not in caplog.text
    assert caplog.text == "" or secret not in caplog.text


def test_handle_works_without_now_and_cfg() -> None:
    reply = handle("сколько дней до 8 марта")
    assert reply is not None and "8 марта" in reply
    reply = handle("какой сегодня праздник", cfg=None)
    assert reply is not None
