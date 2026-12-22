"""Мия 3.5: быстрый голосовой режим для лёгких реплик (fastvoice/Agent/Pipeline)."""
from __future__ import annotations

import copy
import json
import logging
import queue
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app import config as cfgmod
from app import pipeline as pmod
from app.brain import fastpath, fastvoice, prompt, tools
from app.brain.agent import Agent
from app.brain.fastvoice import (
    FAST_CARE_LIMIT,
    FAST_MEMORY_LIMIT,
    HURRY_MARKERS,
    LIGHT_MAX_CHARS,
    LIGHT_MAX_WORDS,
    build_fast_prompt,
    fast_decision,
    fast_history,
    is_hurry,
    is_light_turn,
)
from app.brain.llm import LLMError
from app.config import Config
from app.ui_state import UiState


# ===========================================================================
# 1. is_hurry / is_light_turn
# ===========================================================================
@pytest.mark.parametrize(
    "text",
    [
        "быстро", "Быстрее!", "скажи побыстрее", "поскорее", "Скорее, я жду",
        "я тороплюсь", "тороплюсь!", "мне некогда", "на бегу", "я на бегу",
        "в двух словах", "объясни кратко", "покороче", "бегом", "сейчас убегаю",
        "убегаю", "в спешке", "я спешу", "по-быстрому", "давай быстрее",
        "Мне надо быстро, пожалуйста",
    ],
)
def test_is_hurry_positive_markers(text: str) -> None:
    assert is_hurry(text) is True, text


@pytest.mark.parametrize(
    "text",
    [
        "", "   ", "привет", "не тороплюсь", "не быстро", "Я вовсе не тороплюсь",
        "далеко не быстро", "не очень быстро", "совсем не быстро", "не спешу",
        "я не на бегу", "не, быстро не надо", "без спешки", "скорее всего дождь",
        "скорее всего будет холодно", "скорее бы домой",
        "мне не некогда", "некто иной", "быстрота движений",
    ],
)
def test_is_hurry_negatives_and_false_positives(text: str) -> None:
    assert is_hurry(text) is False, text


def test_hurry_markers_export_has_required_examples() -> None:
    for marker in (
        "быстро", "поскорее", "скорее", "тороплюсь", "на бегу", "некогда",
        "в двух словах", "кратко", "покороче", "бегом", "сейчас убегаю",
    ):
        assert marker in HURRY_MARKERS, marker


@pytest.mark.parametrize(
    "text",
    [
        "Как дела?",
        "Что думаешь о фильме «Начало»?",
        "Почему небо синее?",
        "Кто такой Пушкин?",
        "Посоветуй фильм на вечер",
        "Как лучше выспаться?",
        "Как думаешь, стоит ли учить второй язык?",
        "Что такое квантовая физика?",
        "Подскажи, как приготовить борщ",
        "Твоё мнение о джазе?",
        "Расскажи анекдот",
        "Привет",
        "Спасибо, ты классная",
        "Мне грустно, посоветуй что-нибудь тёплое",
        "Мия, как дела?",
        "Привет, как дела?",
        "Погоди, а что думаешь о кошках?",
        "Куда лучше поехать отдыхать весной?",
        "Интересно, почему кошки мурчат?",
        "В чём разница между джазом и блюзом?",
        "Что почитать на выходных?",
        "Как перестать откладывать дела?",
        "Скажи коротко, в чём смысл дзена",
    ],
)
def test_is_light_turn_positive_conversational_and_advice(text: str) -> None:
    assert is_light_turn(text) is True, text


def test_is_light_turn_limits_and_short_broad_voice_requests() -> None:
    # Новые пределы: до ~280 знаков и ~45 слов; разговорные реплики не обязаны
    # начинаться с вопросительного слова.
    assert LIGHT_MAX_CHARS == 280 and LIGHT_MAX_WORDS == 45
    max_text = "а " * 44 + "ок"  # 45 слов, длина < 280
    assert len(max_text.split()) == 45
    assert is_light_turn(max_text) is True
    assert is_light_turn("а " * 46) is False
    around = "Посоветуй " + "очень длинное описание " * 9
    assert len(around) <= 280 and is_light_turn(around) is True
    long_text = "Расскажи подробно " + ("очень длинное описание " * 20)
    assert len(long_text) > 280 and is_light_turn(long_text) is False
    assert is_light_turn("") is False
    assert is_light_turn("   ... !!! ") is False
    assert is_light_turn(None) is False  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "text",
    [
        "Открой блокнот", "Закрой окно", "Запусти калькулятор",
        "Найди рецепт", "Поищи в интернете", "Ищи адрес", "Искать не надо",
        "Какая погода?", "Погода на завтра", "Курс доллара?", "Новости?",
        "Пробки на дороге?", "Расписание электричек?", "Переведи слово cat",
        "Посчитай 2+2", "Сколько будет 2+2?", "Сколько равно 2+2?",
        "Напомни позвонить маме", "Запомни это", "Запиши в заметки",
        "Заметка на завтра", "Мои дела", "Что по задачам?", "Список дел",
        "Покажи экран", "Прочитай письмо", "Посмотри окно", "Проверь почту",
        "Исправь ошибку", "Создай файл", "Удали папку", "Переименуй файл",
        "Скопируй текст", "Вставь текст", "Сделай скриншот", "Отправь сообщение",
        "Напиши письмо", "Позвони маме", "Включи музыку", "Выключи звук",
        "Поставь таймер", "Громкость на 50", "Музыка громче", "Мелодия на телефон",
        "Файл готов?", "Папка с фото", "Сайт открыт?", "Дай ссылку",
        "Окно браузера", "Мышь не двигается", "Клавиши заедают", "Нажми кнопку",
        "Скачай файл", "Загрузи страницу", "Сохрани документ", "Установи программу",
        "Настрой громкость", "Вызови врача", "Сделай что-нибудь", "Помоги с домашкой",
        "Который час?", "Сколько времени?", "Какое сегодня число?",
        "Какая сегодня дата?", "Какой сегодня день?", "Текущее время?",
        "Что ты умеешь?", "Что ты можешь?", "Какие у тебя возможности?",
        "Твои умения?", "Список команд", "Что нового?",
        "Как дела с погодой?", "Открой https://example.com", "Зайди на site.ru",
        "Погугли это", "Закажи пиццу", "Купи билеты", "Оплати счёт",
        "Перезвони маме", "Забронируй столик", "Заведи будильник",
    ],
)
def test_is_light_turn_negative_actions_data_capabilities_urls(text: str) -> None:
    assert is_light_turn(text) is False, text


# ===========================================================================
# 2. build_fast_prompt, fast_history, fast_decision
# ===========================================================================
def test_build_fast_prompt_is_compact_and_self_contained() -> None:
    p = build_fast_prompt("Мия")
    assert 500 <= len(p) <= 900, len(p)
    assert len(p) * 10 < len(prompt.system_prompt("Мия"))  # против многих тысяч полного
    low = p.casefold()
    for needle in (
        "мия", "тёплый", "лаконичный", "голосовой помощник", "1–3",
        "короткими предложениями", "без списков", "markdown", "эмодзи",
        "быстрый голосовой режим", "без инструментов", "не обещай",
        "не выдумывай", "свежие данные", "повторить запрос", "не раскрывай",
        "сначала суть",
    ):
        assert needle.casefold() in low, needle
    assert "1–2" not in p and "1-2" not in p, "новый лимит — 1–3 предложения, не 1–2"
    import re

    assert re.search(r"\b\d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}\b", p)
    # Нет полного промпта: уроков, бюджета шагов, списка инструментов.
    for forbidden in (
        "Бюджет инструментов", "Ты уже училась", "run_powershell", "TOOLS",
        "open_app", "web_search", "Помни о пользователе", "Память и забота",
    ):
        assert forbidden not in p, forbidden


def test_build_fast_prompt_memory_and_care_are_clipped() -> None:
    memory = "НАЧАЛО " + "M" * 600 + " TAILMEMORY"
    care = "ЗАБОТА " + "C" * 900 + " TAILCARE"
    p = build_fast_prompt("Мия", memory=memory, care=care)
    assert "Помни" in p and "используй только к месту" in p.casefold()
    assert "Память и забота" in p and "бережно" in p.casefold()
    assert "НАЧАЛО" in p and "TAILMEMORY" not in p
    assert "ЗАБОТА" in p and "TAILCARE" not in p
    assert p.count("M") <= FAST_MEMORY_LIMIT
    assert p.count("C") <= FAST_CARE_LIMIT
    assert len(p) < 2500
    base = build_fast_prompt("Мия")
    assert "Помни о пользователе" not in base and "Память и забота" not in base
    only_mem = build_fast_prompt("Мия", memory="люблю чай")
    assert "люблю чай" in only_mem and "Память и забота" not in only_mem
    only_care = build_fast_prompt("Мия", care="настроение игривое")
    assert "настроение игривое" in only_care and "Помни о пользователе" not in only_care


PAIR_HISTORY = [
    {"role": "user", "content": f"вопрос {i}"} if i % 2 == 0
    else {"role": "assistant", "content": f"ответ {i}"}
    for i in range(8)
]


def test_fast_history_last_two_pairs_no_mutation() -> None:
    history = copy.deepcopy(PAIR_HISTORY)
    before = copy.deepcopy(history)
    result = fast_history(history, 2)
    assert history == before, "исходная история не должна мутировать"
    assert result == [
        {"role": "user", "content": "вопрос 4"},
        {"role": "assistant", "content": "ответ 5"},
        {"role": "user", "content": "вопрос 6"},
        {"role": "assistant", "content": "ответ 7"},
    ]
    result[0]["content"] = "изменено"
    assert history == before, "возвращённые словари — копии"
    assert len(fast_history(history, 1)) == 2
    assert fast_history(history, 1)[0]["content"] == "вопрос 6"
    assert fast_history(history, 0) == []
    assert len(fast_history(history, 99)) == 4, "не больше 2 пар"
    assert fast_history([], 2) == []
    assert fast_history(None, 2) == []
    # Неполные пары, system/tool и пустые записи игнорируются.
    noisy = [
        {"role": "system", "content": "sys"},
        {"role": "assistant", "content": "без вопроса"},
        {"role": "user", "content": "u1"},
        {"role": "tool", "content": "t"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "висячий вопрос"},
        {"role": "assistant", "content": "   "},
    ]
    assert fast_history(noisy, 2) == [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
    ]


def test_fast_decision_voice_hurry_enabled_and_heavy() -> None:
    light = "Посоветуй фильм на вечер"
    heavy = "Открой блокнот"
    hurry_light = "Быстро посоветуй фильм на вечер"
    assert fast_decision(light, fast_requested=False, voice_turn=True, enabled=True) is True
    assert fast_decision(light, fast_requested=False, voice_turn=False, enabled=True) is False
    assert fast_decision(light, fast_requested=True, voice_turn=False, enabled=True) is True
    assert fast_decision(hurry_light, fast_requested=False, voice_turn=False, enabled=True) is True
    assert fast_decision(hurry_light, fast_requested=False, voice_turn=False, enabled=False) is False
    assert fast_decision(heavy, fast_requested=True, voice_turn=True, enabled=True) is False
    assert fast_decision("Быстро открой блокнот", fast_requested=True, voice_turn=False) is False
    assert fast_decision("Как дела?", fast_requested=False, voice_turn=True, enabled=False) is False


# ===========================================================================
# 3. Agent fast lane
# ===========================================================================
class _ScriptedLLM:
    enabled = True

    def __init__(self, scripts) -> None:
        self.scripts = list(scripts)
        self.calls: list[tuple[list[dict], object]] = []
        self.closed = False

    def stream(self, messages, tools=None):
        self.calls.append((copy.deepcopy(messages), tools))
        item = self.scripts.pop(0) if self.scripts else []
        if isinstance(item, BaseException):
            raise item
        for event in item:
            yield event

    def close(self) -> None:
        self.closed = True


def _text_script(text: str) -> list[dict]:
    return [{"type": "text", "text": text}, {"type": "done", "text": text}]


def _final(events: list[tuple]) -> str:
    return "".join(str(ev[1]) for ev in events if ev and ev[0] == "final")


def test_agent_fast_light_uses_short_prompt_no_tools_short_history_and_saves(tmp_path: Path, monkeypatch, caplog) -> None:
    history_file = tmp_path / "history.jsonl"
    llm = _ScriptedLLM([_text_script("Привет! У меня всё хорошо.")])
    agent = Agent(
        llm, "Мия", max_steps=6, history_turns=8, history_path=history_file,
    )
    for i in range(4):
        agent.history.append({"role": "user", "content": f"старый вопрос {i}"})
        agent.history.append({"role": "assistant", "content": f"старый ответ {i}"})
    monkeypatch.setattr(agent, "_memory_text", lambda q="": "Помню: любит чай с бергамотом")
    monkeypatch.setattr(agent, "_care_text", lambda q="": "Настроение: игривое")
    monkeypatch.setattr(agent, "_lessons_text", lambda q="": "УРОК-НЕ-ДЛЯ-FAST")

    with caplog.at_level(logging.INFO, logger="agent"):
        events = list(agent.ask("Как дела?", fast=True))
    assert _final(events) == "Привет! У меня всё хорошо."
    assert [kind for kind in (ev[0] for ev in events)] == ["text", "final"]
    assert len(llm.calls) == 1
    messages, sent_tools = llm.calls[0]
    assert sent_tools is None, "в fast-режиме инструменты не передаются"
    system = messages[0]["content"]
    assert "быстрый голосовой режим" in system.casefold()
    assert "1–3" in system and "Помню: любит чай" in system and "Настроение: игривое" in system
    assert "Бюджет инструментов" not in system and "УРОК-НЕ-ДЛЯ-FAST" not in system
    assert len(system) < 2000 and len(system) * 5 < len(prompt.system_prompt("Мия"))
    # История: только последние 2 пары, затем текущий user.
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user", "assistant", "user"]
    assert [m["content"] for m in messages[1:5]] == [
        "старый вопрос 2", "старый ответ 2", "старый вопрос 3", "старый ответ 3",
    ]
    assert messages[-1] == {"role": "user", "content": "Как дела?"}
    # Новый ход сохранён в историю и на диск.
    assert agent.history[-2:] == [
        {"role": "user", "content": "Как дела?"},
        {"role": "assistant", "content": "Привет! У меня всё хорошо."},
    ]
    lines = [json.loads(line) for line in history_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert lines[-2:] == agent.history[-2:]
    assert any("agent fast lane" in rec.getMessage() for rec in caplog.records)
    assert all("Как дела?" not in rec.getMessage() for rec in caplog.records)


def test_agent_fast_heavy_or_fast_false_keeps_full_path(tmp_path: Path) -> None:
    # fast=True, но реплика тяжёлая: полный промпт и инструменты.
    llm_heavy = _ScriptedLLM([_text_script("Открываю.")])
    agent_heavy = Agent(llm_heavy, "Мия", max_steps=6)
    list(agent_heavy.ask("Открой блокнот", fast=True))
    messages, sent_tools = llm_heavy.calls[0]
    assert sent_tools is tools.TOOL_SPECS
    assert "Бюджет инструментов" in messages[0]["content"]
    assert "китодевочка" in messages[0]["content"].casefold()
    assert len(messages[0]["content"]) > 15000

    # fast=False: даже light-реплика идёт полным путём.
    llm_normal = _ScriptedLLM([_text_script("Нормальный ответ.")])
    agent_normal = Agent(llm_normal, "Мия", max_steps=6)
    events = list(agent_normal.ask("Как дела?", fast=False))
    assert _final(events) == "Нормальный ответ."
    messages2, tools2 = llm_normal.calls[0]
    assert tools2 is tools.TOOL_SPECS
    assert "Бюджет инструментов" in messages2[0]["content"]

    # max_steps=0: fast-ветка не включается (max_steps > 0 обязателен).
    llm_zero = _ScriptedLLM([_text_script("Без шагов.")])
    agent_zero = Agent(llm_zero, "Мия", max_steps=0)
    events_zero = list(agent_zero.ask("Как дела?", fast=True))
    assert events_zero and events_zero[-1][0] == "final"
    assert len(llm_zero.calls) == 1
    first_messages, first_tools = llm_zero.calls[0]
    assert "Бюджет инструментов" not in first_messages[0]["content"]
    assert "китодевочка" in first_messages[0]["content"].casefold()
    assert first_tools is None


def test_agent_fast_uses_trimmed_memory_and_care(tmp_path: Path, monkeypatch) -> None:
    llm = _ScriptedLLM([_text_script("Ок.")])
    agent = Agent(llm, "Мия", max_steps=6)
    memory = "ПАМЯТЬ-НАЧАЛО " + "M" * 700 + " TAILMEM"
    care = "ЗАБОТА-НАЧАЛО " + "C" * 1000 + " TAILCARE"
    monkeypatch.setattr(agent, "_memory_text", lambda q="": memory)
    monkeypatch.setattr(agent, "_care_text", lambda q="": care)
    list(agent.ask("Посоветуй фильм на вечер", fast=True))
    system = llm.calls[0][0][0]["content"]
    assert "ПАМЯТЬ-НАЧАЛО" in system and "TAILMEM" not in system
    assert "ЗАБОТА-НАЧАЛО" in system and "TAILCARE" not in system
    assert "Помни" in system and "Память и забота" in system
    assert system.count("M") <= FAST_MEMORY_LIMIT
    assert system.count("C") <= FAST_CARE_LIMIT
    assert len(system) < 2600


def test_agent_fast_error_yields_error_without_history(tmp_path: Path, monkeypatch) -> None:
    history_file = tmp_path / "history.jsonl"
    llm = _ScriptedLLM([LLMError("нет ключа API")])
    agent = Agent(llm, "Мия", max_steps=6, history_path=history_file)
    events = list(agent.ask("Как дела?", fast=True))
    assert [ev[0] for ev in events] == ["error"]
    assert "нет ключа" in str(events[0][1]).casefold()
    assert agent.history == []
    assert not history_file.exists()
    assert len(llm.calls) == 1 and llm.calls[0][1] is None


def test_agent_fast_empty_answer_falls_back_to_full_path(tmp_path: Path) -> None:
    llm = _ScriptedLLM([
        [{"type": "done", "text": ""}],  # fast-ответ пустой → полный путь
        _text_script("Полный ответ."),
    ])
    agent = Agent(llm, "Мия", max_steps=6)
    events = list(agent.ask("Как дела?", fast=True))
    assert _final(events) == "Полный ответ."
    assert len(llm.calls) == 2
    assert llm.calls[0][1] is None
    assert llm.calls[1][1] is tools.TOOL_SPECS
    assert "1–3 короткими" in llm.calls[0][0][0]["content"]
    assert "Бюджет инструментов" in llm.calls[1][0][0]["content"]
    assert agent.history[-1] == {"role": "assistant", "content": "Полный ответ."}


def test_agent_fast_tool_calls_without_text_fall_back_safely(tmp_path: Path, monkeypatch) -> None:
    call = SimpleNamespace(id="c1", name="open_app", arguments="{}", parsed={"app": "notepad"})
    llm = _ScriptedLLM([
        [{"type": "tool_calls", "calls": [call]}, {"type": "done", "text": ""}],
        _text_script("Ладно, отвечу словами."),
    ])
    agent = Agent(llm, "Мия", max_steps=6)
    events = list(agent.ask("Как дела?", fast=True))
    assert _final(events) == "Ладно, отвечу словами."
    assert len(llm.calls) == 2
    assert llm.calls[0][1] is None and llm.calls[1][1] is tools.TOOL_SPECS
    assert [ev[0] for ev in events] == ["text", "final"]


def test_agent_fast_text_then_tool_calls_are_not_executed(tmp_path: Path, monkeypatch) -> None:
    call = SimpleNamespace(id="c1", name="open_app", arguments="{}", parsed={"app": "notepad"})
    llm = _ScriptedLLM([
        [
            {"type": "text", "text": "Сейчас открою..."},
            {"type": "tool_calls", "calls": [call]},
            {"type": "done", "text": "Сейчас открою..."},
        ]
    ])
    monkeypatch.setattr(tools, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("tool must not run")))
    agent = Agent(llm, "Мия", max_steps=6)
    events = list(agent.ask("Как дела?", fast=True))
    assert [ev[0] for ev in events] == ["text", "error"]
    assert "действия" in str(events[1][1]).casefold()
    assert len(llm.calls) == 1 and llm.calls[0][1] is None
    assert agent.history == []
    assert not any(ev[0] == "final" for ev in events)


# ===========================================================================
# 4. Config
# ===========================================================================
def test_config_fast_voice_enabled_defaults_get_and_validation(tmp_path: Path, monkeypatch) -> None:
    assert cfgmod.CONFIG_VERSION == 4
    cfg = Config()
    assert cfg.fast_voice_enabled is True
    assert "fast_voice_enabled" in Config.__dataclass_fields__
    assert cfg.as_dict()["fast_voice_enabled"] is True
    assert cfg.get("fast_voice") == {"enabled": True, "history_turns": 2}
    assert Config(fast_voice_enabled=0).fast_voice_enabled is False
    assert Config(fast_voice_enabled=None).fast_voice_enabled is False
    assert cfg.voice_full_answers is False  # соседние поля не задеты

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    path = config_dir / "config.json"
    path.write_text(json.dumps({"version": 4, "name": "Мия"}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", path)
    loaded = Config.load()
    assert loaded.fast_voice_enabled is True
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["version"] == 4 and saved["fast_voice_enabled"] is True


# ===========================================================================
# 5. Pipeline fast hints (voice vs typed) and compatibility
# ===========================================================================
class _DummyOut:
    def __init__(self, *args, **kwargs) -> None:
        self.playing = False
        self.energy = 0.0

    def set_gain(self, value) -> None:
        pass

    def stop_all(self) -> None:
        pass

    def enqueue(self, pcm) -> None:
        pass

    def close(self) -> None:
        pass


class _DummyTTS:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def say(self, text: str):
        return np.zeros(0, dtype=np.float32)


class _DummySTT:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def preload(self, progress=None) -> None:
        pass

    def transcribe(self, audio) -> str:
        return ""


class _DummyLLM:
    def __init__(self, *args, **kwargs) -> None:
        self.enabled = False

    def close(self) -> None:
        pass


class _DummySystemAudio:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


class _DummyMic:
    def __init__(self, *args, **kwargs) -> None:
        self.enabled = True
        self.level = 0.0
        self.device = kwargs.get("device")

    def start(self) -> None:
        self.enabled = True

    def stop(self) -> None:
        self.enabled = False

    def set_enabled(self, value) -> None:
        self.enabled = bool(value)

    def set_paused(self, value) -> None:
        pass

    def close(self) -> None:
        self.stop()


class _RecordingFastAgent:
    instances: list["_RecordingFastAgent"] = []

    def __init__(self, llm, name, max_steps=6, history_turns=8, **kwargs) -> None:
        self.calls: list[tuple[str, bool]] = []
        self.kwargs = kwargs
        _RecordingFastAgent.instances.append(self)

    def ask(self, text: str, *, fast: bool = False):
        self.calls.append((text, bool(fast)))
        yield ("final", f"Ответ: {text}")

    def reset(self) -> None:
        self.calls.clear()


class _LegacyAgent:
    instances: list["_LegacyAgent"] = []

    def __init__(self, llm, name, max_steps=6, history_turns=8, **kwargs) -> None:
        self.calls: list[str] = []
        _LegacyAgent.instances.append(self)

    def ask(self, text: str):
        self.calls.append(text)
        yield ("final", f"Старый ответ: {text}")

    def reset(self) -> None:
        self.calls.clear()


def _build_pipeline(tmp_path: Path, monkeypatch, cfg: Config | None = None, agent_cls=_RecordingFastAgent):
    if cfg is None:
        cfg = Config(
            system_audio_enabled=False, persist_dialog=False,
            stt_streaming=False, fast_voice_enabled=True,
        )
    cfg.save = lambda: None  # type: ignore[method-assign]
    _RecordingFastAgent.instances.clear()
    _LegacyAgent.instances.clear()
    monkeypatch.setattr(pmod, "AudioOut", _DummyOut)
    monkeypatch.setattr(pmod, "TTSEngine", _DummyTTS)
    monkeypatch.setattr(pmod, "STT", _DummySTT)
    monkeypatch.setattr(pmod, "SystemAudio", _DummySystemAudio)
    monkeypatch.setattr(pmod, "LLM", _DummyLLM)
    monkeypatch.setattr(pmod, "Agent", agent_cls)
    monkeypatch.setattr(pmod, "MicIn", _DummyMic)
    monkeypatch.setattr(pmod, "LESSONS_PATH", tmp_path / "lessons.json")
    monkeypatch.setattr(pmod, "HISTORY_PATH", tmp_path / "history.jsonl")
    monkeypatch.setattr(pmod, "api_key", lambda cfg=None: "")
    monkeypatch.setattr(fastpath, "handle", lambda *args, **kwargs: None)
    ui = UiState()
    pipeline = pmod.Pipeline(cfg, ui, silent_warmup=True)
    return pipeline, ui, cfg


def _run_turn(pipeline, command: str, *, via_wake: bool = False, timeout: float = 3.0):
    pipeline._stop.clear()
    pipeline._dialog_until = 0.0
    thread = threading.Thread(target=pipeline._agent_loop, daemon=True, name="fastvoice-test-agent")
    thread.start()
    try:
        if via_wake:
            pipeline.handle_wake_text("Мия, " + command)
        else:
            pipeline.handle_user_text(command)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pipeline.agent.calls and not pipeline._busy.is_set():
                return True
            time.sleep(0.005)
        return bool(pipeline.agent.calls and not pipeline._busy.is_set())
    finally:
        pipeline._stop.set()
        try:
            pipeline._requests.put_nowait("")
        except Exception:
            pass
        thread.join(timeout=2.0)
        assert not thread.is_alive(), "поток _agent_loop не завершился"


def test_pipeline_voice_light_passes_fast_true(tmp_path: Path, monkeypatch, caplog) -> None:
    pipeline, ui, _ = _build_pipeline(tmp_path, monkeypatch)
    events: list[tuple[str, str]] = []
    pipeline.on_chat = lambda kind, text: events.append((kind, str(text)))
    with caplog.at_level(logging.INFO, logger="pipeline"):
        assert _run_turn(pipeline, "Посоветуй фильм на вечер", via_wake=True)
    assert pipeline.agent.calls == [("посоветуй фильм на вечер", True)]
    assert ("final", "Ответ: посоветуй фильм на вечер") in events
    assert any("fast voice" in rec.getMessage() for rec in caplog.records)
    fast_logs = [
        rec.getMessage() for rec in caplog.records
        if "fast voice" in rec.getMessage() or "agent fast lane" in rec.getMessage()
    ]
    assert fast_logs and all("посоветуй" not in msg.casefold() for msg in fast_logs)


def test_pipeline_typed_light_without_hurry_is_not_fast(tmp_path: Path, monkeypatch) -> None:
    pipeline, _, _ = _build_pipeline(tmp_path, monkeypatch)
    assert _run_turn(pipeline, "Посоветуй фильм на вечер")
    assert pipeline.agent.calls == [("Посоветуй фильм на вечер", False)]


def test_pipeline_typed_hurry_light_is_fast(tmp_path: Path, monkeypatch) -> None:
    pipeline, _, _ = _build_pipeline(tmp_path, monkeypatch)
    assert _run_turn(pipeline, "Быстро посоветуй фильм на вечер")
    assert pipeline.agent.calls == [("Быстро посоветуй фильм на вечер", True)]


def test_pipeline_typed_hurry_heavy_gets_hint_but_agent_would_reject(tmp_path: Path, monkeypatch) -> None:
    pipeline, _, _ = _build_pipeline(tmp_path, monkeypatch)
    heavy = "Быстро открой блокнот"
    assert is_light_turn(heavy) is False
    assert _run_turn(pipeline, heavy)
    assert pipeline.agent.calls == [(heavy, True)], "Pipeline передаёт разрешение, решает Agent.is_light_turn"
    # Обычный typed light-запрос без спешки — без подсказки fast.
    assert _run_turn(pipeline, "Какая погода?")
    assert pipeline.agent.calls[-1] == ("Какая погода?", False), "typed без hurry не получает fast-hint"
    # Голосовой тяжёлый запрос: подсказка fast=True разрешена, Agent сам выберет полный путь.
    pipeline2, _, _ = _build_pipeline(tmp_path, monkeypatch)
    assert _run_turn(pipeline2, "Какая погода?", via_wake=True)
    assert pipeline2.agent.calls == [("какая погода", True)]
    assert is_light_turn("Какая погода?") is False


def test_pipeline_voice_heavy_action_hint_true_but_light_false(tmp_path: Path, monkeypatch) -> None:
    pipeline, _, _ = _build_pipeline(tmp_path, monkeypatch)
    assert _run_turn(pipeline, "Открой блокнот", via_wake=True)
    assert pipeline.agent.calls == [("открой блокнот", True)]
    assert is_light_turn("Открой блокнот") is False


def test_pipeline_fast_voice_disabled_sends_no_hint(tmp_path: Path, monkeypatch) -> None:
    cfg = Config(
        system_audio_enabled=False, persist_dialog=False,
        stt_streaming=False, fast_voice_enabled=False,
    )
    pipeline, _, _ = _build_pipeline(tmp_path, monkeypatch, cfg)
    assert _run_turn(pipeline, "Посоветуй фильм на вечер", via_wake=True)
    assert _run_turn(pipeline, "Быстро посоветуй фильм на вечер")
    assert pipeline.agent.calls == [
        ("посоветуй фильм на вечер", False),
        ("Быстро посоветуй фильм на вечер", False),
    ]


def test_pipeline_legacy_agent_without_fast_kwarg_still_works(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _ = _build_pipeline(tmp_path, monkeypatch, agent_cls=_LegacyAgent)
    assert _run_turn(pipeline, "Как дела?", via_wake=True)
    assert pipeline.agent.calls == ["как дела"]
    assert "Старый ответ" in ui.bubble_text


def test_pipeline_request_queue_keeps_strings_and_ordered_fast_hints(tmp_path: Path, monkeypatch) -> None:
    pipeline, _, _ = _build_pipeline(tmp_path, monkeypatch)
    pipeline._submit("a", fast=True)
    pipeline._submit("a", fast=False)
    pipeline._submit("a", fast=True)
    pipeline._submit("b", fast=False)
    for expected in (True, False, True):
        assert pipeline._requests.get_nowait() == "a"  # старые тесты видят обычную строку
        assert pipeline._pop_fast_hint("a") is expected
    assert pipeline._requests.get_nowait() == "b"
    assert pipeline._pop_fast_hint("b") is False
    # Строка, положенная напрямую (как в старых тестах/стопе), даёт fast=False.
    pipeline._requests.put_nowait("manual")
    assert pipeline._requests.get_nowait() == "manual"
    assert pipeline._pop_fast_hint("manual") is False
    # _agent_loop умеет и tuple напрямую.
    pipeline._requests.put_nowait(("tuple-cmd", True))
    raw = pipeline._requests.get_nowait()
    assert isinstance(raw, tuple) and raw == ("tuple-cmd", True)
    pipeline.stop()
