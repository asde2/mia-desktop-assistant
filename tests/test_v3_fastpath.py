"""Мия 3.0: новые быстрые локальные команды без LLM."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.brain import fastpath, tools


@pytest.fixture()
def fake_call(monkeypatch):
    responses: dict[str, object] = {
        "notes": "Заметки и дела",
        "music": "Готово с музыкой",
        "calc": "161",
        "weather": "В Москве сейчас +5°, ясно.",
        "daily_brief": "Доброе утро! Сегодня 21 декабря 2026, понедельник.",
        "units": "10 км = 6.21 мили",
        "diary": "Запись в моём дневнике за 21 декабря: «Сегодня я выучила новый урок.»",
    }
    calls: list[tuple[str, dict]] = []

    def call(name, args):
        calls.append((name, dict(args or {})))
        value = responses.get(name)
        return value() if callable(value) else value

    monkeypatch.setattr(tools, "call", call)
    return calls, responses


CFG = SimpleNamespace(wake_words=["мия"], weather_enabled=True, city="Москва")


def test_fastpath_notes_view_and_add(fake_call) -> None:
    calls, _ = fake_call
    assert fastpath.handle("Мия, покажи заметки", cfg=CFG) == "Заметки и дела"
    assert calls[-1] == ("notes", {"action": "list"})
    assert fastpath.handle("мои дела", cfg=CFG) == "Заметки и дела"
    assert calls[-1] == ("notes", {"action": "list", "kind": "task"})
    assert fastpath.handle("запиши заметку купить хлеб", cfg=CFG) == "Заметки и дела"
    assert calls[-1] == ("notes", {"action": "add", "kind": "note", "text": "купить хлеб"})
    assert fastpath.handle("добавь задачу позвонить маме", cfg=CFG) == "Заметки и дела"
    assert calls[-1] == ("notes", {"action": "add", "kind": "task", "text": "позвонить маме"})


def test_fastpath_notes_add_empty_falls_back_to_agent(fake_call) -> None:
    calls, _ = fake_call
    assert fastpath.handle("запиши заметку", cfg=CFG) is None
    assert fastpath.handle("добавь задачу", cfg=CFG) is None
    assert calls == []


def test_fastpath_music_controls_do_not_intercept_composing(fake_call) -> None:
    calls, _ = fake_call
    assert fastpath.handle("выключи музыку", cfg=CFG) == "Готово с музыкой"
    assert calls[-1] == ("music", {"action": "stop"})
    assert fastpath.handle("поставь последнюю мелодию", cfg=CFG) == "Готово с музыкой"
    assert calls[-1] == ("music", {"action": "play"})
    assert fastpath.handle("включи свою музыку", cfg=CFG) == "Готово с музыкой"
    assert calls[-1] == ("music", {"action": "play"})
    assert fastpath.handle("покажи мои мелодии", cfg=CFG) == "Готово с музыкой"
    assert calls[-1] == ("music", {"action": "list"})
    before = len(calls)
    assert fastpath.handle("сочини весёлую мелодию", cfg=CFG) is None
    assert fastpath.handle("включи музыку", cfg=CFG) is None
    assert len(calls) == before


def test_fastpath_calc_local_and_fallbacks(fake_call) -> None:
    calls, responses = fake_call
    reply = fastpath.handle("сколько будет двадцать три умножить на семь", cfg=CFG)
    assert reply == "Получается 161."
    assert calls[-1] == ("calc", {"expression": "двадцать три умножить на семь"})
    reply = fastpath.handle("посчитай 2.5 * 4", cfg=CFG)
    assert reply == "Получается 161." and calls[-1][0] == "calc"
    responses["calc"] = "не смогла посчитать: ошибка"
    before = len(calls)
    assert fastpath.handle("сколько будет стоить поездка", cfg=CFG) is None
    assert len(calls) == before + 1
    responses["calc"] = "3.14"
    assert fastpath.handle("чему равно пи", cfg=CFG) == "Получается 3,14."


def test_fastpath_weather_default_city_and_days(fake_call) -> None:
    calls, _ = fake_call
    assert fastpath.handle("какая сегодня погода", cfg=CFG) == "В Москве сейчас +5°, ясно."
    assert calls[-1] == ("weather", {"city": "", "days": 1})
    assert fastpath.handle("какая погода на завтра", cfg=CFG) == "В Москве сейчас +5°, ясно."
    assert calls[-1] == ("weather", {"city": "", "days": 2})
    assert fastpath.handle("погода на неделю", cfg=CFG) == "В Москве сейчас +5°, ясно."
    assert calls[-1] == ("weather", {"city": "", "days": 7})
    before = len(calls)
    assert fastpath.handle("погода в Москве", cfg=CFG) is None
    assert fastpath.handle("найди в интернете погоду в москве", cfg=CFG) is None
    assert len(calls) == before
    # Сбой сети: не отвечаем локально, пусть агент попробует сам.
    _, responses = fake_call
    responses["weather"] = "не смогла узнать погоду: нет связи"
    assert fastpath.handle("какая погода", cfg=CFG) is None


def test_fastpath_daily_brief_triggers(fake_call) -> None:
    calls, _ = fake_call
    for phrase in ("мой день", "покажи сводку дня", "что у меня на сегодня по плану", "брифинг"):
        reply = fastpath.handle(phrase, cfg=CFG)
        assert reply and "Доброе утро" in reply
        assert calls[-1] == ("daily_brief", {"include_weather": True})
    assert fastpath.handle("мой день", now=SimpleNamespace(year=2026, month=12, day=21)) is not None


def test_fastpath_capabilities_mentions_new_features(fake_call) -> None:
    calls, _ = fake_call
    reply = fastpath.handle("что ты умеешь?", cfg=CFG)
    assert reply and "Мия 4.4" in reply
    for word in ("научилась", "музык", "заметк", "погод", "единиц", "Мой день", "дневник"):
        assert word.casefold() in reply.casefold()
    assert calls == []
    assert fastpath.handle("что нового в 3.1", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.2", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.3", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.4", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.5", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.6", cfg=CFG) == reply
    assert fastpath.handle("что нового в 3.0", cfg=CFG) == reply


def test_fastpath_units_conversion_local(fake_call) -> None:
    calls, _ = fake_call
    assert fastpath.handle("10 км в мили", cfg=CFG) == "10 км = 6.21 мили"
    assert calls[-1] == ("units", {"text": "10 км в мили"})
    assert fastpath.handle("сколько метров в 5 километрах", cfg=CFG) == "10 км = 6.21 мили"
    assert calls[-1][0] == "units"
    before = len(calls)
    assert fastpath.handle("5 яблок в корзине", cfg=CFG) is None
    assert len(calls) == before


def test_fastpath_diary_local(fake_call) -> None:
    calls, _ = fake_call
    reply = fastpath.handle("Мия, что у тебя на душе?", cfg=CFG)
    assert reply and "дневнике" in reply
    assert calls[-1] == ("diary", {"action": "today"})
    reply = fastpath.handle("покажи дневник Мии", cfg=CFG)
    assert reply and "дневнике" in reply
    assert calls[-1] == ("diary", {"action": "history"})
    before = len(calls)
    assert fastpath.handle("запиши в мой дневник дела", cfg=CFG) is None
    assert len(calls) == before
