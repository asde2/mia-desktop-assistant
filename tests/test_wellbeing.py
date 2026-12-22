"""Мия 3.2: благодарности, сон и разминка. Только tmp_path и фиксированный now."""
from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import pytest

from app.brain import wellbeing
from app.brain.wellbeing import (
    BODY_REPLY,
    EYES_REPLY,
    MAX_GRATITUDE_TEXT,
    MAX_GRATITUDES_PER_DAY,
    SLEEP_WEEK_DAYS,
    GratitudeStore,
    SleepStore,
    WellbeingError,
    bedtime_options,
    display_time,
    duration_text,
    format_duration,
    format_time,
    handle,
    parse_time,
    sleep_comment,
    sleep_duration,
)

NOW = datetime(2026, 12, 21, 9, 0)
MORNING = datetime(2026, 12, 21, 10, 0)


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    gratitude_path = tmp_path / "gratitude.json"
    sleep_path = tmp_path / "sleep.json"
    monkeypatch.setattr(wellbeing, "GRATITUDE_PATH", gratitude_path)
    monkeypatch.setattr(wellbeing, "SLEEP_PATH", sleep_path)
    return {"gratitude": gratitude_path, "sleep": sleep_path, "tmp": tmp_path}


def _grat_entries(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["entries"]


def _sleep_entries(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["entries"]


def _seed_gratitude(store: GratitudeStore, items: list[tuple[str, str]]) -> None:
    for day, text in items:
        store.add(text, day=day)


def _seed_sleep(store: SleepStore, items: list[tuple[str, str, str]]) -> None:
    for day, bed, wake in items:
        store.record(bed, wake, day=day)


# ============================================================ благодарности: store
def test_uses_tmp_paths_not_real_config(storage):
    assert Path(wellbeing.GRATITUDE_PATH) == storage["gratitude"]
    assert Path(wellbeing.SLEEP_PATH) == storage["sleep"]
    assert storage["gratitude"].parent == storage["tmp"]
    assert storage["sleep"].parent == storage["tmp"]


def test_gratitude_add_writes_shape_and_persists(storage):
    store = GratitudeStore(now_fn=lambda: NOW)
    entry = store.add("спасибо маме за поддержку")
    assert entry == {
        "date": "2026-12-21", "text": "спасибо маме за поддержку", "created": NOW.timestamp(),
    }
    data = json.loads(storage["gratitude"].read_text(encoding="utf-8"))
    assert set(data) == {"entries"} and data["entries"] == [entry]
    assert set(data["entries"][0]) == {"date", "text", "created"}
    other = GratitudeStore(now_fn=lambda: NOW)
    assert other.load() == [entry]
    assert other.count() == 1 and other.count("2026-12-21") == 1
    assert other.count("2026-12-20") == 0
    assert other.for_day() == [entry]


def test_gratitude_allows_five_per_day_and_rejects_sixth(storage):
    clock = {"now": NOW}
    store = GratitudeStore(now_fn=lambda: clock["now"])
    for i in range(MAX_GRATITUDES_PER_DAY):
        entry = store.add(f"благодарность номер {i + 1}")
        assert entry["date"] == "2026-12-21"
    with pytest.raises(WellbeingError):
        store.add("шестая лишняя")
    entries = _grat_entries(storage["gratitude"])
    assert len(entries) == 5 and all("шестая" not in e["text"] for e in entries)
    # На следующий день снова можно.
    clock["now"] = datetime(2026, 12, 22, 9, 0)
    store.add("новый день — новая благодарность")
    assert len(store.load()) == 6
    assert store.count("2026-12-21") == 5 and store.count("2026-12-22") == 1


def test_gratitude_truncates_long_text_to_300(storage):
    store = GratitudeStore(now_fn=lambda: NOW)
    entry = store.add("спасибо " + "а" * 400)
    assert MAX_GRATITUDE_TEXT == 300
    assert len(entry["text"]) == 300
    assert len(_grat_entries(storage["gratitude"])[0]["text"]) == 300


@pytest.mark.parametrize("bad", ["", "   ", "да", "ок", "12345", None, 42, "!?"])
def test_gratitude_rejects_empty_short_or_non_text(storage, bad):
    store = GratitudeStore(now_fn=lambda: NOW)
    with pytest.raises(WellbeingError):
        store.add(bad)
    assert not storage["gratitude"].exists()


def test_gratitude_broken_json_and_invalid_entries_are_tolerated(storage):
    path = storage["gratitude"]
    for garbage in ("{не json", "", "42", '{"entries": "oops"}', "null", "[1,2]"):
        path.write_text(garbage, encoding="utf-8")
        store = GratitudeStore(now_fn=lambda: NOW)
        assert store.load() == []
        assert store.count() == 0
    raw = {
        "entries": [
            "мусор", None,
            {"date": "2026-12-20", "text": "доброе утро", "created": 1.0},
            {"date": "плохая дата", "text": "пропустить", "created": 2.0},
            {"date": "2026-12-20", "text": "   ", "created": 3.0},
            {"date": "2026-12-19", "text": "тёплый чай", "created": "x"},
            {"date": "2026-12-18", "text": 123, "created": float("nan")},
        ]
    }
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    entries = GratitudeStore().load()
    assert [e["date"] for e in entries] == ["2026-12-18", "2026-12-19", "2026-12-20"]
    assert entries[0]["text"] == "123" and entries[0]["created"] == 0.0
    assert entries[1]["text"] == "тёплый чай" and entries[1]["created"] == 0.0


def test_gratitude_recent_seven_days_window(storage):
    store = GratitudeStore(now_fn=lambda: NOW)
    _seed_gratitude(store, [
        ("2026-12-21", "сегодняшняя радость"),
        ("2026-12-20", "вчерашний чай"),
        ("2026-12-15", "шесть дней назад"),
        ("2026-12-14", "семь дней назад — уже нет"),
        ("2026-11-30", "старая запись"),
    ])
    recent = store.recent()
    assert [e["text"] for e in recent] == ["шесть дней назад", "вчерашний чай", "сегодняшняя радость"]
    assert [e["text"] for e in store.for_day()] == ["сегодняшняя радость"]
    assert [e["text"] for e in store.for_day("2026-12-20")] == ["вчерашний чай"]
    assert store.recent(1) == store.for_day()


def test_gratitude_delete_and_clear_and_healing(storage):
    path = storage["gratitude"]
    path.write_text("{битый", encoding="utf-8")
    store = GratitudeStore(now_fn=lambda: NOW)
    assert "Записала" in handle("запиши благодарность: тёплый плед", now=NOW)
    assert len(_grat_entries(path)) == 1
    store.add("ещё одна", day="2026-12-20")
    assert store.delete_day("2026-12-20") == 1
    assert store.delete_day("2026-12-20") == 0
    assert store.delete_day() == 1
    assert store.load() == []
    assert store.clear() == 0


def test_gratitude_store_is_thread_safe(storage):
    store = GratitudeStore(now_fn=lambda: NOW)
    texts = [f"благодарность {i}" for i in range(12)]
    results: list[object] = []

    def work(text):
        try:
            return store.add(text)
        except WellbeingError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(work, texts))
    entries = store.load()
    assert len(entries) == MAX_GRATITUDES_PER_DAY
    assert sum(isinstance(r, WellbeingError) for r in results) == 7
    assert len({e["text"] for e in entries}) == 5


def test_gratitude_path_dynamic_and_explicit(storage, tmp_path, monkeypatch):
    store = GratitudeStore(now_fn=lambda: NOW)
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    monkeypatch.setattr(wellbeing, "GRATITUDE_PATH", first)
    store.add("первая")
    monkeypatch.setattr(wellbeing, "GRATITUDE_PATH", second)
    store.add("вторая")
    assert len(_grat_entries(first)) == 1 and _grat_entries(first)[0]["text"] == "первая"
    assert len(_grat_entries(second)) == 1 and _grat_entries(second)[0]["text"] == "вторая"
    explicit = tmp_path / "explicit.json"
    GratitudeStore(path=explicit, now_fn=lambda: NOW).add("явный путь")
    assert explicit.exists() and not storage["gratitude"].exists()


# ==================================================================== сон: helpers
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("23:30", (23, 30)), ("7.15", (7, 15)), ("23 30", (23, 30)), ("07:05", (7, 5)),
        ("7", (7, 0)), ((7, 5), (7, 5)), ([0, 30], (0, 30)), ("0:30", (0, 30)),
        (" 23:59 ", (23, 59)),
    ],
)
def test_parse_time_accepts_formats(value, expected):
    assert parse_time(value) == expected


@pytest.mark.parametrize("value", ["24:00", "25:00", "12:60", "12:99", "abc", "", None, (24, 0), (1, -1), "7:5:1"])
def test_parse_time_rejects_invalid(value):
    with pytest.raises(WellbeingError):
        parse_time(value)


def test_format_time_and_display_time():
    assert format_time((7, 5)) == "07:05"
    assert format_time("7.15") == "07:15"
    assert format_time(23 * 60 + 30) == "23:30"
    assert display_time((7, 5)) == "7:05"
    assert display_time("23:30") == "23:30"
    assert display_time(7 * 60) == "7:00"


@pytest.mark.parametrize(
    ("bed", "wake", "expected"),
    [
        ("23:30", "7:15", 7.75), ("0:30", "8:00", 7.5), ("23:00", "7:00", 8.0),
        ("22:00", "6:00", 8.0), ("23.30", "07.15", 7.75), ("23 30", "7 15", 7.75),
        ((23, 30), (7, 15), 7.75), ("14:00", "15:30", 1.5),
    ],
)
def test_sleep_duration_handles_midnight(bed, wake, expected):
    assert sleep_duration(bed, wake) == expected


def test_sleep_duration_same_time_raises():
    with pytest.raises(WellbeingError):
        sleep_duration("23:00", "23:00")


def test_duration_formatting():
    assert format_duration(7.75) == "7 ч 45 мин"
    assert format_duration(8.0) == "8 ч"
    assert format_duration(7.5) == "7 ч 30 мин"
    assert format_duration(0.5) == "30 мин"
    assert duration_text(7.75) == "7 ч 45 мин (7.75 ч)"
    assert duration_text(8.0) == "8 ч"
    assert duration_text(7.5) == "7 ч 30 мин (7.5 ч)"
    assert format_duration("ерунда") == "0 мин"


def test_bedtime_options_examples():
    options = bedtime_options("7:00")
    assert [o["time"] for o in options] == ["22:00", "23:00", "23:30"]
    assert [o["hours"] for o in options] == [9.0, 8.0, 7.5]
    options = bedtime_options((8, 30))
    assert [o["time"] for o in options] == ["23:30", "0:30", "1:00"]
    assert [o["time_24"] for o in options] == ["23:30", "00:30", "01:00"]
    assert [o["hours"] for o in options] == [9.0, 8.0, 7.5]


def test_sleep_comment_thresholds():
    assert sleep_comment(None) == ""
    assert "сонной" in sleep_comment(8.0)
    assert "спокойными" in sleep_comment(7.2)
    assert "разным" in sleep_comment(6.1)
    assert "меньше шести" in sleep_comment(5.5)
    assert all(sleep_comment(x) for x in (1, 5, 6, 7, 8, 9, 12))


# ================================================================== сон: store
def test_sleep_store_record_shape_and_persist(storage):
    store = SleepStore(now_fn=lambda: MORNING)
    entry = store.record("23:30", "7:15")
    assert entry == {
        "date": "2026-12-21", "bedtime": "23:30", "waketime": "07:15", "duration_hours": 7.75,
    }
    data = json.loads(storage["sleep"].read_text(encoding="utf-8"))
    assert set(data) == {"entries"} and data["entries"] == [entry]
    assert set(data["entries"][0]) == {"date", "bedtime", "waketime", "duration_hours"}
    other = SleepStore(now_fn=lambda: MORNING)
    assert other.load() == [entry]
    assert other.today() == entry and other.count() == 1


def test_sleep_store_replaces_same_date_and_sorts(storage):
    clock = {"now": MORNING}
    store = SleepStore(now_fn=lambda: clock["now"])
    store.record("23:30", "7:15")
    clock["now"] = datetime(2026, 12, 21, 22, 0)
    store.record("0:30", "8:00")
    store.record("22:00", "6:00", day="2026-12-19")
    entries = _sleep_entries(storage["sleep"])
    assert [e["date"] for e in entries] == ["2026-12-19", "2026-12-21"]
    assert entries[1]["bedtime"] == "00:30" and entries[1]["duration_hours"] == 7.5
    assert store.get("2026-12-19")["duration_hours"] == 8.0
    assert store.get("2026-12-20") is None


def test_sleep_store_tolerates_broken_json_and_bad_entries(storage):
    path = storage["sleep"]
    for garbage in ("{не json", "", "null", '{"entries": 5}', "42"):
        path.write_text(garbage, encoding="utf-8")
        store = SleepStore(now_fn=lambda: MORNING)
        assert store.load() == [] and store.today() is None
    raw = {
        "entries": [
            "мусор", None,
            {"date": "2026-12-20", "bedtime": "23:30", "waketime": "7:15", "duration_hours": 999},
            {"date": "2026-12-19", "bedtime": "25:00", "waketime": "7:15", "duration_hours": 7},
            {"date": "2026-12-18", "bedtime": "23:00", "waketime": "7:00", "duration_hours": "x"},
            {"date": "плохая", "bedtime": "23:00", "waketime": "7:00", "duration_hours": 8},
            {"date": "2026-12-17", "bedtime": "23:00", "waketime": "23:00", "duration_hours": 8},
        ]
    }
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    entries = SleepStore().load()
    assert [e["date"] for e in entries] == ["2026-12-18", "2026-12-20"]
    assert entries[0]["duration_hours"] == 8.0 and entries[1]["duration_hours"] == 7.75
    assert entries[1]["waketime"] == "07:15"


def test_sleep_store_week_stats_window_and_extremes(storage):
    store = SleepStore(now_fn=lambda: MORNING)
    _seed_sleep(store, [
        ("2026-12-21", "23:30", "7:00"),   # 7.5
        ("2026-12-20", "23:00", "7:00"),   # 8.0
        ("2026-12-15", "1:00", "7:00"),    # 6.0 — шесть дней назад, входит
        ("2026-12-14", "22:00", "7:00"),   # 9.0 — семь дней назад, уже нет
        ("2026-11-01", "23:00", "7:00"),   # далеко
    ])
    stats = store.week_stats()
    assert stats["days"] == SLEEP_WEEK_DAYS == 7
    assert stats["start"] == "2026-12-15" and stats["end"] == "2026-12-21"
    assert stats["count"] == 3
    assert stats["average"] == round((7.5 + 8.0 + 6.0) / 3, 2)
    assert stats["best"]["date"] == "2026-12-20" and stats["best"]["duration_hours"] == 8.0
    assert stats["worst"]["date"] == "2026-12-15" and stats["worst"]["duration_hours"] == 6.0
    assert stats["comment"] == sleep_comment(stats["average"])
    assert len(stats["entries"]) == 3
    empty = SleepStore(now_fn=lambda: datetime(2027, 3, 1)).week_stats()
    assert empty["count"] == 0 and empty["average"] is None
    assert empty["best"] is None and empty["worst"] is None and empty["comment"] == ""


def test_sleep_store_delete_clear_healing_and_paths(storage, tmp_path, monkeypatch):
    path = storage["sleep"]
    path.write_text("{битый", encoding="utf-8")
    store = SleepStore(now_fn=lambda: MORNING)
    assert "Записала сон" in handle("запиши сон с 23:30 до 7:15", now=MORNING)
    assert len(_sleep_entries(path)) == 1
    store.record("22:00", "6:00", day="2026-12-20")
    assert store.delete("2026-12-20") is True
    assert store.delete("2026-12-20") is False
    assert store.clear() == 1 and store.load() == []
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    monkeypatch.setattr(wellbeing, "SLEEP_PATH", first)
    store.record("23:30", "7:00")
    monkeypatch.setattr(wellbeing, "SLEEP_PATH", second)
    store.record("23:00", "7:00")
    assert _sleep_entries(first)[0]["duration_hours"] == 7.5
    assert _sleep_entries(second)[0]["duration_hours"] == 8.0
    explicit = tmp_path / "explicit.json"
    SleepStore(path=explicit, now_fn=lambda: MORNING).record("23:00", "7:00")
    assert explicit.exists() and _sleep_entries(storage["sleep"]) == []


# ============================================================ handle: благодарности
def test_handle_records_gratitude_and_preserves_text_case(storage):
    reply = handle("запиши благодарность: спасибо маме за поддержку", now=NOW)
    assert reply and reply.startswith("Записала в дневник благодарности:")
    assert "спасибо маме за поддержку" in reply
    assert _grat_entries(storage["gratitude"]) == [{
        "date": "2026-12-21", "text": "спасибо маме за поддержку", "created": NOW.timestamp(),
    }]

    reply = handle("Запиши в дневник благодарности: Сегодня солнечный день!", now=NOW)
    assert reply and "Сегодня солнечный день!" in reply
    entries = _grat_entries(storage["gratitude"])
    assert [e["text"] for e in entries] == ["спасибо маме за поддержку", "Сегодня солнечный день!"]


@pytest.mark.parametrize(
    "phrase",
    [
        "запиши благодарность: спасибо маме за поддержку",
        "Запиши, пожалуйста, благодарность: тёплый чай",
        "добавь благодарность — вкусный завтрак",
        "Добавь в дневник благодарности: хорошая прогулка",
        "Запиши благодарность в дневник: звонок другу",
        "внеси благодарность: солнце за окном",
    ],
)
def test_handle_records_gratitude_variants(storage, phrase):
    reply = handle(phrase, now=NOW)
    assert reply and reply.startswith("Записала в дневник благодарности:")
    assert len(_grat_entries(storage["gratitude"])) == 1


@pytest.mark.parametrize(
    "phrase",
    ["запиши благодарность", "запиши благодарность:", "запиши благодарность: да",
     "запиши благодарность: ок", "запиши благодарность: 12345", "добавь благодарность: !"],
)
def test_handle_gratitude_short_text_asks_for_details(storage, phrase):
    reply = handle(phrase, now=NOW)
    assert reply and "подробнее" in reply.lower()
    assert not storage["gratitude"].exists()


@pytest.mark.parametrize(
    "phrase",
    ["поблагодари день", "Поблагодари этот день!", "что хорошего случилось сегодня?",
     "Что хорошего было сегодня?", "давай поблагодарим день"],
)
def test_handle_gratitude_invitations(storage, phrase):
    reply = handle(phrase, now=NOW)
    assert reply is not None and "благодарност" in reply.lower()
    assert "запиши благодарность" in reply.lower()
    assert not storage["gratitude"].exists()


@pytest.mark.parametrize(
    "phrase",
    ["спасибо", "Спасибо!", "спасибо маме за поддержку", "поблагодари маму за поддержку",
     "что у тебя на душе?", "что хорошего в этом фильме?", "благодарю"],
)
def test_handle_does_not_intercept_plain_thanks_or_diary(storage, phrase):
    assert handle(phrase, now=NOW) is None
    assert not storage["gratitude"].exists()


def test_handle_gratitude_display_empty(storage):
    week = handle("покажи благодарности за неделю", now=NOW)
    assert week and "пока нет" in week.lower()
    today = handle("благодарности сегодня", now=NOW)
    assert today and "ещё не записывал" in today.lower()
    assert not storage["gratitude"].exists()


def test_handle_gratitude_display_week_and_today(storage):
    store = GratitudeStore(now_fn=lambda: NOW)
    _seed_gratitude(store, [
        ("2026-12-21", "сегодняшняя радость"),
        ("2026-12-20", "вчерашний чай"),
        ("2026-12-15", "шесть дней назад"),
        ("2026-12-14", "семь дней назад"),
        ("2026-11-30", "старая запись"),
    ])
    week = handle("покажи благодарности за неделю", now=NOW)
    assert week is not None
    for text in ("сегодняшняя радость", "вчерашний чай", "шесть дней назад"):
        assert text in week
    assert "семь дней назад" not in week and "старая запись" not in week
    assert "21 декабря" in week and "20 декабря" in week and "15 декабря" in week

    today = handle("благодарности сегодня", now=datetime(2026, 12, 21, 23, 0))
    assert today and "сегодняшняя радость" in today
    assert "вчерашний чай" not in today and "семь дней назад" not in today
    today_phrase = handle("покажи благодарности за сегодня", now=NOW)
    assert today_phrase and "сегодняшняя радость" in today_phrase
    all_phrase = handle("покажи благодарности", now=NOW)
    assert all_phrase and "сегодняшняя радость" in all_phrase and "вчерашний чай" in all_phrase


def test_handle_gratitude_five_per_day_limit(storage):
    for i in range(5):
        reply = handle(f"запиши благодарность: тёплый момент номер {i + 1}", now=NOW)
        assert reply and "Записала" in reply
    fifth = handle("покажи благодарности сегодня", now=NOW)
    assert fifth and "тёплый момент номер 5" in fifth
    sixth = handle("запиши благодарность: шестая попытка", now=NOW)
    assert sixth and "пять" in sixth.lower() and "шестая попытка" not in sixth
    assert len(_grat_entries(storage["gratitude"])) == 5
    # На следующий день лимит снова свободен.
    next_day = handle("запиши благодарность: новый день", now=datetime(2026, 12, 22, 9, 0))
    assert next_day and "Записала" in next_day
    assert len(_grat_entries(storage["gratitude"])) == 6


def test_handle_gratitude_long_text_truncated(storage):
    long_text = "спасибо за " + "очень " * 80
    reply = handle(f"запиши благодарность: {long_text}", now=NOW)
    assert reply and "Записала" in reply
    entries = _grat_entries(storage["gratitude"])
    assert len(entries) == 1 and len(entries[0]["text"]) == MAX_GRATITUDE_TEXT
    assert entries[0]["text"] in reply


# ================================================================= handle: сон
@pytest.mark.parametrize(
    ("phrase", "bed", "wake", "duration"),
    [
        ("я лёг в 23:30, встал в 7:15", "23:30", "07:15", 7.75),
        ("Запиши сон с 23:30 до 7:15", "23:30", "07:15", 7.75),
        ("я спала с 0:30 до 8:00", "00:30", "08:00", 7.5),
        ("Я лёг в 23.30, встал в 7.15", "23:30", "07:15", 7.75),
        ("запиши сон с 23 30 до 7 15", "23:30", "07:15", 7.75),
        ("я спал с 22:00 до 6:00", "22:00", "06:00", 8.0),
        ("я встал в 7:15, а лёг в 23:30", "23:30", "07:15", 7.75),
        ("Запиши, что я спал с 0:30 до 8:00", "00:30", "08:00", 7.5),
    ],
)
def test_handle_records_sleep_phrases(storage, phrase, bed, wake, duration):
    reply = handle(phrase, now=datetime(2026, 12, 21, 10, 0))
    assert reply and reply.startswith("Записала сон:")
    entries = _sleep_entries(storage["sleep"])
    assert len(entries) == 1
    entry = entries[0]
    assert entry == {
        "date": "2026-12-21", "bedtime": bed, "waketime": wake, "duration_hours": duration,
    }
    assert bed in reply or bed.lstrip("0") in reply
    assert wake in reply or wake.lstrip("0") in reply


def test_handle_sleep_reply_gentle_for_short_and_joyful_for_long(storage):
    short = handle("я спал с 23:30 до 4:00", now=MORNING)
    assert short and "меньше шести" in short.lower()
    for command in ("ложись", "вставай", "должен", "должна", "советую", "рекомендую"):
        assert command not in short.lower()
    long = handle("я спал с 22:00 до 7:00", now=datetime(2026, 12, 22, 9, 0))
    assert long and "здорово" in long.lower()


def test_handle_sleep_repeat_same_day_replaces(storage):
    handle("я лёг в 23:30, встал в 7:15", now=MORNING)
    reply = handle("я лёг в 0:30, встал в 8:00", now=datetime(2026, 12, 21, 23, 0))
    assert reply and "0:30" in reply and "8:00" in reply
    entries = _sleep_entries(storage["sleep"])
    assert len(entries) == 1 and entries[0]["bedtime"] == "00:30" and entries[0]["duration_hours"] == 7.5
    handle("я лёг в 23:00, встал в 7:00", now=datetime(2026, 12, 22, 9, 0))
    assert len(_sleep_entries(storage["sleep"])) == 2


@pytest.mark.parametrize(
    "phrase",
    ["запиши сон с 25:00 до 7:15", "запиши сон с 23:00 до 12:70",
     "я лёг в 25.00, встал в 7.00", "я спал с 24:00 до 8:00"],
)
def test_handle_sleep_invalid_times_are_reported(storage, phrase):
    reply = handle(phrase, now=MORNING)
    assert reply and ("0 до 23" in reply or "0 до 59" in reply) and "Проверь время" in reply
    assert not storage["sleep"].exists()


def test_handle_sleep_incomplete_phrase_hints(storage):
    reply = handle("я лёг в 23:30", now=MORNING)
    assert reply and "два времени" in reply and "Например" in reply
    assert not storage["sleep"].exists()
    assert handle("я спал сегодня", now=MORNING) is None


def test_handle_sleep_today_query(storage):
    empty = handle("сколько я спал сегодня?", now=MORNING)
    assert empty and "ещё не записывал" in empty.lower()
    handle("я лёг в 0:30, встал в 8:00", now=MORNING)
    reply = handle("сколько я спал сегодня?", now=datetime(2026, 12, 21, 20, 0))
    assert reply and "0:30" in reply and "8:00" in reply
    assert "7 ч 30 мин" in reply and "7.5" in reply
    assert handle("как я спал сегодня", now=MORNING) == reply
    assert handle("Сколько я спала сегодня?", now=MORNING) == reply
    next_day = handle("сколько я спал сегодня?", now=datetime(2026, 12, 22, 9, 0))
    assert next_day and "ещё не записывал" in next_day.lower()


def test_handle_sleep_today_low_duration_adds_gentle_note(storage):
    handle("я спал с 23:30 до 4:00", now=MORNING)
    reply = handle("сколько я спал сегодня?", now=MORNING)
    assert reply and "4 ч 30 мин" in reply and "меньше шести" in reply.lower()


def test_handle_sleep_week_stats(storage):
    store = SleepStore(now_fn=lambda: MORNING)
    _seed_sleep(store, [
        ("2026-12-21", "23:30", "7:00"),  # 7.5
        ("2026-12-20", "23:00", "7:00"),  # 8.0
        ("2026-12-15", "1:00", "7:00"),   # 6.0
        ("2026-12-14", "22:00", "7:00"),  # 9.0 — вне окна
        ("2026-11-01", "23:00", "7:00"),  # вне окна
    ])
    for phrase in ("статистика сна за неделю", "Статистика сна!", "сон за неделю",
                   "покажи статистику сна", "как я спал за неделю"):
        reply = handle(phrase, now=MORNING)
        assert reply is not None, phrase
        assert "ночей 3" in reply
        assert "7.17" in reply and "7 ч 10 мин" in reply
        assert "Лучший сон — 8 ч (20 декабря)" in reply
        assert "самый короткий — 6 ч (15 декабря)" in reply
        assert reply.endswith(sleep_comment(round((7.5 + 8.0 + 6.0) / 3, 2)))
    empty = handle("статистика сна за неделю", now=datetime(2027, 1, 10, 9, 0))
    assert empty and "записей сна нет" in empty.lower()


@pytest.mark.parametrize(
    ("phrase", "wake_display", "expected_times"),
    [
        ("во сколько лечь, чтобы встать в 7:00?", "7:00", ("22:00", "23:00", "23:30")),
        ("Во сколько лечь спать, чтобы встать в 8:30?", "8:30", ("23:30", "0:30", "1:00")),
        ("когда лечь, чтобы встать в 6:45?", "6:45", ("21:45", "22:45", "23:15")),
    ],
)
def test_handle_bedtime_calculator(storage, phrase, wake_display, expected_times):
    reply = handle(phrase, now=MORNING)
    assert reply is not None and f"встать в {wake_display}" in reply
    for t in expected_times:
        assert f"в {t}" in reply
    assert "9 ч" in reply and "8 ч" in reply and "7.5 ч" in reply
    assert not storage["sleep"].exists()


def test_handle_bedtime_calculator_invalid_and_missing_time(storage):
    invalid = handle("во сколько лечь, чтобы встать в 25:00?", now=MORNING)
    assert invalid and "Проверь время" in invalid
    missing = handle("во сколько лечь, чтобы встать?", now=MORNING)
    assert missing and "время подъёма" in missing.lower()


# ================================================================== разминка
@pytest.mark.parametrize(
    "phrase",
    ["разомни глаза", "Перерыв для глаз!", "правило 20 20 20", "разминка для глаз",
     "глаза устали", "дай глазам отдохнуть"],
)
def test_handle_eye_warmup(phrase, storage):
    reply = handle(phrase, now=NOW)
    assert reply is not None
    low = reply.lower()
    assert "20 секунд" in low and "вдаль" in low
    assert "повтори" in low and "поморгай" in low
    assert "не лечение" in low
    assert not storage["gratitude"].exists() and not storage["sleep"].exists()


@pytest.mark.parametrize(
    "phrase",
    ["разомни шею и плечи", "разминка для спины", "разомнись", "Давай разомнёмся!",
     "зарядка для спины", "шея затекла", "разминка для шеи и плеч"],
)
def test_handle_body_warmup(phrase, storage):
    reply = handle(phrase, now=NOW)
    assert reply is not None
    low = reply.lower()
    assert "без резких движений" in low
    assert "плеч" in low and "голов" in low
    assert "если больно" in low and "головокружение" in low and "остановись" in low
    numbered = re.findall(r"^\d+\.", reply, flags=re.M)
    assert len(numbered) == 5
    assert not storage["gratitude"].exists() and not storage["sleep"].exists()


def test_warmup_constants_are_used():
    assert handle("перерыв для глаз", now=NOW) == EYES_REPLY
    assert handle("разомнись", now=NOW) == BODY_REPLY
    assert "таймер" not in EYES_REPLY.lower() and "таймер" not in BODY_REPLY.lower()


# ================================================================== границы
@pytest.mark.parametrize(
    "text",
    ["", "   ", None, 42, ["сон"], "привет", "мне грустно", "расскажи сказку",
     "который час", "как дела", "покажи сон", "что у тебя на душе?", "я устал",
     "доброе утро"],
)
def test_handle_foreign_phrases_return_none(text):
    assert handle(text) is None


def test_handle_accepts_now_cfg_and_never_raises_with_bad_storage(storage, tmp_path, monkeypatch):
    from datetime import date as date_cls

    reply = handle("запиши благодарность: тёплый вечер", now=date_cls(2026, 12, 21), cfg=object())
    assert reply and "Записала" in reply
    assert _grat_entries(storage["gratitude"])[0]["date"] == "2026-12-21"

    bad_dir = tmp_path / "bad_dir"
    bad_dir.mkdir()
    monkeypatch.setattr(wellbeing, "GRATITUDE_PATH", bad_dir)
    monkeypatch.setattr(wellbeing, "SLEEP_PATH", bad_dir)
    assert "Не получилось сохранить" in handle("запиши благодарность: тёплый вечер", now=NOW)
    assert "Не получилось сохранить" in handle("я лёг в 23:30, встал в 7:15", now=NOW)
    assert handle(None) is None


def test_handle_string_now_and_cfg_dict(storage):
    reply = handle("я лёг в 23:30, встал в 7:15", now="2026-12-21T07:20:00", cfg={"wellbeing_enabled": True})
    assert reply and _sleep_entries(storage["sleep"])[0]["date"] == "2026-12-21"


def test_handle_never_logs_user_text(storage, caplog):
    marker = "секретный-текст-благодарности-54321"
    marker2 = "секретный-сон-54321"
    with caplog.at_level(logging.DEBUG):
        assert handle(f"запиши благодарность: {marker}", now=NOW) is not None
        assert handle(f"я лёг в 23:30, встал в 7:15 {marker2}", now=NOW) is not None
        assert handle(f"мне грустно {marker}", now=NOW) is None
        assert handle(f"покажи благодарности {marker}", now=NOW) is None
    assert marker not in caplog.text and marker2 not in caplog.text
    assert marker not in repr(caplog.records) and marker2 not in repr(caplog.records)
