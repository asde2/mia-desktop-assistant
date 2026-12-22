"""Мия 3.0: самообучение — уроки из опыта, фильтр приватности и впрыск в промпт."""
from __future__ import annotations

import copy
import json
import types
from pathlib import Path

import pytest

from app.brain import agent as agent_mod
from app.brain import fastpath
from app.brain import learning
from app.brain import tools as tools_mod
from app.brain.agent import Agent
from app.brain.learning import (
    LessonStore,
    SelfLearner,
    contains_secret,
    format_lessons_report,
    looks_like_feedback,
)
from app.brain.llm import ToolCall


class Recorder:
    def __init__(self, reply: str = '{"lessons": []}', error: Exception | None = None):
        self.reply = reply
        self.error = error
        self.calls: list[list[dict]] = []

    def __call__(self, messages):
        self.calls.append(copy.deepcopy(messages))
        if self.error is not None:
            raise self.error
        return self.reply


# --------------------------------------------------------------------- store
def test_store_add_persists_dedupes_and_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "lessons.json"
    store = LessonStore(path, now_fn=lambda: 1000.0)
    entry, created = store.add("Пользователь любит джаз и спокойную музыку", "preference")
    assert created and entry and entry["kind"] == "preference"
    assert store.count() == 1

    duplicate, created_again = store.add("Пользователь любит джаз и спокойную музыку!", "preference")
    assert created_again is False and duplicate["id"] == entry["id"]
    assert store.count() == 1

    other, created_other = store.add("Для Telegram удобнее сначала открыть чат, затем использовать chat active", "workflow", source="auto", auto=True)
    assert created_other and other["kind"] == "workflow"
    reloaded = LessonStore(path)
    assert reloaded.count() == 2
    assert reloaded.load()[0]["text"] == entry["text"]


def test_store_rejects_secrets_and_short_garbage(tmp_path: Path) -> None:
    store = LessonStore(tmp_path / "lessons.json")
    for text in [
        "Пароль от почты: qwerty123",
        "Запомни номер карты 1234 5678 9012 3456",
        "api key sk-" + "abcdefghijklmnopqrstuvwx1234567890",
        "токен доступа лежит в шкафу",
        "Паспорт 4510 123456",
        "коротко",
        "",
    ]:
        entry, created = store.add(text, "fact")
        assert entry is None and created is False, text
    assert store.count() == 0


def test_contains_secret_detects_credentials_but_not_safe_preferences() -> None:
    assert contains_secret("мой пароль от вайфая — hunter2")
    assert contains_secret("карта 4276 1600 1234 5678")
    assert contains_secret("токен: abcdefghijklmnopqrstuvwxyz123456")
    assert not contains_secret("Пользователь любит спокойную музыку и чай с бергамотом")
    assert not contains_secret("Для скриншотов удобнее сначала смотреть активное окно")


def test_store_forget_clear_and_relevant_ranking(tmp_path: Path) -> None:
    store = LessonStore(tmp_path / "lessons.json", now_fn=lambda: 10.0)
    store.add("Пользователь любит джаз и спокойные пьесы", "preference")
    store.add("Для Telegram удобно открыть чат и использовать chat active", "workflow")
    store.add("Пользователь предпочитает короткие ответы без списков", "preference")
    hits = store.relevant("включи джаз", limit=2)
    assert hits and "джаз" in hits[0]["text"]
    text = store.text("чат в телеграме", limit=2)
    assert "Telegram" in text and "- [workflow]" in text
    assert store.forget("джаз") == 1
    assert store.count() == 2
    assert store.clear() == 2
    assert store.count() == 0
    assert format_lessons_report(store).startswith("Пока я ничему новому")


def test_store_tolerates_corrupt_json(tmp_path: Path) -> None:
    path = tmp_path / "lessons.json"
    path.write_text("{битый json", encoding="utf-8")
    store = LessonStore(path)
    assert store.load() == []
    entry, created = store.add("Пользователь любит утренние прогулки", "preference")
    assert created and entry and LessonStore(path).count() == 1


# ------------------------------------------------------------------ reflection
def test_feedback_detection_and_reflection_gate() -> None:
    assert looks_like_feedback("не так, я же просил писать короче")
    assert looks_like_feedback("на будущее: сначала уточняй контакт")
    assert not looks_like_feedback("открой блокнот")


def test_self_learner_extracts_and_stores_with_tools(tmp_path: Path) -> None:
    reply = json.dumps(
        {"lessons": [
            {"text": "Пользователь любит спокойную музыку по вечерам", "kind": "preference"},
            {"text": "В Telegram сначала открывают чат, затем пишут через chat active", "kind": "workflow"},
            {"text": "Пароль от почты: qwerty123", "kind": "preference"},
        ]},
        ensure_ascii=False,
    )
    complete = Recorder(reply)
    store = LessonStore(tmp_path / "lessons.json")
    learner = SelfLearner(store, complete=complete, max_per_turn=2)
    stored = learner.observe_turn(
        "Мия, отправь сообщение в телеграме", "Отправила сообщение в чат.", used_tools=True
    )
    assert len(complete.calls) == 1
    assert len(stored) == 2
    assert store.count() == 2
    assert any("спокойную музыку" in item["text"] for item in stored)
    # Секретный кандидат отброшен, даже если модель его прислала.
    assert not any("пароль" in item["text"].casefold() for item in store.load())
    # Исходный диалог целиком в файл не попадает.
    raw = (tmp_path / "lessons.json").read_text(encoding="utf-8")
    assert "Отправила сообщение в чат" not in raw


def test_self_learner_does_not_call_llm_for_trivial_turn(tmp_path: Path) -> None:
    complete = Recorder('{"lessons": [{"text": "Что-то лишнее", "kind": "workflow"}]}')
    store = LessonStore(tmp_path / "lessons.json")
    learner = SelfLearner(store, complete=complete)
    assert learner.observe_turn("который час", "Сейчас 12:00.", used_tools=False) == []
    assert complete.calls == []
    assert store.count() == 0


def test_feedback_can_teach_even_without_tools_and_failed_turn_is_skipped(tmp_path: Path) -> None:
    reply = '{"lessons": [{"text": "Пользователь предпочитает короткие ответы без списков", "kind": "feedback"}]}'
    complete = Recorder(reply)
    store = LessonStore(tmp_path / "lessons.json")
    learner = SelfLearner(store, complete=complete)
    assert learner.observe_turn("не так, отвечай короче, пожалуйста", "Хорошо, учту.", used_tools=False)
    assert len(complete.calls) == 1
    assert store.count() == 1
    before = store.count()
    assert learner.observe_turn("сделай что-то", "Не вышло.", used_tools=True, failed=True) == []
    assert store.count() == before


def test_self_learner_survives_bad_json_errors_and_secret_input(tmp_path: Path) -> None:
    store = LessonStore(tmp_path / "lessons.json")
    assert SelfLearner(store, complete=Recorder("не JSON")).observe_turn(
        "отправь сообщение", "Отправила.", used_tools=True
    ) == []
    assert store.count() == 0
    assert SelfLearner(store, complete=Recorder(error=RuntimeError("сеть"))).observe_turn(
        "отправь сообщение", "Отправила.", used_tools=True
    ) == []
    complete = Recorder('{"lessons": [{"text": "Любимая музыка — джаз", "kind": "preference"}]}')
    learner = SelfLearner(store, complete=complete)
    assert learner.observe_turn("мой пароль secret123, запомни", "Хорошо.", used_tools=True) == []
    assert complete.calls == []
    assert store.count() == 0


def test_self_learner_parses_fenced_json_and_caps_lessons(tmp_path: Path) -> None:
    reply = "```json\n" + json.dumps({"lessons": [
        {"text": "Любит утренний кофе без сахара", "kind": "preference"},
        {"text": "Любит спокойные мелодии для работы", "kind": "preference"},
        {"text": "Любит вечерние прогулки в парке", "kind": "preference"},
    ]}, ensure_ascii=False) + "\n```"
    store = LessonStore(tmp_path / "lessons.json")
    learner = SelfLearner(store, complete=Recorder(reply), max_per_turn=2)
    stored = learner.observe_turn("Мне понравилось, запомни на будущее", "Хорошо.", used_tools=False)
    assert len(stored) == 2 and store.count() == 2


def test_lessons_tool_lists_adds_and_forgets_via_configured_store(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(learning, "LESSONS_PATH", tmp_path / "lessons.json")
    store = LessonStore(tmp_path / "lessons.json")
    store.add("Пользователь любит тихие вечера с джазом", "preference")
    listed = tools_mod.call("lessons", {"action": "list"})
    assert "тихие вечера" in listed
    added = tools_mod.call("lessons", {"action": "add", "text": "В чатах писать кратко и по делу", "kind": "workflow"})
    assert "запомнила" in added and LessonStore(tmp_path / "lessons.json").count() == 2
    refused = tools_mod.call("lessons", {"action": "add", "text": "Пароль от сайта — abcdef123456"})
    assert "не буду" in refused
    removed = tools_mod.call("lessons", {"action": "forget", "query": "джаз"})
    assert "забыла" in removed
    assert "ничего" not in listed.casefold() or "вечера" in listed


def test_fastpath_answers_learning_question_locally(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(learning, "LESSONS_PATH", tmp_path / "lessons.json")
    store = LessonStore(tmp_path / "lessons.json")
    store.add("Пользователь любит спокойную музыку", "preference")
    for phrase in ("чему ты научилась?", "покажи уроки"):
        reply = fastpath.handle(phrase)
        assert reply and "спокойную музыку" in reply


# ----------------------------------------------------------------- agent prompt
class _FakeLLM:
    def __init__(self):
        self.calls = []

    def stream(self, messages, tools=None):
        self.calls.append({"messages": copy.deepcopy(messages), "tools": tools})
        yield {"type": "text", "text": "Готово."}
        yield {"type": "done", "text": "Готово."}


def test_agent_system_prompt_includes_relevant_lessons(tmp_path: Path) -> None:
    store = LessonStore(tmp_path / "lessons.json")
    store.add("Пользователь любит спокойную музыку и джаз", "preference")
    store.add("Для Telegram сначала открыть чат, затем chat active", "workflow")
    llm = _FakeLLM()
    agent = Agent(
        llm, "Мия", max_steps=5, history_turns=3,
        history_path=tmp_path / "h.jsonl", memory_path=tmp_path / "m.json",
        lesson_store=store,
    )
    list(agent.ask("включи спокойную музыку"))
    system = llm.calls[0]["messages"][0]["content"]
    assert "Ты уже училась на прошлом опыте" in system
    assert "спокойную музыку" in system
    assert "урок" not in system.casefold() or "уроки" in system.casefold()


def test_agent_without_store_has_no_lesson_block(tmp_path: Path) -> None:
    llm = _FakeLLM()
    agent = Agent(llm, "Мия", max_steps=5, history_path=tmp_path / "h.jsonl", memory_path=tmp_path / "m.json")
    list(agent.ask("привет"))
    assert "Ты уже училась" not in llm.calls[0]["messages"][0]["content"]
