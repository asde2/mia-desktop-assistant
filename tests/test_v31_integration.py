"""Приёмка Мии 3.1: 20 идей команды + диагностика через extras, fastpath и tool."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import app
from app import music as music_pkg
from app.brain import diagnostics, extras, fastpath, prompt, tools
from app.brain import diary as diary_mod
from app.brain import games, learning as learning_mod
from app.brain import mood as mood_mod
from app.brain import notes as notes_mod
from app.brain import organizer, timing, weather

NOW = datetime(2026, 12, 21, 12, 0)
CFG = SimpleNamespace(
    wake_words=["мия"], city="Москва", weather_enabled=True,
    translate_enabled=True, self_learning_enabled=True, diary_enabled=True,
)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(notes_mod, "NOTES_PATH", tmp_path / "notes.json")
    monkeypatch.setattr(diary_mod, "DIARY_PATH", tmp_path / "diary.json")
    monkeypatch.setattr(learning_mod, "LESSONS_PATH", tmp_path / "lessons.json")
    monkeypatch.setattr(organizer, "SHOPPING_PATH", tmp_path / "shopping.json")
    monkeypatch.setattr(organizer, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(timing, "FOCUS_PATH", tmp_path / "focus.json")
    monkeypatch.setattr(mood_mod, "MOOD_PATH", tmp_path / "mood.json")
    timing.STOPWATCH.reset()
    games.reset_state()
    extras.reset_state()
    timer_calls: list[tuple[float, str]] = []

    def fake_timer(minutes, label):
        timer_calls.append((float(minutes), label))
        return f"Напоминание через {minutes:g} мин — {label}."

    monkeypatch.setattr(timing, "_call_timer", fake_timer)
    monkeypatch.setattr(
        weather, "window_answer",
        lambda city, hours=3, **kwargs: (
            f"В {city} лучшее окно для прогулки: с 15:00 до 18:00, облачно, "
            "вероятность осадков до 20%."
        ),
    )
    monkeypatch.setattr(diagnostics, "collect_counts", lambda: {
        "lessons": 2, "notes": 1, "tasks": 3, "diary": 1, "music": 1,
    })
    monkeypatch.setattr(diagnostics, "_key_present", lambda cfg: True)
    return SimpleNamespace(tmp_path=tmp_path, timer_calls=timer_calls)


def test_extras_registry_and_feature_labels() -> None:
    assert set(extras.MODULE_NAMES) == {
        "timing", "organizer", "timefacts", "textkit", "randomizer",
        "games", "fun", "mood", "diagnostics",
        "numberkit", "coder", "personal", "deskhelp", "almanac",
        "trivia", "kitchenideas", "namegen", "mathplay",
        "creative", "wellbeing", "capsule",
        "hands", "dialog_memory", "companion", "humor",
    }
    assert len(extras.available_features()) == 25
    assert all(":" in line and len(line) > 10 for line in extras.available_features())
    assert extras.handle is extras.extra_handle


def test_all_twenty_ideas_and_diagnostics_through_dispatcher(env, monkeypatch) -> None:
    """Один и тот же вход extra_handle отвечает на все 20 идей и бонус."""
    cases = [
        ("запусти секундомер", "Секундомер"),
        ("начни помодоро на 15 минут", "Фокус на 15 минут запущен"),
        ("свари яйцо вкрутую", "9"),
        ("подыши со мной", "4"),
        ("добавь в список покупок молоко и хлеб", "молоко"),
        ("покажи список покупок", "☐ молоко"),
        ("пятничная разборка", "Зависших дел нет"),
        ("план на неделю", "свободная неделя"),
        ("экспортируй заметки", "Экспортировала заметки в файл"),
        ("сколько дней до 8 марта?", "77"),
        ("который час в Токио?", "UTC+9"),
        ("какой сегодня праздник?", "День рождения Мии"),
        ("когда лучше выйти гулять?", "окно для прогулки"),
        ("переведи 2026 в римские", "MMXXVI"),
        ("переведи привет в азбуку морзе", "по-морзянке"),
        ("транслит Привет, Мия", "Privet, Miya"),
        ("сколько слов в тексте Привет, мир! Как дела?", "Слов: 4"),
        ("брось монетку", ("Орёл", "Решка")),
        ("сыграй в камень ножницы бумага камень", "Счёт:"),
        ("скажи комплимент", ""),
        ("моё настроение 7", ""),
        ("проверь себя", "Диагностика Мии 4.4"),
    ]
    for phrase, expected in cases:
        reply = extras.extra_handle(phrase, now=NOW, cfg=CFG)
        assert isinstance(reply, str) and reply.strip(), f"нет ответа на {phrase!r}"
        if isinstance(expected, tuple):
            assert any(word in reply for word in expected), f"{phrase!r}: {reply!r}"
        elif expected:
            assert expected in reply, f"{phrase!r}: {reply!r}"
    # Пятничная разборка, план и дневник действительно доступны как 4+4 идеи:
    assert extras.extra_handle("как моё настроение", now=NOW, cfg=CFG)
    assert "7" in extras.extra_handle("как моё настроение", now=NOW, cfg=CFG)
    assert extras.extra_handle("загадай загадку", now=NOW, cfg=CFG)
    assert extras.extra_handle("расскажи шутку", now=NOW, cfg=CFG)
    assert extras.extra_handle("цитата дня", now=NOW, cfg=CFG)
    assert extras.extra_handle("скажи тост", now=NOW, cfg=CFG)
    assert (env.tmp_path / "exports").exists()
    assert any(m == 15.0 and "Помодоро" in label for m, label in env.timer_calls)
    assert any(m == 9.0 for m, _ in env.timer_calls)


def test_every_feature_has_a_dispatcher_owner(env) -> None:
    phrases = {
        "timing": "подыши со мной", "organizer": "план на неделю",
        "timefacts": "сколько дней до 8 марта?", "textkit": "переведи 2026 в римские",
        "randomizer": "брось монетку", "games": "загадай загадку",
        "fun": "расскажи шутку", "mood": "настроение за неделю",
        "diagnostics": "проверь себя",
    }
    for name, phrase in phrases.items():
        reply = extras.extra_handle(phrase, now=NOW, cfg=CFG)
        assert reply, f"модуль {name} не ответил на {phrase!r}"
        module = __import__(f"app.brain.{name}", fromlist=["handle"])
        direct = module.handle(phrase, now=NOW, cfg=CFG)
        assert direct is not None


def test_fastpath_uses_extras_with_original_punctuation(env) -> None:
    # Даты — с вопросительным знаком; морзе — с точками, тире и слэшами.
    reply = fastpath.handle("Мия, сколько дней до 8 марта?", cfg=CFG, now=NOW)
    assert reply and "77" in reply
    morse = ".... . .-.. .-.. --- / .-- --- .-. .-.. -.."
    reply = fastpath.handle("Мия, расшифруй морзе " + morse, cfg=CFG, now=NOW)
    assert reply and "hello world" in reply.lower()
    reply = fastpath.handle("Мия, который час в Токио?", cfg=CFG, now=NOW)
    assert reply and "UTC+9" in reply
    assert fastpath.handle("расскажи историю про китов", cfg=CFG, now=NOW) is None


def test_extras_ignores_foreign_phrases(env) -> None:
    for phrase in ("расскажи историю про китов", "открой блокнот", "который час", "как дела"):
        assert extras.extra_handle(phrase, now=NOW, cfg=CFG) is None, phrase


def test_extras_tool_registered_and_answers(env) -> None:
    specs = {s["function"]["name"]: s["function"] for s in tools.TOOL_SPECS}
    assert "extras" in specs and callable(tools.DISPATCH["extras"])
    assert specs["extras"]["parameters"]["required"] == ["text"]
    assert tools.call("extras", {"text": "переведи 2026 в римские"}) == "2026 римскими цифрами — MMXXVI."
    # С неизвестной фразой инструмент не молчит, а подсказывает переформулировать.
    unknown = tools.call("extras", {"text": "абракадабра квантовая"})
    assert "не поняла" in unknown and "что ты умеешь" in unknown
    assert "напиши" in tools.call("extras", {"text": ""})


def test_prompt_and_capabilities_describe_3_1() -> None:
    text = prompt.system_prompt("Мия", "")
    low = text.casefold()
    for name in ("extras", "покупк", "секундомер", "помодоро", "морзе", "загадк", "настроен", "диагностик"):
        assert name in low, f"в промпте нет {name}"
    reply = fastpath.handle("что ты умеешь?", cfg=CFG)
    assert reply and "Мия 4.4" in reply
    for word in ("секундомер", "покупок", "морзянка", "настроения", "дневник"):
        assert word in reply.casefold()
    assert fastpath.handle("что нового в 3.1?", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.2?", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.3?", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.4?", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.5?", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.6?", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.0?", cfg=CFG) == reply
    assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")


def test_mood_tracker_roundtrip_via_extras(env, monkeypatch) -> None:
    reply = extras.extra_handle("моё настроение 4", now=NOW, cfg=CFG)
    assert reply and "4" in reply
    today = extras.extra_handle("как моё настроение", now=NOW, cfg=CFG)
    assert today and "4" in today
    week = extras.extra_handle("настроение за неделю", now=NOW, cfg=CFG)
    assert week and ("4" in week or "4," in week or "4." in week)
    data = (env.tmp_path / "mood.json").read_text(encoding="utf-8")
    assert "2026-12-21" in data


def test_shopping_roundtrip_via_extras(env) -> None:
    assert "молоко" in extras.extra_handle("добавь в список покупок молоко", now=NOW, cfg=CFG)
    assert "☐ молоко" in extras.extra_handle("покажи список покупок", now=NOW, cfg=CFG)
    reply = extras.extra_handle("я купил молоко", now=NOW, cfg=CFG)
    assert reply and "молоко" in reply
    assert "молоко" not in extras.extra_handle("покажи список покупок", now=NOW, cfg=CFG).replace("Список покупок", "")


def test_export_creates_markdown_in_isolated_dir(env) -> None:
    reply = extras.extra_handle("экспортируй всё", now=NOW, cfg=CFG)
    assert reply and "Экспортировала всё в файл" in reply
    files = list((env.tmp_path / "exports").glob("all-*.md"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "Заметки и дела" in text and "Дневник" in text and "Уроки" in text


def test_weather_window_phrase_uses_weather(env, monkeypatch) -> None:
    reply = extras.extra_handle("когда лучше выйти гулять?", now=NOW, cfg=CFG)
    assert reply and "с 15:00 до 18:00" in reply and "Москва" in reply
    # При выключенной погоде обработчик отвечает понятно, не падает.
    off = extras.extra_handle("когда лучше выйти гулять?", now=NOW, cfg=SimpleNamespace(city="Москва", weather_enabled=False))
    assert off and "отключена" in off.casefold()
