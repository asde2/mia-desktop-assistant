"""Мия 3.0: инструменты notes / weather / units / music (play, stop, list)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.brain import notes as notes_mod
from app.brain import tools
from app.brain import weather as weather_mod
from app.brain import learning as learning_mod
from app.brain import briefing as briefing_mod


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setattr(tools, "_feature_enabled", lambda attr: True)


# -------------------------------------------------------------------- notes
def test_notes_tool_add_list_complete_remove_clear(monkeypatch, tmp_path, enabled) -> None:
    monkeypatch.setattr(notes_mod, "NOTES_PATH", tmp_path / "notes.json")
    added = tools.call("notes", {"action": "add", "text": "Купить молоко", "kind": "note"})
    assert "Записала заметку: Купить молоко" in added and "id" in added
    dup = tools.call("notes", {"action": "add", "text": "купить молоко!"})
    assert "уже записано" in dup
    added_task = tools.call("notes", {
        "action": "add", "text": "Позвонить врачу", "kind": "task",
        "priority": "high", "due": "2026-12-25",
    })
    assert "Записала дело: Позвонить врачу" in added_task
    assert "id" in added_task
    lower = tools.call("notes", {"action": "add", "text": "Полить цветы", "kind": "task"})
    assert "Записала дело" in lower

    listed = tools.call("notes", {"action": "list"})
    assert "Дела:" in listed and "☐ Позвонить врачу" in listed and "высокий приоритет" in listed
    assert "срок 2026-12-25" in listed and "Заметки:" in listed and "Купить молоко" in listed
    tasks_only = tools.call("notes", {"action": "list", "kind": "task"})
    assert "Позвонить врачу" in tasks_only and "Купить молоко" not in tasks_only

    completed = tools.call("notes", {"action": "complete", "query": "позвонить врачу"})
    assert "Готово: Позвонить врачу" in completed
    done_list = tools.call("notes", {"action": "list", "include_done": True})
    assert "☑ Позвонить врачу" in done_list
    missing = tools.call("notes", {"action": "complete", "query": "нет такого дела"})
    assert "не нашла" in missing
    empty_target = tools.call("notes", {"action": "complete", "query": ""})
    assert "укажи" in empty_target

    removed = tools.call("notes", {"action": "remove", "target": "полить цветы"})
    assert "Удалила записей: 1" in removed
    assert "Полить цветы" not in tools.call("notes", {"action": "list", "include_done": True})
    cleared = tools.call("notes", {"action": "clear"})
    assert "Очистила" in cleared
    assert "Заметок пока нет" in tools.call("notes", {"action": "list"})
    assert "Заметок и дел и так нет" in tools.call("notes", {"action": "clear"})
    assert "не поняла действие" in tools.call("notes", {"action": "dance"})
    assert "нечего записывать" in tools.call("notes", {"action": "add", "text": ""})


def test_notes_tool_gate(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(tools, "_feature_enabled", lambda attr: attr != "notes_enabled")
    out = tools.call("notes", {"action": "list"})
    assert "отключены" in out


# ------------------------------------------------------------------ weather
def test_weather_tool_uses_config_city_and_clamps(monkeypatch, enabled) -> None:
    seen: list[tuple] = []

    def fake_answer(city, days=2, **kwargs):
        seen.append((city, days))
        return f"Погода в {city}: ясно."

    monkeypatch.setattr(tools, "_load_cfg", lambda: SimpleNamespace(city="Казань"))
    monkeypatch.setattr(weather_mod, "weather_answer", fake_answer)
    assert "Казань" in tools.call("weather", {"city": "", "days": 99})
    assert seen[-1] == ("Казань", 7)
    assert "Сочи" in tools.call("weather", {"city": "Сочи", "days": 0})
    assert seen[-1] == ("Сочи", 1)
    assert "Сочи" in tools.call("weather", {"city": "Сочи", "days": "плохо"})
    assert seen[-1] == ("Сочи", 2)


def test_weather_tool_errors_are_friendly(monkeypatch, enabled) -> None:
    monkeypatch.setattr(tools, "_load_cfg", lambda: SimpleNamespace(city="Москва"))

    def fail(city, days=2, **kwargs):
        raise weather_mod.WeatherError("город не найден")

    monkeypatch.setattr(weather_mod, "weather_answer", fail)
    out = tools.call("weather", {"city": "Атлантида", "days": 1})
    assert "не смогла узнать погоду" in out and "город не найден" in out
    monkeypatch.setattr(tools, "_feature_enabled", lambda attr: False)
    assert "отключена" in tools.call("weather", {})


# -------------------------------------------------------------------- units
def test_units_tool_offline(monkeypatch, enabled) -> None:
    assert tools.call("units", {"text": "10 км в мили"}) == "10 км = 6.21 мили"
    assert "212 °F" in tools.call("units", {"text": "100 градусов цельсия в фаренгейты"})
    assert "2500 мл" in tools.call("units", {"expression": "2.5 литра -> миллилитры"})
    bad = tools.call("units", {"text": "10 кг в километры"})
    assert "не смогла перевести единицы" in bad
    assert "напиши" in tools.call("units", {"text": ""})
    assert "не поняла" in tools.call("units", {"text": "просто текст без чисел"})


# -------------------------------------------------------------------- music
def test_music_tool_play_last_named_seed_and_stop(monkeypatch, tmp_path, enabled) -> None:
    from app.music import composer
    import app.music as music_pkg

    monkeypatch.setattr(composer, "MUSIC_DIR", tmp_path)
    # Создаём две короткие пьесы вручную через композитор (без реального проигрывания).
    p1 = composer.compose_music("спокойный вечер", style="calm", bars=2, seed=101, output_dir=tmp_path)
    p2 = composer.compose_music("весёлое утро", style="happy", bars=2, seed=202, output_dir=tmp_path)
    played: list[str] = []
    stopped: list[bool] = []
    monkeypatch.setattr(music_pkg, "play_wav", lambda path: played.append(str(path)) or True)
    monkeypatch.setattr(music_pkg, "stop_playback", lambda: stopped.append(True))

    out = tools.call("music", {"action": "play"})
    assert "Включаю" in out and played
    assert played[-1] == p2["wav_path"]
    out = tools.call("music", {"action": "play", "title": p1["title"]})
    assert "Включаю" in out and played[-1] == p1["wav_path"]
    out = tools.call("music", {"action": "play", "seed": 202})
    assert "Включаю" in out and played[-1] == p2["wav_path"]
    missing = tools.call("music", {"action": "play", "title": "несуществующая пьеса"})
    assert "не нашла" in missing
    stop = tools.call("music", {"action": "stop"})
    assert "Остановила" in stop and stopped


def test_music_tool_play_none_and_unplayable(monkeypatch, tmp_path, enabled) -> None:
    from app.music import composer
    import app.music as music_pkg

    monkeypatch.setattr(composer, "MUSIC_DIR", tmp_path)
    assert "не сочинила" in tools.call("music", {"action": "play"})
    monkeypatch.setattr(music_pkg, "play_wav", lambda path: False)
    piece = composer.compose_music("тихий вечер", style="calm", bars=2, seed=1, output_dir=tmp_path)
    out = tools.call("music", {"action": "play"})
    assert "не смогла включить" in out and Path(piece["wav_path"]).name in out


# ------------------------------------------------------------- daily_brief
def test_daily_brief_tool_uses_briefing(monkeypatch, enabled) -> None:
    captured = {}

    def fake_brief(include_weather=True):
        captured["include_weather"] = include_weather
        return "Доброе утро! Сегодня 21 декабря."

    monkeypatch.setattr(briefing_mod, "daily_briefing", fake_brief)
    assert "Доброе утро" in tools.call("daily_brief", {"include_weather": False})
    assert captured["include_weather"] is False
    assert "Доброе утро" in tools.call("daily_brief", {})
    assert captured["include_weather"] is True
