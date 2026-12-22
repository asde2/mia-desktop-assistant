"""Мия 3.0: «Дневник Мии» — одна личная строка в день."""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.brain import diary as diary_mod
from app.brain import tools
from app.brain.diary import (
    DiaryStore,
    collect_stats,
    daily_line,
    diary_answer,
    format_diary,
    generate_line,
)
from app.brain.learning import LessonStore
from app.brain.notes import NotesStore


def _dt(hour: int = 12) -> datetime:
    return datetime(2026, 12, 21, hour, 0)


def test_diary_store_one_entry_per_day_and_persistence(tmp_path: Path) -> None:
    path = tmp_path / "diary.json"
    store = DiaryStore(path, now_fn=lambda: 1000.0)
    first, created = store.add("Первый день был тёплым.", date_value="2026-12-20")
    assert created and first and first["date"] == "2026-12-20"
    dup, created_again = store.add("Другая строка того же дня.", date_value="2026-12-20")
    assert created_again is False and dup["text"] == first["text"]
    second, created_next = store.add("Второй день — новая строка.", date_value=_dt())
    assert created_next and second["date"] == "2026-12-21"
    assert store.add("", date_value="2026-12-22") == (None, False)

    reloaded = DiaryStore(path)
    assert [x["date"] for x in reloaded.load()] == ["2026-12-21", "2026-12-20"]
    assert reloaded.today(_dt())["text"] == "Второй день — новая строка."
    assert reloaded.today("2026-12-19") is None
    assert len(reloaded.recent(1)) == 1


def test_diary_store_tolerates_corrupt_json_and_clear(tmp_path: Path) -> None:
    path = tmp_path / "diary.json"
    path.write_text("{сломано", encoding="utf-8")
    store = DiaryStore(path)
    assert store.load() == []
    entry, created = store.add("После сбоя всё снова пишется.", date_value="2026-12-21")
    assert created and entry
    assert store.clear() == 1
    assert store.load() == []
    assert store.clear() == 0


def test_diary_store_deduplicates_corrupt_dates_and_limits(tmp_path: Path) -> None:
    path = tmp_path / "diary.json"
    path.write_text(json.dumps({"entries": [
        {"date": "2026-12-21", "text": "Первая"},
        {"date": "2026-12-21", "text": "Дубликат"},
        "мусор",
        {"date": "2026-12-20", "text": "  "},
    ]}, ensure_ascii=False), encoding="utf-8")
    store = DiaryStore(path)
    items = store.load()
    assert len(items) == 1 and items[0]["text"] == "Первая"
    small = DiaryStore(tmp_path / "small.json", max_entries=5)
    for day in range(1, 8):
        small.add(f"День {day}", date_value=f"2026-12-{day:02d}")
    assert [x["date"] for x in small.load()] == [
        "2026-12-07", "2026-12-06", "2026-12-05", "2026-12-04", "2026-12-03",
    ]


def test_generate_line_reflects_real_events_and_is_deterministic() -> None:
    stats = {
        "lessons_today": 2, "tasks_done_today": 3, "open_tasks": 1,
        "music_today": 1, "latest_music_title": "Тёплый полёт",
    }
    first = generate_line(_dt(), stats)
    assert first == generate_line(_dt(), stats)
    assert "2 новых урока" in first and "«Тёплый полёт»" in first or "новых урока" in first
    assert "3 дела" in first
    assert first.startswith("Сегодня ")
    assert "сегодня сегодня" not in first.casefold()
    assert len(first) <= 320
    different_day = generate_line(datetime(2026, 12, 22, 12), stats)
    assert isinstance(different_day, str) and different_day
    quiet = generate_line(_dt(), {})
    assert quiet and "Сегодня я выучила" not in quiet
    assert any(word in quiet.casefold() for word in ("тихо", "слушала", "спокойно", "рядом", "день прошёл"))


def test_generate_line_plural_forms() -> None:
    one = generate_line(_dt(), {"lessons_today": 1, "tasks_done_today": 1, "open_tasks": 0})
    assert "1 новый урок" in one and "1 дело" in one
    assert "Список дел пуст" in one
    two = generate_line(_dt(), {"lessons_today": 2, "tasks_done_today": 2, "open_tasks": 5})
    assert "2 новых урока" in two and "2 дела" in two
    assert "Впереди ещё 5 дел" in two
    five = generate_line(_dt(), {"lessons_today": 5, "tasks_done_today": 5, "open_tasks": 0})
    assert "5 новых уроков" in five and "5 дел" in five


def test_daily_line_creates_once_and_reuses_stats(tmp_path: Path) -> None:
    store = DiaryStore(tmp_path / "diary.json", now_fn=lambda: 1000.0)
    calls: list[datetime] = []

    def stats(dt: datetime) -> dict:
        calls.append(dt)
        return {"lessons_today": 1, "tasks_done_today": 0, "open_tasks": 0, "music_today": 0}

    first = daily_line(now=_dt(9), store=store, stats_provider=stats)
    second = daily_line(now=_dt(22), store=store, stats_provider=stats)
    assert len(calls) == 1
    assert first["text"] == second["text"] and first["date"] == "2026-12-21"
    third = daily_line(now=datetime(2026, 12, 22, 9), store=store, stats_provider=stats)
    assert len(calls) == 2 and third["date"] == "2026-12-22" and third["text"] != first["text"]


def test_collect_stats_with_real_local_stores(tmp_path: Path, monkeypatch) -> None:
    from app.brain import learning as learning_mod
    from app.brain import notes as notes_mod

    monkeypatch.setattr(learning_mod, "LESSONS_PATH", tmp_path / "lessons.json")
    monkeypatch.setattr(notes_mod, "NOTES_PATH", tmp_path / "notes.json")
    lessons = LessonStore(tmp_path / "lessons.json", now_fn=lambda: _dt().timestamp())
    lessons.add("Пользователь любит краткие ответы", "preference", source="auto", auto=True)
    notes = NotesStore(tmp_path / "notes.json", now_fn=lambda: _dt().timestamp())
    notes.add("Сделать зарядку", kind="task")
    notes.add("Позвонить другу", kind="task")
    notes.add("Остаться открытым делом", kind="task")
    notes.complete("сделать зарядку")
    notes.add("Идея для подарка", kind="note")
    music = [
        {"created": _dt().timestamp(), "title": "Утренний свет"},
        {"created": datetime(2026, 12, 20, 12).timestamp(), "title": "Вчерашняя"},
    ]
    stats = collect_stats(_dt(), lesson_store=lessons, notes_store=notes, music_pieces=music)
    assert stats == {
        "lessons_today": 1, "tasks_done_today": 1, "open_tasks": 2,
        "music_today": 1, "latest_music_title": "Утренний свет",
    }


def test_format_and_answer_empty_and_history(tmp_path: Path) -> None:
    store = DiaryStore(tmp_path / "diary.json", now_fn=lambda: 1000.0)
    assert "пока пуст" in format_diary(store)
    store.add("Первый тёплый день.", date_value="2026-12-20")
    store.add("Второй день с музыкой.", date_value="2026-12-21")
    history = format_diary(store, limit=5)
    assert history.startswith("Мой дневник:") and "21 декабря" in history and "20 декабря" in history
    today = diary_answer("today", now=_dt(), store=store)
    assert today.startswith("Запись в моём дневнике за 21 декабря") and "Второй день с музыкой." in today
    listed = diary_answer("history", now=_dt(), store=store)
    assert listed == history
    created = diary_answer(
        "today", now=datetime(2026, 12, 22, 10), store=store,
        stats_provider=lambda dt: {"lessons_today": 1, "tasks_done_today": 0, "open_tasks": 1, "music_today": 0},
    )
    assert "я выучила 1 новый урок" in created
    assert store.today(date(2026, 12, 22))["text"] in created


def test_diary_tool_and_gate(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(tools, "_feature_enabled", lambda attr: True)
    monkeypatch.setattr(diary_mod, "DIARY_PATH", tmp_path / "diary.json")
    monkeypatch.setattr(diary_mod, "collect_stats", lambda dt, **kw: {
        "lessons_today": 0, "tasks_done_today": 1, "open_tasks": 0,
        "music_today": 0, "latest_music_title": "",
    })
    today = tools.call("diary", {"action": "today"})
    assert "Запись в моём дневнике" in today and "1 дело" in today
    again = tools.call("diary", {"action": "today"})
    assert again == today
    history = tools.call("diary", {"action": "history"})
    assert "Мой дневник:" in history and "1 дело" in history
    monkeypatch.setattr(tools, "_feature_enabled", lambda attr: False)
    assert "отключён" in tools.call("diary", {"action": "today"})
