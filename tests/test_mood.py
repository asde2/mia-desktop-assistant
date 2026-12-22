"""Мия 3.1: трекер настроения — MoodStore, команды, статистика. Только tmp_path."""
from __future__ import annotations

import json
import logging
import os
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from app.brain import mood
from app.brain.mood import (
    MAX_VALUE,
    MIN_VALUE,
    MoodError,
    MoodStore,
    handle,
    parse_record,
    value_label,
    week_comment,
)

NOW = datetime(2026, 12, 21, 14, 30)


@pytest.fixture(autouse=True)
def mood_file(tmp_path, monkeypatch):
    path = tmp_path / "mood.json"
    monkeypatch.setattr(mood, "MOOD_PATH", path)
    return path


def _entries(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["entries"]


def _seed(entries: list[tuple[str, int, str]], now: datetime = NOW) -> MoodStore:
    store = MoodStore(now_fn=lambda: now)
    for day, value, word in entries:
        store.set(day, value, word)
    return store


# ------------------------------------------------------------------- MoodStore
def test_uses_tmp_mood_path_not_real_config(mood_file, tmp_path):
    assert Path(mood.MOOD_PATH) == mood_file
    assert mood_file.parent == tmp_path
    store = MoodStore(now_fn=lambda: NOW)
    store.record(7)
    assert mood_file.exists()
    assert Path(mood.MOOD_PATH) == mood_file


def test_record_writes_exact_json_shape_and_persists(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    entry = store.record(7)
    assert entry == {
        "date": "2026-12-21", "value": 7, "word": "", "ts": NOW.timestamp(),
    }
    data = json.loads(mood_file.read_text(encoding="utf-8"))
    assert set(data.keys()) == {"entries"}
    assert data["entries"] == [entry]
    assert set(data["entries"][0].keys()) == {"date", "value", "word", "ts"}

    other = MoodStore(now_fn=lambda: NOW)
    assert other.count() == 1
    assert other.today() == entry
    assert other.load() == [entry]
    assert other.entries() == [entry]
    assert other.all() == [entry]


def test_record_with_word_and_replace_same_date(mood_file):
    clock = {"now": NOW}
    store = MoodStore(now_fn=lambda: clock["now"])
    first = store.record(10, "отличное")
    assert first["word"] == "отличное" and first["value"] == 10
    later = datetime(2026, 12, 21, 21, 0)
    clock["now"] = later
    second = store.record(6, "нормальное")
    assert second["value"] == 6 and second["word"] == "нормальное"
    assert second["ts"] == later.timestamp()
    entries = _entries(mood_file)
    assert len(entries) == 1
    assert entries[0]["date"] == "2026-12-21" and entries[0]["value"] == 6


def test_multiple_dates_sorted_and_dedup(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    store.set("2026-12-21", 8, "хорошее")
    store.set("2026-12-19", 6, "нормальное")
    store.set("2026-12-20", 3, "плохое")
    store.set("2026-12-20", 10, "отличное")
    entries = _entries(mood_file)
    assert [e["date"] for e in entries] == ["2026-12-19", "2026-12-20", "2026-12-21"]
    assert [e["value"] for e in entries] == [6, 10, 8]
    assert store.get("2026-12-20")["value"] == 10
    assert store.get(date(2026, 12, 19))["value"] == 6
    assert store.get("2026-12-25") is None


def test_explicit_date_forms_and_put_add_aliases(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    assert store.record(9, date="2026-12-01")["date"] == "2026-12-01"
    assert store.set("2026-12-02", 8)["value"] == 8
    assert store.put("2026-12-03", 7)["value"] == 7
    assert store.add("2026-12-04", 6)["value"] == 6
    assert store.get(datetime(2026, 12, 2, 23, 0))["value"] == 8
    assert store.get("2026-12-03T10:00:00")["value"] == 7
    assert store.count() == 4


def test_now_fn_accepts_datetime_date_and_timestamp(mood_file):
    ts = datetime(2026, 12, 21, 12, 0).timestamp()
    by_float = MoodStore(now_fn=lambda: ts)
    entry = by_float.record(5)
    assert entry["date"] == "2026-12-21" and entry["value"] == 5
    assert entry["ts"] == pytest.approx(ts)

    by_date = MoodStore(now_fn=lambda: date(2026, 12, 22))
    entry2 = by_date.record(8)
    assert entry2["date"] == "2026-12-22" and entry2["ts"] == datetime(2026, 12, 22).timestamp()


def test_quiet_day_returns_none_for_today_when_empty(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    assert store.today() is None
    assert store.get("2026-12-21") is None
    assert store.load() == []
    assert store.count() == 0


def test_path_property_resolves_monkeypatched_module_constant(mood_file, tmp_path, monkeypatch):
    old_path = tmp_path / "old.json"
    store = MoodStore(now_fn=lambda: NOW)
    monkeypatch.setattr(mood, "MOOD_PATH", old_path)
    store.record(4)
    assert old_path.exists() and not mood_file.exists()
    new_path = tmp_path / "new.json"
    monkeypatch.setattr(mood, "MOOD_PATH", new_path)
    store.record(6)
    assert _entries(old_path)[0]["value"] == 4
    assert new_path.exists() and _entries(new_path)[0]["value"] == 6


def test_explicit_path_overrides_module_constant(mood_file, tmp_path):
    explicit = tmp_path / "explicit.json"
    store = MoodStore(path=explicit, now_fn=lambda: NOW)
    store.record(7)
    assert explicit.exists() and not mood_file.exists()


@pytest.mark.parametrize("bad", [0, -1, 11, 100, "abc", None, True, False, 7.5, [], {}])
def test_invalid_values_are_rejected_without_writing(mood_file, bad):
    store = MoodStore(now_fn=lambda: NOW)
    with pytest.raises((MoodError, ValueError)):
        store.record(bad)
    assert not mood_file.exists()
    assert store.load() == []


def test_numeric_values_coerced_and_validated(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    assert store.record("7")["value"] == 7
    assert store.set("2026-12-20", 8.0)["value"] == 8
    for bad_date in ("не дата", "2026-13-40", "", None):
        with pytest.raises(MoodError):
            store.set(bad_date, 5)
    assert issubclass(MoodError, ValueError)


def test_broken_json_is_tolerated_and_healed(mood_file):
    assert MIN_VALUE == 1 and MAX_VALUE == 10
    for garbage in ("{не json", "", "[1, 2, 3]", '{"entries": "oops"}', "null", "42"):
        mood_file.write_text(garbage, encoding="utf-8")
        store = MoodStore(now_fn=lambda: NOW)
        assert store.load() == []
        assert store.today() is None
        assert store.count() == 0
        entry = store.record(7)
        assert entry["value"] == 7
        assert json.loads(mood_file.read_text(encoding="utf-8")) == {"entries": [entry]}


def test_load_skips_invalid_items_and_dedupes_dates(mood_file):
    raw = {
        "entries": [
            "мусор", None, 42,
            {"date": "2026-12-20", "value": 8, "word": "хорошее", "ts": 1.0},
            {"date": "2026-12-20", "value": 9, "word": "", "ts": 2.0},
            {"date": "2026-12-19", "value": 0, "word": "", "ts": 3.0},
            {"date": "2026-12-18", "value": 11, "word": "", "ts": 3.0},
            {"date": "2026-12-17", "value": "плохое", "word": "", "ts": 3.0},
            {"date": "плохая дата", "value": 5, "word": "", "ts": 3.0},
            {"date": "2026-12-16", "value": 7, "word": 123, "ts": "x"},
            {"date": "2026-12-15", "value": 6, "word": "  норм\nальное  ", "ts": float("nan")},
        ]
    }
    mood_file.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    entries = MoodStore().load()
    assert [e["date"] for e in entries] == ["2026-12-15", "2026-12-16", "2026-12-20"]
    assert entries[2]["value"] == 9 and entries[2]["ts"] == 2.0
    assert entries[0]["word"] == "норм альное" and entries[0]["ts"] == 0.0
    assert entries[1]["word"] == "123" and entries[1]["ts"] == 0.0


def test_bare_list_root_is_tolerated(mood_file):
    mood_file.write_text(
        json.dumps([{"date": "2026-12-21", "value": 8, "word": "хорошее", "ts": 1}], ensure_ascii=False),
        encoding="utf-8",
    )
    store = MoodStore(now_fn=lambda: NOW)
    assert store.count() == 1 and store.today()["value"] == 8


def test_delete_and_clear(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    store.set("2026-12-19", 6)
    store.set("2026-12-20", 8)
    store.record(7)
    assert store.delete("2026-12-19") is True
    assert store.delete("2026-12-19") is False
    assert [e["date"] for e in store.load()] == ["2026-12-20", "2026-12-21"]
    assert store.delete() is True  # сегодня (now_fn)
    assert store.today() is None
    store.set("2026-12-18", 5)
    assert store.clear() == 2
    assert store.load() == []
    assert json.loads(mood_file.read_text(encoding="utf-8")) == {"entries": []}
    assert store.clear() == 0


def test_no_temp_files_left_after_writes(mood_file, tmp_path):
    store = MoodStore(now_fn=lambda: NOW)
    for day in range(1, 8):
        store.set(f"2026-12-{day:02d}", 5 + day % 5)
    leftovers = [p.name for p in tmp_path.iterdir() if p.name != mood_file.name]
    assert leftovers == []


def test_atomic_write_does_not_leave_broken_file_on_replace_error(mood_file, monkeypatch):
    store = MoodStore(now_fn=lambda: NOW)
    store.record(7)
    before = mood_file.read_text(encoding="utf-8")

    def boom(src, dst):
        raise OSError("диск переполнен")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        store.record(3)
    assert mood_file.read_text(encoding="utf-8") == before
    # Временный файл подчищен.
    assert all(p.name == mood_file.name for p in mood_file.parent.iterdir())


def test_store_is_thread_safe_for_concurrent_records(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    days = [f"2026-11-{d:02d}" for d in range(1, 21)]

    def work(day):
        return store.set(day, 1 + random.Random(day).randrange(10), "хорошее")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(work, days))
    loaded = store.load()
    assert len(results) == 20
    assert [e["date"] for e in loaded] == sorted(days)
    assert len(loaded) == 20


def test_concurrent_same_date_leaves_one_entry(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    barrier = threading.Barrier(8)

    def work(value):
        barrier.wait(timeout=5)
        store.record(value, "слово")

    threads = [threading.Thread(target=work, args=(v,)) for v in range(1, 9)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert all(not t.is_alive() for t in threads)
    entries = store.load()
    assert len(entries) == 1 and 1 <= entries[0]["value"] <= 8


# ----------------------------------------------------------------- статистика
def test_week_stats_window_average_last_and_comment(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    store.set("2026-12-21", 8, "хорошее")   # сегодня
    store.set("2026-12-20", 6, "нормальное")  # вчера
    store.set("2026-12-15", 10, "отличное")   # 6 дней назад — входит
    store.set("2026-12-14", 2, "")            # 7 дней назад — уже нет
    store.set("2026-11-30", 1, "")            # далеко
    stats = store.week_stats()
    assert stats["days"] == 7
    assert stats["start"] == "2026-12-15" and stats["end"] == "2026-12-21"
    assert stats["count"] == 3
    assert stats["average"] == 8.0
    assert stats["last"]["date"] == "2026-12-21" and stats["last"]["value"] == 8
    assert [e["date"] for e in stats["entries"]] == ["2026-12-15", "2026-12-20", "2026-12-21"]
    assert stats["comment"] == week_comment(8.0)
    assert stats["comment"]


def test_week_stats_empty_and_only_old_entries(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    empty = store.week_stats()
    assert empty["count"] == 0 and empty["average"] is None and empty["last"] is None
    assert empty["comment"] == "" and empty["entries"] == []
    store.set("2026-11-01", 4, "так себе")
    old = store.week_stats()
    assert old["count"] == 0 and old["average"] is None
    assert old["last"]["value"] == 4
    # изменение now_fn сдвигает окно
    later = MoodStore(now_fn=lambda: datetime(2026, 12, 25)).week_stats()
    assert later["count"] == 0 and later["last"]["value"] == 4


def test_week_comment_thresholds():
    assert week_comment(None) == ""
    assert "светлой" in week_comment(9.0)
    assert "доброй" in week_comment(7.5)
    assert "ровной" in week_comment(6.0)
    assert "не самой простой" in week_comment(4.5)
    assert "тяжёлой" in week_comment(2.0)
    assert all(week_comment(x) for x in (1, 3, 4, 5, 6, 7, 8, 9, 10, 8.5, 5.5))


def test_value_label_for_all_values():
    assert value_label(10) == "отличное"
    assert value_label(8) == "хорошее"
    assert value_label(6) == "нормальное"
    assert value_label(5) == "среднее"
    assert value_label(3) == "плохое"
    assert value_label(1) == "ужасное"
    for v in range(1, 11):
        assert isinstance(value_label(v), str) and value_label(v)
    assert value_label("ерунда") == "настроение"


# -------------------------------------------------------------------- parse
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("моё настроение 7", (7, "")),
        ("Моё настроение 7!", (7, "")),
        ("настроение 8 из 10", (8, "")),
        ("настроение 8/10", (8, "")),
        ("настроение 8 / 10", (8, "")),
        ("настроение на 9", (9, "")),
        ("настроение: 6", (6, "")),
        ("настроение 7 баллов", (7, "")),
        ("настроение 8 из 10 баллов", (8, "")),
        ("запиши настроение 6", (6, "")),
        ("Запиши, пожалуйста, настроение 4", (4, "")),
        ("у меня сегодня настроение 5", (5, "")),
        ("настроение отличное", (10, "отличное")),
        ("настроение прекрасное", (10, "прекрасное")),
        ("настроение супер", (10, "супер")),
        ("настроение счастливое", (10, "счастливое")),
        ("настроение хорошее", (8, "хорошее")),
        ("настроение радостное", (8, "радостное")),
        ("настроение нормальное", (6, "нормальное")),
        ("настроение обычное", (6, "обычное")),
        ("настроение спокойное", (6, "спокойное")),
        ("настроение так себе", (5, "так себе")),
        ("настроение так-себе", (5, "так себе")),
        ("настроение среднее", (5, "среднее")),
        ("настроение плохое", (3, "плохое")),
        ("настроение грустное", (3, "грустное")),
        ("настроение ужасное", (1, "ужасное")),
        ("у меня сегодня прекрасное настроение", (10, "прекрасное")),
        ("У меня сегодня прекрасное настроение!", (10, "прекрасное")),
        ("моё настроение отличное", (10, "отличное")),
        ("у меня сегодня настроение так себе", (5, "так себе")),
        ("настроение у меня сегодня так себе", (5, "так себе")),
        ("настроение просто супер", (10, "супер")),
        ("настроение очень хорошее", (8, "хорошее")),
        ("у меня плохое настроение", (3, "плохое")),
    ],
)
def test_parse_record_variants(text, expected):
    assert parse_record(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "   ", None, 42, "настроение", "как моё настроение", "мне грустно",
     "у меня нет настроения", "настроение за неделю", "просто текст", "настроение не очень"],
)
def test_parse_record_returns_none_for_non_record_phrases(text):
    assert parse_record(text) is None


@pytest.mark.parametrize("text", ["настроение 0", "настроение 11", "настроение -1", "моё настроение 99", "настроение минус 3"])
def test_parse_record_rejects_out_of_range_numbers(text):
    with pytest.raises(MoodError):
        parse_record(text)


# ------------------------------------------------------------------- handle: запись
@pytest.mark.parametrize(
    ("phrase", "value"),
    [
        ("моё настроение 7", 7),
        ("настроение 8 из 10", 8),
        ("запиши настроение 6", 6),
        ("МОЁ НАСТРОЕНИЕ 9!", 9),
        ("настроение 10", 10),
        ("настроение 1", 1),
        ("настроение: 5", 5),
        ("настроение на 4", 4),
        ("настроение 8/10", 8),
        ("моё настроение 7, пожалуйста", 7),
        ("у меня сегодня настроение 6", 6),
        ("Запиши, пожалуйста, настроение 3", 3),
        ("настроение 7 баллов", 7),
    ],
)
def test_handle_records_numeric_phrases(mood_file, phrase, value):
    reply = handle(phrase, now=NOW)
    assert reply is not None and reply.startswith("Записала:")
    assert f"настроение {value} из 10" in reply
    entries = _entries(mood_file)
    assert len(entries) == 1
    assert entries[0]["date"] == "2026-12-21"
    assert entries[0]["value"] == value
    assert entries[0]["word"] == ""
    assert entries[0]["ts"] == NOW.timestamp()


@pytest.mark.parametrize(
    ("phrase", "value", "word"),
    [
        ("настроение отличное", 10, "отличное"),
        ("настроение прекрасное", 10, "прекрасное"),
        ("настроение супер", 10, "супер"),
        ("настроение счастливое", 10, "счастливое"),
        ("настроение хорошее", 8, "хорошее"),
        ("настроение радостное", 8, "радостное"),
        ("настроение нормальное", 6, "нормальное"),
        ("настроение обычное", 6, "обычное"),
        ("настроение спокойное", 6, "спокойное"),
        ("настроение так себе", 5, "так себе"),
        ("настроение среднее", 5, "среднее"),
        ("настроение плохое", 3, "плохое"),
        ("настроение грустное", 3, "грустное"),
        ("настроение ужасное", 1, "ужасное"),
        ("у меня сегодня прекрасное настроение", 10, "прекрасное"),
        ("У меня сегодня прекрасное настроение!", 10, "прекрасное"),
        ("моё настроение отличное", 10, "отличное"),
        ("настроение у меня сегодня так себе", 5, "так себе"),
        ("у меня сегодня настроение так себе", 5, "так себе"),
        ("настроение просто супер", 10, "супер"),
        ("настроение очень хорошее", 8, "хорошее"),
        ("у меня плохое настроение", 3, "плохое"),
    ],
)
def test_handle_records_word_phrases(mood_file, phrase, value, word):
    reply = handle(phrase, now=NOW)
    assert reply is not None and reply.startswith("Записала:")
    assert f"настроение {value} из 10" in reply
    entries = _entries(mood_file)
    assert len(entries) == 1
    assert entries[0]["value"] == value and entries[0]["word"] == word


def test_handle_repeat_same_day_replaces_entry(mood_file):
    handle("настроение отличное", now=datetime(2026, 12, 21, 9, 0))
    reply = handle("моё настроение 4", now=datetime(2026, 12, 21, 20, 0))
    assert reply and "4 из 10" in reply
    entries = _entries(mood_file)
    assert len(entries) == 1 and entries[0]["value"] == 4 and entries[0]["word"] == ""
    assert entries[0]["ts"] == datetime(2026, 12, 21, 20, 0).timestamp()


@pytest.mark.parametrize("value", [1, 2, 3, 4])
def test_low_mood_reply_is_gentle_without_commands(mood_file, value):
    reply = handle(f"моё настроение {value}", now=NOW)
    assert reply and reply.startswith("Записала:")
    low = reply.lower()
    assert ("жаль" in low) or ("рядом" in low)
    for command in ("отдохни", "улыбнись", "не грусти", "попей", "советую", "должна", "должен", "займись"):
        assert command not in low


@pytest.mark.parametrize("value", [8, 9, 10])
def test_high_mood_reply_is_warm(mood_file, value):
    reply = handle(f"моё настроение {value}", now=NOW)
    assert reply and f"настроение {value} из 10" in reply
    assert "здорово" in reply.lower()


@pytest.mark.parametrize("phrase", ["настроение 0", "настроение 11", "моё настроение 99", "настроение -1", "настроение минус 3"])
def test_handle_rejects_out_of_range_values(mood_file, phrase):
    reply = handle(phrase, now=NOW)
    assert reply is not None
    assert "1" in reply and "10" in reply
    assert not mood_file.exists()


# -------------------------------------------------------------- handle: запросы
def test_handle_today_query_before_and_after_record(mood_file):
    empty = "Ты ещё не записывал(а) настроение сегодня."
    assert handle("как моё настроение", now=NOW) == empty
    assert handle("Какое у меня настроение сегодня?", now=NOW) == empty
    handle("моё настроение 7", now=datetime(2026, 12, 21, 10, 0))
    reply = handle("как моё настроение", now=datetime(2026, 12, 21, 22, 0))
    assert reply is not None and "7" in reply and "из 10" in reply and "хорошее" in reply
    assert handle("какое у меня настроение сегодня", now=datetime(2026, 12, 21, 22, 0)) == reply
    # на следующий день записи ещё нет
    assert handle("как моё настроение", now=datetime(2026, 12, 22, 9, 0)) == empty


@pytest.mark.parametrize(
    "phrase",
    ["как моё настроение", "как мое настроение сегодня", "какое у меня настроение сегодня",
     "Покажи, какое у меня настроение!", "как настроение?", "скажи, как моё настроение",
     "покажи моё настроение", "что с моим настроением"],
)
def test_handle_today_query_variants(mood_file, phrase):
    handle("настроение отличное", now=NOW)
    reply = handle(phrase, now=NOW)
    assert reply is not None and "10" in reply and "отличное" in reply


@pytest.mark.parametrize(
    "phrase",
    ["как твоё настроение", "как поднять настроение", "какое у тебя настроение",
     "мне грустно", "мне сегодня грустно", "у меня всё плохо", "я устал",
     "у меня нет настроения", "настроение", "просто текст", "", None, 42],
)
def test_handle_does_not_intercept_empathy_or_foreign_phrases(mood_file, phrase):
    assert handle(phrase, now=NOW) is None
    assert not mood_file.exists()


def test_handle_week_stats(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    store.set("2026-12-21", 8, "хорошее")
    store.set("2026-12-20", 6, "нормальное")
    store.set("2026-12-15", 10, "отличное")
    store.set("2026-12-14", 2, "")
    store.set("2026-11-30", 1, "")
    for phrase in ("настроение за неделю", "Статистика настроения!", "покажи статистику настроения",
                   "покажи настроение за неделю"):
        reply = handle(phrase, now=datetime(2026, 12, 21, 23, 0))
        assert reply is not None
        assert "записей 3" in reply
        assert "среднее 8.0" in reply
        assert "Последняя запись: 8 из 10 (хорошее)" in reply
        assert "21 декабря" in reply
        assert reply == handle("настроение за неделю", now=datetime(2026, 12, 21, 23, 0))


def test_handle_week_stats_empty_and_old(mood_file):
    reply = handle("настроение за неделю", now=NOW)
    assert reply and "записей 0" in reply and "среднего пока нет" in reply
    store = MoodStore(now_fn=lambda: NOW)
    store.set("2026-11-01", 4, "так себе")
    reply = handle("настроение за неделю", now=NOW)
    assert reply and "записей 0" in reply and "Последняя запись: 4 из 10 (так себе)" in reply
    assert "1 ноября" in reply


def test_handle_week_average_rounding_and_comment(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    store.set("2026-12-19", 3, "плохое")
    store.set("2026-12-20", 6, "нормальное")
    store.set("2026-12-21", 10, "отличное")
    reply = handle("статистика настроения", now=NOW)
    assert reply and "записей 3" in reply and "среднее 6.3" in reply
    assert week_comment(6.33) in reply


def test_handle_delete_and_clear(mood_file):
    store = MoodStore(now_fn=lambda: NOW)
    store.set("2026-12-20", 6)
    store.record(8)
    reply = handle("удали настроение", now=NOW)
    assert reply == "Запись настроения за сегодня удалена."
    assert store.today() is None and len(store.load()) == 1
    assert handle("удали настроение", now=NOW) == "За сегодня записи настроения нет."
    assert handle("очисти настроение", now=NOW) == "Все записи настроения удалены."
    assert store.load() == []
    assert handle("очисти настроение", now=NOW) == "Записей настроения и так нет."
    assert store.load() == []
    assert json.loads(mood_file.read_text(encoding="utf-8")) == {"entries": []}


def test_handle_corrupt_json_then_record_heals(mood_file):
    mood_file.write_text("{это не json", encoding="utf-8")
    assert handle("как моё настроение", now=NOW) == "Ты ещё не записывал(а) настроение сегодня."
    reply = handle("моё настроение 9", now=NOW)
    assert reply and "9 из 10" in reply
    data = json.loads(mood_file.read_text(encoding="utf-8"))
    assert len(data["entries"]) == 1 and data["entries"][0]["value"] == 9


def test_handle_storage_error_returns_safe_message_without_raising(tmp_path, monkeypatch):
    bad_dir = tmp_path / "mood_dir"
    bad_dir.mkdir()
    monkeypatch.setattr(mood, "MOOD_PATH", bad_dir)
    reply = handle("моё настроение 7", now=NOW)
    assert reply is not None and "Не получилось сохранить" in reply
    # Временные файлы не остались.
    assert [p.name for p in tmp_path.iterdir()] == ["mood_dir"]


def test_handle_accepts_cfg_and_now_date_or_string(mood_file):
    reply = handle("моё настроение 6", now=date(2026, 12, 21), cfg=object())
    assert reply and "6 из 10" in reply
    assert _entries(mood_file)[0]["date"] == "2026-12-21"
    reply = handle("настроение 7", now="2026-12-22T08:00:00", cfg={"mood_enabled": True})
    assert reply and _entries(mood_file)[-1]["date"] == "2026-12-22"


def test_handle_is_deterministic_with_fixed_now(mood_file):
    first = handle("моё настроение 7", now=NOW)
    second = handle("моё настроение 7", now=NOW)
    assert first == second
    assert handle("как моё настроение", now=NOW) == handle("как моё настроение", now=NOW)


def test_handle_never_logs_user_text(mood_file, caplog):
    marker = "секретный-текст-настроения-54321"
    with caplog.at_level(logging.DEBUG):
        assert handle(f"мне грустно {marker}", now=NOW) is None
        assert handle("моё настроение 7", now=NOW) is not None
        assert handle("настроение", now=NOW) is None
        assert parse_record(f"настроение {marker}") is None
    assert marker not in caplog.text
    assert marker not in repr(caplog.records)
