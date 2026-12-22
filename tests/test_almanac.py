"""Тесты Мии 3.2 (app/brain/almanac.py): календарь, луна, встреча в городах,
праздники месяца, восход/закат и погодный совет.

Везде фиксированный ``now``; сеть только фейковая (monkeypatch
``weather.sun_answer`` / ``weather.get_weather``), autouse-фикстура запрещает
реальные HTTP-запросы.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from app.brain import almanac, weather
from app.brain.almanac import (
    MOON_PHASE_NAMES,
    SYNODIC_MONTH,
    AlmanacError,
    advice_from_weather,
    city_time,
    handle,
    holidays_in_month,
    meeting_answer,
    month_calendar,
    month_holidays_answer,
    moon_phase,
)

# Понедельник, 21 декабря 2026, 14:00 — локальное наивное время.
NOW = datetime(2026, 12, 21, 14, 0)
UTC = timezone.utc


def ask(text: Any, *, now: Any = NOW, cfg: Any = None) -> str | None:
    return handle(text, now=now, cfg=cfg)


def sentence_count(text: str) -> int:
    return len(re.findall(r"[.!?](?=\s|$)", text))


@pytest.fixture(autouse=True)
def isolated_almanac(monkeypatch: pytest.MonkeyPatch):
    """Чистый кэш и запрет реальной сети на каждый тест."""
    weather.clear_cache()

    def deny(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("в тестах almanac запрещены реальные сетевые запросы")

    monkeypatch.setattr(weather.requests, "get", deny)
    monkeypatch.setattr(weather.requests.Session, "request", deny)
    yield
    weather.clear_cache()


def sample_data(
    *,
    city: str = "Москва",
    temp: float | None = -4.2,
    feels: float | None = -8.1,
    wind: float | None = 4.5,
    description: str = "облачно",
    code: int | None = 3,
    prob: int | None = 20,
    tmin: float | None = -6.0,
    tmax: float | None = -1.0,
) -> dict[str, Any]:
    return {
        "city": city,
        "country": "Россия",
        "current": {
            "temp": temp,
            "feels_like": feels,
            "humidity": 78,
            "wind_speed": wind,
            "description": description,
            "code": code,
            "time": "2026-12-21T13:30",
        },
        "daily": [
            {
                "date": "2026-12-21",
                "description": description,
                "code": code,
                "tmin": tmin,
                "tmax": tmax,
                "precipitation_probability": prob,
                "sunrise": "2026-12-21T08:57",
                "sunset": "2026-12-21T15:57",
            }
        ],
        "updated": "2026-12-21T14:00:00+03:00",
        "source": "open-meteo.com",
    }


# --------------------------------------------------------------------------- #
# 1. календарь месяца
# --------------------------------------------------------------------------- #


def test_month_calendar_december_2026_grid_and_today_mark() -> None:
    text = month_calendar(2026, 12, today=date(2026, 12, 21))
    lines = text.splitlines()
    assert lines[0] == "Декабрь 2026"
    assert lines[1].split() == ["нед", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    rows = [line.split() for line in lines[2:]]
    assert [row[0] for row in rows] == ["49", "50", "51", "52", "53"]
    assert rows[0][1:] == ["1", "2", "3", "4", "5", "6"]
    assert rows[1][1:] == ["7", "8", "9", "10", "11", "12", "13"]
    assert rows[2][1:] == ["14", "15", "16", "17", "18", "19", "20"]
    assert rows[3][1:] == ["[21]", "22", "23", "24", "25", "26", "27"]
    assert rows[4][1:] == ["28", "29", "30", "31"]
    assert len(lines) == 7
    assert all(line == line.rstrip() for line in lines)
    assert "[21]" in text


def test_month_calendar_iso_weeks_first_column_is_two_digits() -> None:
    text = month_calendar(2027, 1)
    lines = text.splitlines()
    assert lines[0] == "Январь 2027"
    rows = [line.split() for line in lines[2:]]
    assert rows[0] == ["53", "1", "2", "3"]  # 1 января 2027 — пятница, ISO-неделя 53
    assert rows[1][1:] == ["4", "5", "6", "7", "8", "9", "10"]


def test_month_calendar_marks_today_only_in_its_month() -> None:
    assert "[" not in month_calendar(2027, 1, today=date(2026, 12, 21))
    assert "[" not in month_calendar(2026, 12, today=None)
    assert "[ 1]" in month_calendar(2026, 12, today=date(2026, 12, 1))
    assert "[31]" in month_calendar(2026, 12, today=date(2026, 12, 31))
    assert "[ 5]" in month_calendar(2026, 12, today=date(2026, 12, 5))


def test_month_calendar_leap_february() -> None:
    leap = month_calendar(2028, 2, today=date(2028, 2, 29))
    assert leap.splitlines()[0] == "Февраль 2028"
    assert "[29]" in leap
    normal = month_calendar(2027, 2)
    assert "29" not in [token for line in normal.splitlines()[2:] for token in line.split()]


@pytest.mark.parametrize(
    ("year", "month"),
    [(2026, 0), (2026, 13), (2026, -1), (1800, 1), (9999, 12), (None, 1), (2026, "12")],
)
def test_month_calendar_invalid_month_or_year_raises_almanac_error(
    year: Any, month: Any
) -> None:
    with pytest.raises(AlmanacError):
        month_calendar(year, month)


@pytest.mark.parametrize(
    ("phrase", "title", "today_marked"),
    [
        ("покажи календарь на декабрь 2026", "Декабрь 2026", True),
        ("календарь на январь", "Январь 2027", False),
        ("календарь на следующий месяц", "Январь 2027", False),
        ("календарь на этот месяц", "Декабрь 2026", True),
        ("календарь на прошлый месяц", "Ноябрь 2026", False),
        ("календарь", "Декабрь 2026", True),
        ("А календарь на март 2027?", "Март 2027", False),
        ("покажи календарь на декабре 2026", "Декабрь 2026", True),
        ("календарь на январь 2026", "Январь 2026", False),
    ],
)
def test_handle_calendar_phrases(phrase: str, title: str, today_marked: bool) -> None:
    reply = ask(phrase)
    assert reply is not None
    assert reply.splitlines()[0] == title
    assert ("[21]" in reply) is today_marked


def test_calendar_default_year_rolls_forward_but_explicit_year_kept() -> None:
    assert (ask("календарь на январь") or "").startswith("Январь 2027")
    assert (ask("календарь на декабрь") or "").startswith("Декабрь 2026")
    assert (ask("календарь на декабрь 2025") or "").startswith("Декабрь 2025")
    reply = ask("календарь на следующий месяц", now=datetime(2026, 12, 31, 23, 0))
    assert reply is not None and reply.startswith("Январь 2027")


@pytest.mark.parametrize(
    ("phrase", "needle"),
    [
        ("календарь на 13 месяц 2026", "Такого месяца нет"),
        ("календарь на 0 месяц", "Такого месяца нет"),
        ("календарь на декабрь 1800", "вне допустимого диапазона"),
        ("календарь на декабрь 99999", "вне допустимого диапазона"),
        ("календарь на декабрь 3000", "вне допустимого диапазона"),
        ("календарь на абвгд", "Не поняла месяц"),
    ],
)
def test_handle_calendar_invalid_month_or_year_message(phrase: str, needle: str) -> None:
    reply = ask(phrase)
    assert reply is not None and needle in reply


@pytest.mark.parametrize(
    "phrase",
    ["какое сегодня число", "какая сегодня дата", "какой сегодня день", "какой день недели"],
)
def test_calendar_does_not_hijack_plain_date_questions(phrase: str) -> None:
    assert ask(phrase) is None


# --------------------------------------------------------------------------- #
# 2. фаза луны (приблизительно, ±1 день)
# --------------------------------------------------------------------------- #


def test_moon_phase_names_list_matches_contract() -> None:
    assert MOON_PHASE_NAMES == (
        "новолуние",
        "растущий серп",
        "первая четверть",
        "растущая луна",
        "полнолуние",
        "убывающая луна",
        "последняя четверть",
        "убывающий серп",
    )
    assert SYNODIC_MONTH == 29.530588853
    doc = almanac.__doc__ or ""
    assert "±1 день" in doc or "± 1 день" in doc


def test_moon_phase_reference_new_moon_zero() -> None:
    fraction, illumination, name = moon_phase(datetime(2000, 1, 6, 18, 14, tzinfo=UTC))
    assert fraction == pytest.approx(0.0, abs=1e-9)
    assert illumination == pytest.approx(0.0, abs=0.01)
    assert name == "новолуние"


@pytest.mark.parametrize(
    ("offset_days", "expected_fraction", "expected_illum", "expected_name"),
    [
        (SYNODIC_MONTH * 0.125, 0.125, 14.6, "растущий серп"),
        (SYNODIC_MONTH * 0.25, 0.25, 50.0, "первая четверть"),
        (SYNODIC_MONTH * 0.375, 0.375, 85.4, "растущая луна"),
        (SYNODIC_MONTH * 0.5, 0.5, 100.0, "полнолуние"),
        (SYNODIC_MONTH * 0.625, 0.625, 85.4, "убывающая луна"),
        (SYNODIC_MONTH * 0.75, 0.75, 50.0, "последняя четверть"),
        (SYNODIC_MONTH * 0.875, 0.875, 14.6, "убывающий серп"),
    ],
)
def test_moon_phase_eight_phases_around_synodic_month(
    offset_days: float, expected_fraction: float, expected_illum: float, expected_name: str
) -> None:
    reference = datetime(2000, 1, 6, 18, 14, tzinfo=UTC)
    moment = reference + timedelta(days=offset_days)
    fraction, illumination, name = moon_phase(moment)
    assert fraction == pytest.approx(expected_fraction, abs=1e-3)
    assert illumination == pytest.approx(expected_illum, abs=0.2)
    assert name == expected_name


def test_moon_phase_is_periodic_with_synodic_month() -> None:
    moment = datetime(2026, 12, 21, 11, 0, tzinfo=UTC)
    first = moon_phase(moment)
    second = moon_phase(moment + timedelta(days=SYNODIC_MONTH))
    assert second[0] == pytest.approx(first[0], abs=1e-6)
    assert second[1] == pytest.approx(first[1], abs=1e-3)
    assert second[2] == first[2]


def test_moon_phase_known_date_values() -> None:
    fraction, illumination, name = moon_phase(datetime(2026, 12, 21, 11, 0, tzinfo=UTC))
    assert fraction == pytest.approx(0.4068, abs=1e-3)
    assert illumination == pytest.approx(91.7, abs=0.05)
    assert name == "растущая луна"
    for month_day, expected_name in [
        ((12, 9), "новолуние"),
        ((12, 17), "первая четверть"),
        ((12, 4), "убывающий серп"),
        ((12, 27), "убывающая луна"),
    ]:
        moment = datetime(2026, month_day[0], month_day[1], 12, 0, tzinfo=UTC)
        assert moon_phase(moment)[2] == expected_name


def test_moon_phase_ranges_over_a_month() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for day in range(0, 40):
        fraction, illumination, name = moon_phase(start + timedelta(days=day, hours=7))
        assert 0.0 <= fraction < 1.0
        assert 0.0 <= illumination <= 100.0
        assert name in MOON_PHASE_NAMES


def test_moon_phase_naive_treated_as_local_system_time() -> None:
    naive = datetime(2026, 12, 21, 14, 0)
    known_utc = datetime(2026, 12, 21, 11, 0, tzinfo=UTC)  # 14:00 в Москве (UTC+3)
    assert moon_phase(naive) == moon_phase(known_utc)


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("какая сегодня луна?", "Сейчас растущая луна, освещённость 91.7%."),
        ("фаза луны", "Сейчас растущая луна, освещённость 91.7%."),
        ("какая луна сегодня", "Сейчас растущая луна, освещённость 91.7%."),
        ("фаза луны 21 декабря 2026", "21 декабря 2026 года — растущая луна, освещённость 91.2%."),
        ("растущая или убывающая луна?", "Луна растущая: растущая луна, освещённость 91.7%."),
    ],
)
def test_handle_moon_phrases(phrase: str, expected: str) -> None:
    assert ask(phrase) == expected


def test_handle_moon_other_dates_and_formats() -> None:
    assert ask("фаза луны 9 декабря 2026") == (
        "9 декабря 2026 года — новолуние, освещённость 0.0%."
    )
    assert ask("фаза луны 17.12.2026") == (
        "17 декабря 2026 года — первая четверть, освещённость 55.8%."
    )
    assert ask("фаза луны 2026-12-27") == (
        "27 декабря 2026 года — убывающая луна, освещённость 89.1%."
    )
    tomorrow = datetime(2026, 12, 22, 12, 0)
    _, illum, name = moon_phase(tomorrow)
    assert ask("фаза луны завтра") == f"22 декабря 2026 года — {name}, освещённость {illum}%."


def test_handle_moon_waxing_and_waning_direction() -> None:
    reference = datetime(2000, 1, 6, 18, 14, tzinfo=UTC)
    first_quarter = reference + timedelta(days=SYNODIC_MONTH * 0.25)
    reply = ask("растущая или убывающая луна?", now=first_quarter)
    assert reply is not None and reply.startswith("Луна растущая:")
    assert "первая четверть" in reply and "50.0%" in reply

    last_quarter = reference + timedelta(days=SYNODIC_MONTH * 0.75)
    reply = ask("растущая или убывающая луна?", now=last_quarter)
    assert reply is not None and reply.startswith("Луна убывающая:")
    assert "последняя четверть" in reply

    waxing_crescent = reference + timedelta(days=3)
    assert "растущий серп" in (ask("какая сегодня луна?", now=waxing_crescent) or "")

    waning_crescent = reference + timedelta(days=26)
    reply = ask("какая сегодня луна?", now=waning_crescent)
    assert reply is not None and "убывающий серп" in reply


def test_handle_moon_full_and_new_moon_direction_wording() -> None:
    reference = datetime(2000, 1, 6, 18, 14, tzinfo=UTC)
    full = reference + timedelta(days=SYNODIC_MONTH * 0.5)
    reply = ask("растущая или убывающая луна?", now=full)
    assert reply == (
        "Сейчас полнолуние, освещённость 100.0%. После него луна начнёт убывать."
    )
    reply = ask("растущая или убывающая луна?", now=reference)
    assert reply == (
        "Сейчас новолуние, освещённость 0.0%. После него луна начнёт расти."
    )


def test_handle_moon_invalid_date_is_friendly() -> None:
    reply = ask("фаза луны 31 февраля 2026")
    assert reply is not None and "Такой даты нет" in reply


@pytest.mark.parametrize(
    "phrase",
    ["расскажи про луну", "луна", "какая сегодня погода", "привет", "убывающая луна"],
)
def test_moon_does_not_hijack_foreign_phrases(phrase: str) -> None:
    assert ask(phrase) is None


# --------------------------------------------------------------------------- #
# 3. время встречи между городами
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("source", "time_text", "target", "expected"),
    [
        ("Москва", "15:00", "Токио", ("21:00", 0)),
        ("Москва", "18:00", "Нью-Йорк", ("10:00", 0)),
        ("Москва", "02:00", "Нью-Йорк", ("18:00", -1)),
        ("Москва", "18:00", "Токио", ("00:00", 1)),
        ("Лондон", "10:00", "Москва", ("13:00", 0)),
        ("Дели", "10:00", "Лондон", ("04:30", 0)),
        ("Токио", "10:00", "Москва", ("04:00", 0)),
        ("Токио", "10:00", "Лос-Анджелес", ("17:00", -1)),
        ("Лос-Анджелес", "10:00", "Токио", ("03:00", 1)),
        ("Москва", "15:00", "Москва", ("15:00", 0)),
        ("Сидней", "09:00", "Лондон", ("23:00", -1)),
    ],
)
def test_city_time_converts_with_standard_offsets_and_day_shift(
    source: str, time_text: str, target: str, expected: tuple[str, int]
) -> None:
    assert city_time(source, time_text, target) == expected


@pytest.mark.parametrize(
    ("source", "time_text", "target"),
    [
        ("Атлантида", "10:00", "Москва"),
        ("Москва", "10:00", "Атлантида"),
        ("Москва", "25:00", "Токио"),
        ("Москва", "12:60", "Токио"),
        ("Москва", "скоро", "Токио"),
        ("", "10:00", "Токио"),
    ],
)
def test_city_time_unknown_city_or_time_returns_none(
    source: str, time_text: str, target: str
) -> None:
    assert city_time(source, time_text, target) is None


def test_meeting_answer_text_and_suffixes() -> None:
    assert meeting_answer("Москва", "15:00", "Токио") == (
        "Если в Москве 15:00, то в Токио 21:00 (UTC+9)."
    )
    assert meeting_answer("Москва", "18:00", "Токио") == (
        "Если в Москве 18:00, то в Токио 00:00 (+1 день, UTC+9)."
    )
    assert meeting_answer("Москва", "02:00", "Нью-Йорк") == (
        "Если в Москве 02:00, то в Нью-Йорке 18:00 (-1 день, UTC-5)."
    )
    assert meeting_answer("Дели", "10:00", "Лондон") == (
        "Если в Дели 10:00, то в Лондоне 04:30 (UTC+0)."
    )
    assert meeting_answer("Атлантида", "10:00", "Москва") is None


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        (
            "во сколько в Токио, если в Москве 15:00?",
            "Если в Москве 15:00, то в Токио 21:00 (UTC+9).",
        ),
        (
            "который час будет в Нью-Йорке, когда в Москве 18:00?",
            "Если в Москве 18:00, то в Нью-Йорке 10:00 (UTC-5).",
        ),
        (
            "если в Лондоне 10:00, сколько в Москве?",
            "Если в Лондоне 10:00, то в Москве 13:00 (UTC+3).",
        ),
        (
            "во сколько в Токио, если в Москве 18:00?",
            "Если в Москве 18:00, то в Токио 00:00 (+1 день, UTC+9).",
        ),
        (
            "во сколько в Лос-Анджелесе, если в Токио 10:00?",
            "Если в Токио 10:00, то в Лос-Анджелесе 17:00 (-1 день, UTC-8).",
        ),
        (
            "когда в Москве 15:00, который час в Токио?",
            "Если в Москве 15:00, то в Токио 21:00 (UTC+9).",
        ),
    ],
)
def test_handle_meeting_phrases(phrase: str, expected: str) -> None:
    assert ask(phrase) == expected


def test_handle_meeting_accepts_dot_time_and_aliases() -> None:
    assert ask("если в Лондоне 10.30, сколько в Москве?") == (
        "Если в Лондоне 10:30, то в Москве 13:30 (UTC+3)."
    )
    assert ask("во сколько в Токио, если в Нью-Йорке 12:00?") == (
        "Если в Нью-Йорке 12:00, то в Токио 02:00 (+1 день, UTC+9)."
    )


def test_handle_call_time_uses_cfg_city() -> None:
    assert ask("во сколько позвонить в Токио, чтобы там было 10:00?") == (
        "Чтобы в Токио было 10:00, в Москве должно быть 04:00 (UTC+3)."
    )
    assert ask(
        "во сколько позвонить в Токио, чтобы там было 10:00?",
        cfg=SimpleNamespace(city="Казань"),
    ) == "Чтобы в Токио было 10:00, в Казани должно быть 04:00 (UTC+3)."
    assert ask("во сколько позвонить в Нью-Йорк, чтобы там было 10:00?") == (
        "Чтобы в Нью-Йорке было 10:00, в Москве должно быть 18:00 (UTC+3)."
    )


def test_handle_meeting_missing_time_gets_friendly_clarification() -> None:
    reply = ask("во сколько в Токио, если в Москве?")
    assert reply is not None and "Не поняла время" in reply and "ЧЧ:ММ" in reply
    reply = ask("во сколько позвонить в Токио, чтобы там было?")
    assert reply is not None and "Не поняла время" in reply


@pytest.mark.parametrize(
    "phrase",
    [
        "который час в Токио",
        "сколько времени в Нью-Йорке",
        "время в Лондоне",
        "который час",
        "во сколько в Атлантиде, если в Москве 15:00?",
        "привет в Москве 15:00",
    ],
)
def test_meeting_does_not_hijack_world_time_or_unknown_city(phrase: str) -> None:
    # Для «во сколько в Атлантиде…» известен только один город — не наша пара.
    assert ask(phrase) is None


# --------------------------------------------------------------------------- #
# 4. восход/закат в handle (weather.sun_answer подменяется)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("phrase", "cfg", "expected_city"),
    [
        ("когда сегодня восход и закат в Москве?", None, "Москва"),
        ("во сколько закат?", None, "Москва"),
        ("долгота дня", SimpleNamespace(city="Казань"), "Казань"),
        ("сколько сегодня световой день?", {"city": "Сочи"}, "Сочи"),
        ("во сколько восход в Токио?", SimpleNamespace(city="Казань"), "Токио"),
    ],
)
def test_sun_phrases_delegate_to_weather_sun_answer(
    phrase: str,
    cfg: Any,
    expected_city: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_sun_answer(city: str = "", **kwargs: Any) -> str:
        calls.append(city)
        return f"В {city}: восход и закат."

    monkeypatch.setattr(weather, "sun_answer", fake_sun_answer)
    assert ask(phrase, cfg=cfg) == f"В {expected_city}: восход и закат."
    assert calls == [expected_city]


def test_sun_phrases_weather_error_becomes_friendly(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> str:
        raise weather.WeatherError("не удалось связаться с сервисом погоды (восход и закат)")

    monkeypatch.setattr(weather, "sun_answer", boom)
    reply = ask("во сколько закат?")
    assert reply is not None
    assert reply.startswith("Не получилось узнать время восхода и заката:")
    assert "связаться с сервисом погоды" in reply


def test_sun_phrases_unexpected_error_is_friendly_without_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("секретные-данные")

    monkeypatch.setattr(weather, "sun_answer", boom)
    reply = ask("долгота дня")
    assert reply is not None and "Не получилось узнать время восхода и заката" in reply
    assert "секретные-данные" not in reply


def test_sun_disabled_in_cfg_does_not_call_weather(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("нельзя звать weather.sun_answer при weather_enabled=False")

    monkeypatch.setattr(weather, "sun_answer", forbidden)
    cfg = SimpleNamespace(city="Казань", weather_enabled=False)
    assert ask("во сколько закат?", cfg=cfg) == "Погода сейчас отключена в настройках."


# --------------------------------------------------------------------------- #
# 5. погодный совет
# --------------------------------------------------------------------------- #


def test_advice_cold_dry_general_exact() -> None:
    text = advice_from_weather(sample_data())
    assert text == (
        "В Москве сейчас -4°, ощущается как -8°, облачно. "
        "Зонт, скорее всего, не понадобится: вероятность осадков 20%. "
        "По ощущениям -8° — советую тёплую куртку и шапку."
    )
    assert sentence_count(text) == 3


def test_advice_rain_warm_wind_exact() -> None:
    data = sample_data(
        city="Казань", temp=21.0, feels=22.0, wind=12.0,
        description="небольшой дождь", code=61, prob=80, tmax=23.0, tmin=17.0,
    )
    text = advice_from_weather(data)
    assert text == (
        "В Казани сейчас 21°, ощущается как 22°, небольшой дождь. "
        "Зонт сегодня пригодится: ожидается небольшой дождь, вероятность осадков 80%. "
        "По ощущениям 22° — советую футболку и лёгкую одежду; "
        "ветер 12 м/с, так что не помешает ветрозащита."
    )
    assert sentence_count(text) == 3
    lower = text.lower()
    assert "None" not in text
    for word in ("врач", "лекарств", "гарант", "обязательно"):
        assert word not in lower


def test_advice_umbrella_focus_has_two_sentences() -> None:
    text = advice_from_weather(sample_data(), focus="umbrella")
    assert text == (
        "Зонт, скорее всего, не понадобится: вероятность осадков 20%. "
        "По ощущениям -8° — советую тёплую куртку и шапку."
    )
    assert sentence_count(text) == 2


def test_advice_hat_focus_depends_on_feels_like() -> None:
    cold = advice_from_weather(sample_data(), focus="hat")
    assert cold.startswith("Шапка сегодня пригодится: ощущается как -8°.")
    assert "Зонт" in cold and "тёплую куртку и шапку" in cold
    assert sentence_count(cold) == 3

    warm = advice_from_weather(sample_data(feels=12.0, temp=10.0), focus="hat")
    assert warm.startswith("Шапка вряд ли понадобится: ощущается как 12°.")
    assert "Зонт" in warm
    assert sentence_count(warm) == 3


def test_advice_umbrella_threshold_probability_40() -> None:
    at_40 = advice_from_weather(sample_data(prob=40), focus="umbrella")
    assert at_40.startswith("Зонт сегодня пригодится: вероятность осадков 40%.")
    at_39 = advice_from_weather(sample_data(prob=39), focus="umbrella")
    assert at_39.startswith("Зонт, скорее всего, не понадобится: вероятность осадков 39%.")
    no_prob = advice_from_weather(sample_data(prob=None), focus="umbrella")
    assert no_prob.startswith("Зонт, скорее всего, не понадобится: явных осадков не ожидается.")


@pytest.mark.parametrize("code", [51, 61, 65, 71, 75, 80, 86, 95, 99])
def test_advice_umbrella_needed_on_wet_code_even_with_low_probability(code: int) -> None:
    text = advice_from_weather(
        sample_data(code=code, description="дождь", prob=5), focus="umbrella"
    )
    assert text.startswith("Зонт сегодня пригодится: ожидается дождь, вероятность осадков 5%.")


@pytest.mark.parametrize("code", [0, 1, 2, 3, 45, 48])
def test_advice_umbrella_not_needed_on_dry_code(code: int) -> None:
    text = advice_from_weather(
        sample_data(code=code, description="ясно", prob=5), focus="umbrella"
    )
    assert text.startswith("Зонт, скорее всего, не понадобится:")


@pytest.mark.parametrize(
    ("feels", "clothes"),
    [
        (-25.0, "пуховик, шапку, перчатки и тёплую обувь"),
        (-10.0, "пуховик, шапку, перчатки и тёплую обувь"),
        (-9.9, "тёплую куртку и шапку"),
        (-0.1, "тёплую куртку и шапку"),
        (0.0, "тёплую куртку и шапку"),
        (0.1, "куртку и свитер"),
        (10.0, "куртку и свитер"),
        (10.1, "ветровку или лёгкий свитер"),
        (18.0, "ветровку или лёгкий свитер"),
        (18.1, "футболку и лёгкую одежду"),
        (30.0, "футболку и лёгкую одежду"),
    ],
)
def test_advice_clothing_boundaries_by_feels_like(feels: float, clothes: str) -> None:
    text = advice_from_weather(sample_data(feels=feels), focus="umbrella")
    assert clothes in text
    assert sentence_count(text) == 2


@pytest.mark.parametrize(("wind", "has_wind_note"), [(8.0, False), (8.1, True), (15.0, True)])
def test_advice_wind_protection_above_8_mps(wind: float, has_wind_note: bool) -> None:
    text = advice_from_weather(sample_data(wind=wind), focus="umbrella")
    assert ("ветрозащита" in text) is has_wind_note
    if has_wind_note:
        assert "ветер" in text.lower()


def test_advice_without_feels_falls_back_to_temperature_and_skips_missing() -> None:
    data = sample_data(feels=None, temp=-15.0, wind=None, prob=None)
    text = advice_from_weather(data)
    assert "пуховик, шапку, перчатки и тёплую обувь" in text
    assert "None" not in text and "ветрозащита" not in text
    assert "ощущается как" not in text


@pytest.mark.parametrize("bad", [None, [], "Москва", 42])
def test_advice_from_weather_requires_mapping(bad: Any) -> None:
    with pytest.raises(AlmanacError):
        advice_from_weather(bad)


def test_advice_general_without_city_and_unknown_description() -> None:
    data = sample_data(city="", description="неизвестно", code=None, prob=10)
    text = advice_from_weather(data)
    assert text.startswith("Сейчас -4°, ощущается как -8°.")
    assert "неизвестно" not in text.lower() and "None" not in text
    assert sentence_count(text) == 3


@pytest.mark.parametrize(
    ("phrase", "expected_focus"),
    [
        ("нужен ли зонт?", "umbrella"),
        ("брать ли зонт?", "umbrella"),
        ("зонт нужен?", "umbrella"),
        ("что надеть сегодня?", "general"),
        ("как одеться по погоде?", "general"),
        ("брать ли шапку?", "hat"),
        ("надевать ли шапку?", "hat"),
    ],
)
def test_handle_advice_phrases_call_get_weather_and_pick_focus(
    phrase: str, expected_focus: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, int]] = []
    data = sample_data(city="Казань")

    def fake_get_weather(city: str = "", days: int = 2, **kwargs: Any) -> dict[str, Any]:
        calls.append((city, days))
        return {**data, "city": city or "Москва"}

    monkeypatch.setattr(weather, "get_weather", fake_get_weather)
    reply = ask(phrase, cfg=SimpleNamespace(city="Казань"))
    assert reply == advice_from_weather({**data, "city": "Казань"}, focus=expected_focus)
    assert calls == [("Казань", 1)]


def test_handle_advice_default_city_and_weather_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_get_weather(city: str = "", days: int = 2, **kwargs: Any) -> dict[str, Any]:
        calls.append(city)
        return {**sample_data(), "city": city or "Москва"}

    monkeypatch.setattr(weather, "get_weather", fake_get_weather)
    reply = ask("нужен ли зонт?")
    assert calls == ["Москва"]
    assert reply is not None and reply.startswith("Зонт, скорее всего, не понадобится")

    def boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise weather.WeatherError("не удалось связаться с сервисом погоды (поиск города)")

    monkeypatch.setattr(weather, "get_weather", boom)
    reply = ask("что надеть сегодня?")
    assert reply is not None
    assert reply.startswith("Не получилось узнать погоду для совета:")
    assert "связаться с сервисом погоды" in reply


def test_handle_advice_unexpected_error_is_friendly(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("секретные-данные")

    monkeypatch.setattr(weather, "get_weather", boom)
    reply = ask("брать ли шапку?")
    assert reply is not None and "Не получилось узнать погоду для совета" in reply
    assert "секретные-данные" not in reply


def test_handle_advice_disabled_does_not_call_weather(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("нельзя звать weather.get_weather при weather_enabled=False")

    monkeypatch.setattr(weather, "get_weather", forbidden)
    cfg = SimpleNamespace(city="Казань", weather_enabled=False)
    assert ask("нужен ли зонт?", cfg=cfg) == "Погода сейчас отключена в настройках."
    assert ask("что надеть сегодня?", cfg=cfg) == "Погода сейчас отключена в настройках."


@pytest.mark.parametrize("phrase", ["какая погода", "погода на завтра", "когда лучше выйти гулять"])
def test_advice_does_not_hijack_existing_weather_phrases(
    phrase: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("эти фразы обслуживают timefacts/fastpath, не almanac")

    monkeypatch.setattr(weather, "get_weather", forbidden)
    assert ask(phrase) is None


# --------------------------------------------------------------------------- #
# 6. праздники месяца
# --------------------------------------------------------------------------- #


def test_holidays_in_month_december_and_helpers() -> None:
    assert holidays_in_month(12) == [
        (21, ("День рождения Мии (3.1)",)),
        (31, ("Канун Нового года",)),
    ]
    assert holidays_in_month(4) == []
    assert month_holidays_answer(12) == (
        "В декабре: 21 — День рождения Мии (3.1), 31 — Канун Нового года."
    )
    with pytest.raises(AlmanacError):
        holidays_in_month(13)


@pytest.mark.parametrize(
    ("month", "expected"),
    [
        (1, "В январе: 1 — Новый год, 7 — Рождество."),
        (2, "В феврале: 23 — День защитника Отечества."),
        (
            3,
            "В марте: 1 — Всемирный день кошек, 8 — Международный женский день.",
        ),
        (5, "В мае: 1 — Праздник Весны и Труда, 9 — День Победы."),
        (6, "В июне: 12 — День России."),
        (
            10,
            "В октябре: 1 — Международный день музыки, 4 — Всемирный день животных.",
        ),
        (
            11,
            "В ноябре: 4 — День народного единства, 20 — Всемирный день ребёнка.",
        ),
    ],
)
def test_month_holidays_answer_other_months(month: int, expected: str) -> None:
    assert month_holidays_answer(month) == expected


@pytest.mark.parametrize("month", [4, 7, 8, 9])
def test_month_holidays_empty_months(month: int) -> None:
    assert month_holidays_answer(month) == "В этом месяце праздников в моём календаре нет."


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        (
            "какие праздники в декабре?",
            "В декабре: 21 — День рождения Мии (3.1), 31 — Канун Нового года.",
        ),
        ("праздники на январь", "В январе: 1 — Новый год, 7 — Рождество."),
        (
            "есть ли праздники в мае?",
            "В мае: 1 — Праздник Весны и Труда, 9 — День Победы.",
        ),
        (
            "какие праздники в апреле?",
            "В этом месяце праздников в моём календаре нет.",
        ),
        (
            "праздники в следующем месяце",
            "В январе: 1 — Новый год, 7 — Рождество.",
        ),
        (
            "праздники в этом месяце",
            "В декабре: 21 — День рождения Мии (3.1), 31 — Канун Нового года.",
        ),
    ],
)
def test_handle_month_holidays_phrases(phrase: str, expected: str) -> None:
    assert ask(phrase) == expected


def test_handle_month_holidays_invalid_numeric_month() -> None:
    reply = ask("какие праздники в 13 месяце?")
    assert reply is not None and "Такого месяца нет" in reply
    assert ask("какие праздники в декабре 2027?") == (
        "В декабре: 21 — День рождения Мии (3.1), 31 — Канун Нового года."
    )


@pytest.mark.parametrize(
    "phrase",
    [
        "какой сегодня праздник?",
        "какие праздники завтра",
        "какие праздники на этой неделе",
        "какой ближайший праздник",
        "когда следующий праздник",
        "что празднуют сегодня",
    ],
)
def test_month_holidays_does_not_hijack_timefacts_holiday_questions(phrase: str) -> None:
    assert ask(phrase) is None


# --------------------------------------------------------------------------- #
# устойчивость handle
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "phrase",
    ["", "   ", "привет", "2+2", "расскажи анекдот", None, 42, ["календарь"]],
)
def test_handle_returns_none_for_foreign_or_non_text(phrase: Any) -> None:
    assert ask(phrase) is None


@pytest.mark.parametrize(
    "phrase",
    [
        "календарь на",
        "фаза луны 99.99.9999",
        "во сколько в Токио, если в Москве 99:99?",
        "какие праздники в",
        "какая луна 31 февраля",
        "календарь на 99 месяц 2026",
    ],
)
def test_handle_never_raises_on_weird_input(phrase: str) -> None:
    reply = handle(phrase, now=NOW)
    assert reply is None or isinstance(reply, str)


def test_handle_does_not_log_user_text(caplog: pytest.LogCaptureFixture) -> None:
    secret = "секретный_токен_777"
    with caplog.at_level(logging.DEBUG, logger="almanac"):
        handle(f"покажи календарь на декабрь 2026 {secret}", now=NOW)
        handle(f"фаза луны {secret}", now=NOW)
        handle(f"который час в {secret}", now=NOW)
    assert secret not in caplog.text


def test_handle_works_without_now_and_cfg() -> None:
    reply = handle("фаза луны")
    assert reply is not None and "освещённость" in reply
    assert handle("календарь на этот месяц") is not None
