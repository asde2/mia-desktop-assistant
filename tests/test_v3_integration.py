"""Приёмочные проверки Мии 3.0: версия, инструменты, промпт, LLM.complete, pipeline."""
from __future__ import annotations

import copy
import json
import time
from pathlib import Path

import pytest

import app
from app import config as cfgmod
from app import music as music_pkg
from app.brain import llm as llm_mod
from app.brain import prompt as prompt_mod
from app.brain import tools as tools_mod
from app.brain.learning import LessonStore, SelfLearner
from app.pipeline import Pipeline


def test_v3_version_markers_and_new_config_defaults() -> None:
    assert app.APP_VERSION == "4.4"
    assert app.__version__.startswith("4.4")
    assert cfgmod.CONFIG_VERSION == 4
    cfg = cfgmod.Config()
    assert cfg.version == 4
    assert cfg.self_learning_enabled is True
    assert cfg.music_enabled is True
    assert cfg.self_learning_max_per_turn == 2
    assert cfg.max_tool_steps == 30
    assert cfg.get("music")["enabled"] is True and cfg.get("music")["dir"]
    assert cfg.get("learning")["enabled"] is True and cfg.get("learning")["path"]
    assert cfg.notes_enabled is True and cfg.get("notes")["enabled"] is True
    assert cfg.city == "Москва" and cfg.get("weather")["city"] == "Москва"
    assert cfg.weather_enabled is True and cfg.translate_enabled is True
    assert cfg.get("weather")["enabled"] is True and cfg.get("translate")["enabled"] is True
    assert cfg.diary_enabled is True and cfg.get("diary")["enabled"] is True


def test_new_tools_registered_with_schemas() -> None:
    specs = {spec["function"]["name"]: spec["function"] for spec in tools_mod.TOOL_SPECS}
    assert {
        "lessons", "music", "notes", "weather", "calc", "translate", "daily_brief", "units", "diary",
        "extras",
    } <= set(specs)
    assert specs["lessons"]["parameters"]["properties"]["action"]["enum"] == ["list", "add", "forget"]
    music_props = specs["music"]["parameters"]["properties"]
    assert "play" in music_props["action"]["enum"] and "stop" in music_props["action"]["enum"]
    assert music_props["style"]["enum"] == [
        "auto", "happy", "calm", "sad", "energetic", "epic", "mysterious", "romantic", "lofi",
    ]
    assert {"prompt", "tempo", "bars", "key", "play", "seed"} <= set(music_props)
    assert callable(tools_mod.DISPATCH["lessons"])
    assert callable(tools_mod.DISPATCH["music"])
    for name in ("notes", "weather", "calc", "translate", "daily_brief", "units", "diary", "extras"):
        assert callable(tools_mod.DISPATCH[name])
    assert specs["notes"]["parameters"]["properties"]["action"]["enum"] == [
        "list", "add", "complete", "remove", "clear",
    ]
    assert specs["calc"]["parameters"]["required"] == ["expression"]
    assert specs["translate"]["parameters"]["required"] == ["text", "target"]
    assert "city" in specs["weather"]["parameters"]["properties"]
    assert "include_weather" in specs["daily_brief"]["parameters"]["properties"]


def test_prompt_describes_learning_music_and_tools() -> None:
    text = prompt_mod.system_prompt("Мия", "")
    low = text.casefold()
    assert "lessons" in low and "music" in low
    assert "самообучение" in low
    assert "сочинить" in low and "midi" in low and "wav" in low
    assert "не сохраняй" in low and "пароли" in low
    assert "оригинальную" in low
    for name in ("notes", "weather", "calc", "translate", "daily_brief", "units", "diary", "extras"):
        assert name in low, f"промпт не упоминает инструмент {name}"
    assert "заметк" in low and "погод" in low and "перевод" in low


# ---------------------------------------------------------------- LLM.complete
class _Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code = status
        self._data = data
        self.text = text
        self.closed = False

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data

    def close(self):
        self.closed = True


class _Session:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        return self.response


def _ok_content(content: str) -> _Resp:
    return _Resp(200, {"choices": [{"message": {"content": content}}]})


def test_llm_complete_sends_non_streaming_request_and_returns_content() -> None:
    llm = llm_mod.LLM("test-key", "deepseek-chat", 0.6)
    session = _Session(_ok_content('{"lessons": []}'))
    llm.session = session
    out = llm.complete(
        [{"role": "user", "content": "привет"}], temperature=0.2, max_tokens=321, timeout=17.0
    )
    assert out == '{"lessons": []}'
    call = session.calls[0]
    assert call["url"].endswith("/chat/completions")
    assert call["headers"]["Authorization"] == "Bearer test-key"
    payload = call["json"]
    assert payload["stream"] is False and payload["temperature"] == 0.2 and payload["max_tokens"] == 321
    assert "tools" not in payload
    assert call["timeout"] == (10, 17.0)


def test_llm_complete_errors_are_friendly_and_no_key_is_rejected() -> None:
    empty = llm_mod.LLM("")
    with pytest.raises(llm_mod.LLMError) as exc:
        empty.complete([{"role": "user", "content": "x"}])
    assert "ключ" in str(exc.value).casefold()
    llm = llm_mod.LLM("key")
    llm.session = _Session(_Resp(401, text="unauthorized"))
    with pytest.raises(llm_mod.LLMError) as exc:
        llm.complete([{"role": "user", "content": "x"}])
    assert "401" not in str(exc.value) or "ключ" in str(exc.value).casefold()
    assert "ключ" in str(exc.value).casefold()
    llm.session = _Session(_Resp(500, text="server down"))
    with pytest.raises(llm_mod.LLMError):
        llm.complete([{"role": "user", "content": "x"}])
    llm.session = _Session(_Resp(200, {"unexpected": True}))
    with pytest.raises(llm_mod.LLMError):
        llm.complete([{"role": "user", "content": "x"}])


def test_llm_complete_handles_network_error(monkeypatch) -> None:
    llm = llm_mod.LLM("key")

    class BadSession:
        def post(self, *a, **k):
            raise llm_mod.requests.ConnectionError("offline")

    llm.session = BadSession()
    with pytest.raises(llm_mod.LLMError):
        llm.complete([{"role": "user", "content": "x"}])


# --------------------------------------------------------------- pipeline seam
def test_pipeline_learn_now_without_learner_is_safe(tmp_path: Path) -> None:
    pipeline = Pipeline.__new__(Pipeline)
    pipeline.lesson_store = LessonStore(tmp_path / "lessons.json")
    pipeline.learner = None
    assert pipeline.learn_now("x", "y") == []
    assert "ничему новому" in pipeline.learning_report()


def test_pipeline_background_learning_schedules_and_stores(tmp_path: Path) -> None:
    store = LessonStore(tmp_path / "lessons.json")
    complete = lambda msgs: '{"lessons": [{"text": "Пользователь любит спокойные вечера с музыкой", "kind": "preference"}]}'
    pipeline = Pipeline.__new__(Pipeline)
    pipeline.lesson_store = store
    pipeline.learner = SelfLearner(store, complete=complete)
    pipeline._learning_threads = []
    pipeline._schedule_self_learning("включи спокойную музыку", "Включила спокойную музыку.", used_tools=True)
    assert pipeline._learning_threads, "фоновый поток самообучения должен быть запущен"
    for _ in range(100):
        if not pipeline._learning_threads[0].is_alive():
            break
        time.sleep(0.02)
    assert store.count() == 1
    assert "спокойные вечера" in pipeline.learning_report()


def test_pipeline_learn_now_with_real_learner(tmp_path: Path) -> None:
    store = LessonStore(tmp_path / "lessons.json")
    pipeline = Pipeline.__new__(Pipeline)
    pipeline.lesson_store = store
    pipeline.learner = SelfLearner(
        store,
        complete=lambda msgs: '{"lessons": [{"text": "Для Telegram удобно использовать активный чат", "kind": "workflow"}]}',
    )
    stored = pipeline.learn_now("напиши в телеграм", "Отправила.", used_tools=True)
    assert len(stored) == 1 and store.count() == 1
    assert "Telegram" in pipeline.learning_report()
    assert pipeline.learn_now("сломанная задача", "Ошибка.", failed=True) == []


def test_music_package_exports_and_disabled_flag(monkeypatch) -> None:
    assert callable(music_pkg.compose_music) and callable(music_pkg.play_wav)
    assert "happy" in music_pkg.STYLES and "lofi" in music_pkg.STYLES

    class FakeCfg:
        music_enabled = False

    monkeypatch.setattr(tools_mod, "_feature_enabled", lambda attr: bool(getattr(FakeCfg, attr, True)))
    assert "отключено" in tools_mod.call("music", {"action": "compose", "prompt": "x"})
