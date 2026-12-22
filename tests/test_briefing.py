"""Мия 3.0: «Мой день» — дата, погода, дела, заметки, напоминания, уроки, музыка."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.brain.briefing import (
    collect_briefing,
    daily_briefing,
    format_briefing,
    format_date_ru,
    greeting_for,
)
from app.brain.learning import LessonStore
from app.brain.notes import NotesStore


def _dt(hour: int = 9, minute: int = 30) -> datetime:
    return datetime(2026, 12, 21, hour, minute)


def _notes(tmp_path: Path) -> NotesStore:
    store = NotesStore(tmp_path / "notes.json", now_fn=lambda: 1000.0)
    store.add("Позвонить врачу", kind="task", priority="high", due="2026-12-21")
    store.add("Купить корм коту", kind="task")
    store.add("Идея подарка для Ани", kind="note")
    return store


def _lessons(tmp_path: Path) -> LessonStore:
    store = LessonStore(tmp_path / "lessons.json", now_fn=lambda: 2000.0)
    store.add("Пользователь любит краткие ответы", "preference")
    return store


@pytest.mark.parametrize(
    ("hour", "expected"),
    [
        (5, "Доброе утро"), (11, "Доброе утро"), (12, "Добрый день"),
        (17, "Добрый день"), (18, "Добрый вечер"), (22, "Добрый вечер"),
        (23, "Доброй ночи"), (4, "Доброй ночи"),
    ],
)
def test_greeting_boundaries(hour: int, expected: str) -> None:
    assert greeting_for(_dt(hour)) == expected


def test_format_date_ru() -> None:
    assert format_date_ru(_dt()) == "21 декабря 2026, понедельник"


def test_daily_briefing_includes_everything(tmp_path: Path) -> None:
    cfg = SimpleNamespace(city="Казань", weather_enabled=True)
    lesson_store = _lessons(tmp_path)
    weather_calls = []

    def weather(city: str, days: int) -> str:
        weather_calls.append((city, days))
        return f"Погода в {city}: сейчас −4°, ощущается −8°, небольшой снег."

    reminders = [(_dt(10, 0).timestamp(), "Позвонить маме")]
    music = [{"title": "Тёплый полёт", "style": "happy", "bpm": 112.0}]
    text = daily_briefing(
        cfg=cfg,
        now=_dt(),
        notes_store=_notes(tmp_path),
        lesson_store=lesson_store,
        reminders=reminders,
        music_pieces=music,
        weather_provider=weather,
    )
    assert weather_calls == [("Казань", 2)]
    assert "Доброе утро! Сегодня 21 декабря 2026, понедельник." in text
    assert "Погода в Казань" in text or "Погода в Казани" in text
    assert "Открытые дела (2):" in text
    assert "☐ Позвонить врачу (важно, срок: сегодня)" in text
    assert "Купить корм коту" in text
    assert "Идея подарка для Ани" in text
    assert "Напоминания:" in text and "через 30 мин., в 10:00" in text and "Позвонить маме" in text
    assert "Пользователь любит краткие ответы" in text
    assert "«Тёплый полёт»" in text and "happy, 112.0 bpm" in text
    # Заметка не дублируется как дело, список дел — отдельный.
    assert text.count("Купить корм коту") == 1


def test_briefing_handles_empty_day(tmp_path: Path) -> None:
    empty_notes = NotesStore(tmp_path / "empty-notes.json")
    empty_lessons = LessonStore(tmp_path / "empty-lessons.json")
    data = collect_briefing(
        cfg=SimpleNamespace(city="Москва", weather_enabled=False),
        now=_dt(14),
        notes_store=empty_notes,
        lesson_store=empty_lessons,
        reminders=[],
        music_pieces=[],
        include_weather=True,
    )
    assert data["weather"] == "" and data["weather_failed"] is False
    text = format_briefing(data)
    assert text.startswith("Добрый день!")
    assert "Открытых дел нет" in text
    assert "Погоду" not in text
    assert "Напоминания:" not in text
    assert "Моя последняя пьеса" not in text
    assert "Недавно я выучила" not in text


def test_briefing_weather_failure_is_graceful(tmp_path: Path) -> None:
    def broken(city: str, days: int) -> str:
        raise RuntimeError("no network")

    data = collect_briefing(
        cfg=SimpleNamespace(city="Москва", weather_enabled=True),
        now=_dt(),
        notes_store=_notes(tmp_path),
        lesson_store=LessonStore(tmp_path / "l.json"),
        reminders=[],
        music_pieces=[],
        weather_provider=broken,
    )
    assert data["weather_failed"] is True and data["weather"] == ""
    text = format_briefing(data)
    assert "Погоду сейчас узнать не удалось" in text
    assert "Позвонить врачу" in text


def test_briefing_include_weather_false_skips_provider(tmp_path: Path) -> None:
    called = []

    def provider(city: str, days: int) -> str:
        called.append(city)
        return "Погода"

    text = daily_briefing(
        cfg=SimpleNamespace(city="Москва", weather_enabled=True),
        now=_dt(),
        notes_store=NotesStore(tmp_path / "n.json"),
        lesson_store=LessonStore(tmp_path / "l.json"),
        reminders=[],
        music_pieces=[],
        weather_provider=provider,
        include_weather=False,
    )
    assert called == [] and "Погода" not in text


def test_briefing_overdue_and_tomorrow_labels(tmp_path: Path) -> None:
    store = NotesStore(tmp_path / "n.json", now_fn=lambda: 1.0)
    store.add("Просроченное дело", kind="task", due="2026-12-20")
    store.add("Завтрашнее дело", kind="task", due="2026-12-22")
    text = daily_briefing(
        cfg=SimpleNamespace(city="Москва", weather_enabled=False),
        now=_dt(),
        notes_store=store,
        lesson_store=LessonStore(tmp_path / "l.json"),
        reminders=[],
        music_pieces=[],
    )
    assert "срок: просрочено с 20.12" in text
    assert "срок: завтра" in text


def test_briefing_tolerates_broken_stores(tmp_path: Path) -> None:
    class BrokenNotes:
        def pending_tasks(self, limit=5):
            raise RuntimeError("boom")

        def recent_notes(self, limit=3):
            raise RuntimeError("boom")

    class BrokenLessons:
        def recent(self, limit=2):
            raise RuntimeError("boom")

    text = daily_briefing(
        cfg=SimpleNamespace(city="Москва", weather_enabled=False),
        now=_dt(),
        notes_store=BrokenNotes(),
        lesson_store=BrokenLessons(),
        reminders=[("bad", "напоминание")],
        music_pieces=[],
    )
    assert "Открытых дел нет" in text
    assert "Позвонить" not in text
