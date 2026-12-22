"""Мия 3.3: голос вслух — повтор последнего ответа, полная озвучка длинных ответов.

Все тесты офлайн и без GUI/реального конфига: Config сохраняется только в
tmp-путь, Pipeline собирается на лёгких заглушках AudioOut/TTS/STT/Agent/MicIn.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from app import config as cfgmod
from app import pipeline as pmod
from app.brain import fastpath as fastpath_mod
from app.config import Config
from app.pipeline import (
    VOICE_FULL_MAX_CHARS,
    VOICE_SHORT_MAX_CHARS,
    VOICE_SHORT_MAX_SENTENCES,
    Pipeline,
    SentenceStreamer,
)
from app.ui_state import UiState
from app.voice.tts import sanitize

NO_ANSWER = "Я ещё ничего не говорила в этом диалоге."
VOICE_OFF = "Голос сейчас выключен — включи его, и я повторю последний ответ."
FULL_ON_NOTE = "Длинные ответы теперь озвучиваются полностью"
FULL_OFF_NOTE = "Озвучиваю первые 3 предложения…"


# --------------------------------------------------------------------- fakes
class _FakeOut:
    def __init__(self, *args, **kwargs) -> None:
        self.playing = False
        self.energy = 0.0
        self.closed = False

    def enqueue(self, pcm) -> None:
        pass

    def stop_all(self) -> None:
        pass

    def set_gain(self, value) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _FakeTTS:
    def __init__(self, *args, **kwargs) -> None:
        self.said: list[str] = []

    def say(self, text: str):
        self.said.append(text)
        return np.zeros((4,), dtype=np.float32)


class _FakeSTT:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def transcribe(self, audio) -> str:
        return ""

    def preload(self, progress=None) -> None:
        pass


class _FakeMic:
    def __init__(self, *args, **kwargs) -> None:
        self.enabled = True
        self.device = 0
        self.capture_rate = 16000
        self.level = 0.0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def set_enabled(self, value) -> None:
        self.enabled = bool(value)

    def set_paused(self, value) -> None:
        pass

    def close(self) -> None:
        pass


class _FakeSystemAudio:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def stop(self) -> None:
        pass


class _FakeLLM:
    def __init__(self, *args, **kwargs) -> None:
        self.enabled = False
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeAgent:
    def __init__(self, llm, name="Мия", max_steps=6, history_turns=8, **kwargs) -> None:
        self.llm = llm
        self.name = name
        self.max_steps = max_steps
        self.history_turns = history_turns
        self.kwargs = kwargs
        self.asked: list[str] = []
        self.script: list[tuple] = []
        self.error: Exception | None = None
        self.reset_called = False

    def ask(self, text: str):
        self.asked.append(text)
        if self.error is not None:
            raise self.error
        for event in list(self.script):
            yield event

    def reset(self) -> None:
        self.reset_called = True
        self.asked.clear()


def _build(tmp_path: Path, monkeypatch, cfg: Config | None = None, *, real_save: bool = False):
    if cfg is None:
        cfg = Config(system_audio_enabled=False, persist_dialog=False)
    if not real_save:
        cfg.save = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr(pmod, "AudioOut", _FakeOut)
    monkeypatch.setattr(pmod, "TTSEngine", _FakeTTS)
    monkeypatch.setattr(pmod, "STT", _FakeSTT)
    monkeypatch.setattr(pmod, "SystemAudio", _FakeSystemAudio)
    monkeypatch.setattr(pmod, "LLM", _FakeLLM)
    monkeypatch.setattr(pmod, "Agent", _FakeAgent)
    monkeypatch.setattr(pmod, "MicIn", _FakeMic)
    monkeypatch.setattr(pmod, "LESSONS_PATH", tmp_path / "lessons.json")
    monkeypatch.setattr(pmod, "HISTORY_PATH", tmp_path / "history.jsonl")
    monkeypatch.setattr(pmod, "api_key", lambda cfg=None: "")
    ui = UiState()
    pipeline = Pipeline(cfg, ui, silent_warmup=True)
    return pipeline, ui, cfg


def _drain(pipeline: Pipeline) -> list[str]:
    got: list[str] = []
    while True:
        try:
            item = pipeline._speech.get_nowait()
        except queue.Empty:
            break
        if item is not None:
            got.append(item)
    return got


def _run_turn(pipeline: Pipeline, command: str, predicate, timeout: float = 4.0) -> bool:
    pipeline._stop.clear()
    thread = threading.Thread(target=pipeline._agent_loop, name="qa-agent-loop", daemon=True)
    thread.start()
    try:
        pipeline.handle_user_text(command)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return bool(predicate())
    finally:
        pipeline._stop.set()
        try:
            pipeline._requests.put_nowait("")
        except Exception:
            pass
        thread.join(timeout=2.0)
        assert not thread.is_alive(), "поток _agent_loop не завершился"


def _capture(pipeline: Pipeline) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    pipeline.on_chat = lambda kind, text: events.append((kind, str(text)))
    return events


# -------------------------------------------------------------------- config
def test_config_voice_full_answers_default_and_version() -> None:
    assert cfgmod.CONFIG_VERSION == 4
    cfg = Config()
    assert cfg.version == 4
    assert cfg.voice_full_answers is False
    assert isinstance(cfg.voice_full_answers, bool)
    assert "voice_full_answers" in Config.__dataclass_fields__
    assert cfg.as_dict()["voice_full_answers"] is False
    assert cfg.get("voice")["full_answers"] is False
    assert Config(voice_full_answers=True).voice_full_answers is True
    assert Config(voice_full_answers=True).get("voice")["full_answers"] is True


def test_config_voice_full_answers_loads_old_and_saves_isolated(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    path = config_dir / "config.json"
    path.write_text(json.dumps({"version": 4, "name": "Мия"}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", path)

    cfg = Config.load()
    assert cfg.voice_full_answers is False
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["voice_full_answers"] is False and saved["version"] == 4

    cfg.voice_full_answers = True
    cfg.save()
    reloaded = Config.load()
    assert reloaded.voice_full_answers is True
    assert json.loads(path.read_text(encoding="utf-8"))["voice_full_answers"] is True
    assert reloaded.version == 4


# -------------------------------------------------------------------- pipeline
def test_pipeline_init_reads_voice_full_and_last_answer_is_empty(tmp_path: Path, monkeypatch) -> None:
    pipeline, _, _ = _build(tmp_path, monkeypatch)
    assert pipeline.voice_full_answers() is False
    assert pipeline._voice_full_answers is False
    assert pipeline._last_answer_text == ""

    pipeline_full, _, _ = _build(
        tmp_path / "full", monkeypatch, Config(system_audio_enabled=False, persist_dialog=False, voice_full_answers=True)
    )
    assert pipeline_full.voice_full_answers() is True
    assert pipeline_full._voice_full_answers is True


def test_set_voice_full_answers_persists_and_keeps_current_speech(tmp_path: Path, monkeypatch, caplog) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_path = config_dir / "config.json"
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", config_path)
    cfg = Config(system_audio_enabled=False, persist_dialog=False)
    cfg.save()
    pipeline, _, _ = _build(tmp_path, monkeypatch, cfg, real_save=True)

    pipeline._speech.put("уже в очереди")
    with caplog.at_level("INFO", logger="pipeline"):
        result = pipeline.set_voice_full_answers(True)
    assert result is True
    assert pipeline.voice_full_answers() is True
    assert cfg.voice_full_answers is True
    assert list(pipeline._speech.queue) == ["уже в очереди"]
    on_disk = json.loads(config_path.read_text(encoding="utf-8"))
    assert on_disk["voice_full_answers"] is True
    assert any("voice_full_answers" in record.getMessage() for record in caplog.records)
    assert Config.load().voice_full_answers is True

    # persist=False: флаг и cfg меняются, файл и очередь не трогаются.
    result = pipeline.set_voice_full_answers(False, persist=False)
    assert result is False and pipeline.voice_full_answers() is False
    assert cfg.voice_full_answers is False
    assert list(pipeline._speech.queue) == ["уже в очереди"]
    assert json.loads(config_path.read_text(encoding="utf-8"))["voice_full_answers"] is True


def test_repeat_without_last_answer_hint_via_chat_ui_and_voice(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _ = _build(tmp_path, monkeypatch)
    events = _capture(pipeline)
    pipeline._dialog_until = 0.0

    pipeline.handle_user_text("повтори")

    assert pipeline._last_answer_text == ""
    assert ui.bubble_text == NO_ANSWER
    assert _drain(pipeline) == [NO_ANSWER]
    assert events == [("user", "повтори"), ("final", NO_ANSWER)]
    assert pipeline.agent.asked == []
    assert pipeline._busy.is_set() is False
    assert pipeline._requests.empty()
    assert pipeline._dialog_until > time.time()


def test_local_answer_saved_and_repeated_without_llm(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _ = _build(tmp_path, monkeypatch)
    events = _capture(pipeline)
    local_answer = "Сейчас 14:30. Хорошего дня!"
    monkeypatch.setattr(
        fastpath_mod,
        "handle",
        lambda text, **kwargs: local_answer if text == "который час" else None,
    )

    started = _run_turn(pipeline, "который час", lambda: any(kind == "final" for kind, _ in events))
    assert started, "локальный ответ не появился"
    assert pipeline._last_answer_text == sanitize(local_answer)
    assert pipeline.agent.asked == [], "локальная команда не должна уходить агенту"
    assert ("final", local_answer) in events
    assert ui.bubble_text == local_answer
    _drain(pipeline)

    events.clear()
    pipeline.handle_user_text("повтори")
    assert pipeline._last_answer_text == sanitize(local_answer)
    assert _drain(pipeline) == [sanitize(local_answer)]
    assert events == [("user", "повтори"), ("final", sanitize(local_answer))]
    assert ui.bubble_text == sanitize(local_answer)
    assert pipeline.agent.asked == []
    assert pipeline._busy.is_set() is False
    assert pipeline._requests.empty()


def test_repeat_variants_with_polite_address_and_case(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _ = _build(tmp_path, monkeypatch)
    events = _capture(pipeline)
    last = "Последний ответ Мии."
    pipeline._last_answer_text = last
    variants = [
        "повтори",
        "Повтори ещё раз!",
        "скажи ещё раз",
        "озвучь ещё раз",
        "озвучь снова",
        "скажи снова",
        "ещё раз",
        "повтори ответ",
        "не расслышал",
        "не расслышала",
        "не услышал",
        "не услышала",
        "что ты сказала?",
        "что ты сказал?",
        "прочитай ещё раз",
        "повтори, пожалуйста",
        "пожалуйста, повтори ещё раз",
        "Мия, повтори, пожалуйста",
        "повтори, Мия",
        "Мия, я не расслышал",
        "Повтори, пожалуйста, ещё раз!",
    ]
    for phrase in variants:
        events.clear()
        _drain(pipeline)
        pipeline._dialog_until = 0.0
        pipeline.handle_user_text(phrase)
        assert _drain(pipeline) == [last], phrase
        assert ui.bubble_text == last, phrase
        assert events == [("user", phrase), ("final", last)], phrase
        assert pipeline.agent.asked == [], phrase
        assert pipeline._requests.empty(), phrase
        assert pipeline._busy.is_set() is False, phrase


def test_wake_phrase_repeat_without_and_inside_dialog(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _ = _build(tmp_path, monkeypatch)
    events = _capture(pipeline)
    last = "Запомненный ответ."
    pipeline._last_answer_text = last
    pipeline._dialog_until = 0.0

    # Вне диалога: wake-слово снимается, обращение и «пожалуйста» учитываются.
    pipeline.handle_wake_text("Мия, повтори, пожалуйста")
    assert _drain(pipeline) == [last]
    assert events[-1] == ("final", last)
    assert events[-2][0] == "user" and "повтори" in events[-2][1]
    assert pipeline.agent.asked == []

    # Внутри диалога wake-слово может остаться в тексте — всё равно повтор.
    events.clear()
    pipeline._dialog_until = time.time() + 50.0
    pipeline.handle_wake_text("повтори")
    assert _drain(pipeline) == [last]
    assert events[-1] == ("final", last)

    events.clear()
    pipeline.handle_wake_text("Повтори ещё раз, Мия")
    assert _drain(pipeline) == [last]
    assert events[-1] == ("final", last)
    assert pipeline.agent.asked == []


def test_repeat_not_intercepted_for_other_commands(tmp_path: Path, monkeypatch) -> None:
    pipeline, _, _ = _build(tmp_path, monkeypatch)
    events = _capture(pipeline)
    pipeline._last_answer_text = "Старый ответ."
    for phrase in (
        "повтори зарядку",
        "повтори слово",
        "скажи ещё разок",
        "повтори ответ про зарядку",
        "не расслышал адрес",
        "повтори, пожалуйста, зарядку",
    ):
        events.clear()
        _drain(pipeline)
        pipeline._dialog_until = 0.0
        pipeline.handle_user_text(phrase)
        assert _drain(pipeline) == [], phrase
        assert events == [("user", phrase)], phrase
        assert pipeline._last_answer_text == "Старый ответ.", phrase
        assert pipeline._requests.get_nowait() == phrase, phrase
        assert pipeline.agent.asked == [], phrase


def test_repeat_while_busy_enqueues_without_blocking_or_touching_busy(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _ = _build(tmp_path, monkeypatch)
    events = _capture(pipeline)
    pipeline._last_answer_text = "Ответ во время занятости."
    pipeline._dialog_until = 0.0
    pipeline._busy.set()
    try:
        started = time.monotonic()
        pipeline.handle_user_text("повтори")
        elapsed = time.monotonic() - started
        assert elapsed < 1.0
        assert pipeline._busy.is_set() is True  # повтор не выставляет/не сбрасывает _busy
        assert _drain(pipeline) == ["Ответ во время занятости."]
        assert ui.bubble_text == "Ответ во время занятости."
        assert events == [("user", "повтори"), ("final", "Ответ во время занятости.")]
        assert pipeline._dialog_until > time.time()
    finally:
        pipeline._busy.clear()


def test_voice_disabled_repeat_message_without_tts(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _ = _build(tmp_path, monkeypatch)
    events = _capture(pipeline)
    pipeline._last_answer_text = "Ответ, который не озвучится."
    pipeline._dialog_until = 0.0
    pipeline._voice_enabled = False
    _drain(pipeline)

    pipeline.handle_user_text("повтори")
    assert ui.bubble_text == VOICE_OFF
    assert _drain(pipeline) == []
    assert events == [("user", "повтори"), ("final", VOICE_OFF)]
    assert pipeline.agent.asked == []
    assert pipeline._busy.is_set() is False
    assert pipeline._requests.empty()

    # Без последнего ответа и с выключенным голосом — подсказка, тоже без TTS.
    pipeline._last_answer_text = ""
    events.clear()
    pipeline.handle_user_text("повтори")
    assert ui.bubble_text == NO_ANSWER
    assert _drain(pipeline) == []
    assert events == [("user", "повтори"), ("final", NO_ANSWER)]


def test_agent_final_answer_saved_sanitized_and_repeated(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _ = _build(tmp_path, monkeypatch)
    events = _capture(pipeline)
    final_answer = "Финальный ответ. Второе предложение."
    pipeline.agent.script = [
        ("text", "Финальный ответ. "),
        ("text", "Второе предложение."),
        ("final", "**Финальный ответ.** Второе предложение."),
    ]
    ok = _run_turn(pipeline, "расскажи историю", lambda: any(kind == "final" for kind, _ in events))
    assert ok
    expected = sanitize("**Финальный ответ.** Второе предложение.")
    assert "**" not in expected
    assert pipeline._last_answer_text == expected
    assert pipeline.agent.asked == ["расскажи историю"]
    assert ("final", expected) in events
    assert ui.bubble_text == expected
    _drain(pipeline)

    events.clear()
    pipeline.handle_user_text("повтори")
    assert _drain(pipeline) == [expected]
    assert events == [("user", "повтори"), ("final", expected)]
    assert pipeline.agent.asked == ["расскажи историю"]

    # Пустой финал (и финал из одной разметки) не затирает прошлый ответ.
    events.clear()
    pipeline.agent.script = [("text", "Что-то без финала."), ("final", "")]
    ok = _run_turn(
        pipeline,
        "второй вопрос",
        lambda: len(pipeline.agent.asked) == 2 and not pipeline._busy.is_set(),
    )
    assert ok
    assert pipeline._last_answer_text == expected

    pipeline.agent.script = [("final", "***")]
    ok = _run_turn(
        pipeline,
        "третий вопрос",
        lambda: len(pipeline.agent.asked) == 3 and not pipeline._busy.is_set(),
    )
    assert ok
    assert pipeline._last_answer_text == expected


def test_agent_error_does_not_break_and_is_repeatable(tmp_path: Path, monkeypatch) -> None:
    from app.brain import prompt as prompt_mod

    pipeline, ui, _ = _build(tmp_path, monkeypatch)
    events = _capture(pipeline)
    expected_error = sanitize(prompt_mod.ERRORS["llm"])
    pipeline._last_answer_text = "Прошлый ответ."
    pipeline.agent.error = RuntimeError("boom")

    ok = _run_turn(
        pipeline,
        "сломайся",
        lambda: len(pipeline.agent.asked) == 1 and not pipeline._busy.is_set() and bool(ui.bubble_text),
    )
    assert ok
    assert ui.bubble_text == expected_error
    assert pipeline._last_answer_text == expected_error
    assert pipeline._busy.is_set() is False
    assert pipeline._requests.empty()
    _drain(pipeline)

    events.clear()
    pipeline.handle_user_text("повтори")
    assert _drain(pipeline) == [expected_error]
    assert events == [("user", "повтори"), ("final", expected_error)]

    # Ошибка событием агента тоже не ломает цикл и запоминается для повтора.
    pipeline2, ui2, _ = _build(tmp_path, monkeypatch)
    events2 = _capture(pipeline2)
    pipeline2.agent.script = [("error", "ошибка")]
    ok = _run_turn(
        pipeline2,
        "ещё раз сломайся",
        lambda: any(kind == "error" for kind, _ in events2) and not pipeline2._busy.is_set(),
    )
    assert ok
    assert pipeline2._last_answer_text == expected_error
    assert ui2.bubble_text == expected_error
    _drain(pipeline2)
    pipeline2.handle_user_text("повтори")
    assert _drain(pipeline2) == [expected_error]


def test_greetings_and_wake_hints_do_not_overwrite_last_answer(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _ = _build(tmp_path, monkeypatch)
    events = _capture(pipeline)
    pipeline._speak("Слушаю.", bubble="Слушаю…")
    pipeline._on_reminder("проверить почту")
    pipeline._queue_speech("Напоминаю: проверить почту")
    assert pipeline._last_answer_text == ""

    pipeline.handle_user_text("повтори")
    assert ui.bubble_text == NO_ANSWER
    assert events == [("user", "повтори"), ("final", NO_ANSWER)]
    assert pipeline.agent.asked == []


# ---------------------------------------------------------------- full voice
def _six_sentences() -> str:
    return " ".join(f"Предложение номер {i}, довольно длинное для проверки." for i in range(1, 7))


def test_full_mode_speaks_all_sentences_ui_and_chat_get_full_text(tmp_path: Path, monkeypatch) -> None:
    final_text = _six_sentences()
    expected = sanitize(final_text)
    assert len(expected) > VOICE_SHORT_MAX_CHARS
    assert len(sanitize(" ".join(f"Предложение номер {i}." for i in range(1, 7)))) > 0

    normal, ui_normal, _ = _build(tmp_path / "normal", monkeypatch)
    events_normal = _capture(normal)
    normal.agent.script = [("text", final_text), ("final", final_text)]
    ok = _run_turn(normal, "расскажи длинную историю", lambda: any(kind == "final" for kind, _ in events_normal))
    assert ok
    spoken_normal = _drain(normal)
    assert 1 <= len(spoken_normal) <= VOICE_SHORT_MAX_SENTENCES
    assert sum(len(part) for part in spoken_normal) <= VOICE_SHORT_MAX_CHARS
    assert any("Предложение номер 1" in part for part in spoken_normal)
    assert all(part in expected for part in spoken_normal)
    assert ("final", expected) in events_normal
    assert ui_normal.bubble_text == expected
    assert normal._last_answer_text == expected

    # Включаем полную озвучку и повторяем тот же ход.
    full, ui_full, _ = _build(tmp_path / "full", monkeypatch)
    full.set_voice_full_answers(True, persist=False)
    assert full.voice_full_answers() is True
    events_full = _capture(full)
    full.agent.script = [("text", final_text), ("final", final_text)]
    ok = _run_turn(full, "расскажи длинную историю", lambda: any(kind == "final" for kind, _ in events_full))
    assert ok
    spoken_full = _drain(full)
    assert len(spoken_full) > VOICE_SHORT_MAX_SENTENCES
    assert sum(len(part) for part in spoken_full) > VOICE_SHORT_MAX_CHARS
    assert sum(len(part) for part in spoken_full) <= VOICE_FULL_MAX_CHARS
    assert all(part in expected for part in spoken_full)
    assert "Предложение номер 6" in " ".join(spoken_full)
    assert ("final", expected) in events_full
    assert ui_full.bubble_text == expected
    assert full._last_answer_text == expected
    assert full.agent.asked == ["расскажи длинную историю"]


def test_full_mode_stops_before_sentence_that_exceeds_1200(tmp_path: Path, monkeypatch) -> None:
    sentences = [f"Фраза {i:02d}: " + "а" * 85 + "." for i in range(1, 16)]
    final_text = " ".join(sentences)
    expected = sanitize(final_text)
    assert len(expected) > VOICE_FULL_MAX_CHARS

    full, ui, _ = _build(tmp_path / "full", monkeypatch)
    full.set_voice_full_answers(True, persist=False)
    events = _capture(full)
    full.agent.script = [("text", final_text), ("final", final_text)]
    ok = _run_turn(full, "расскажи очень длинную историю", lambda: any(kind == "final" for kind, _ in events))
    assert ok
    spoken = _drain(full)
    total = sum(len(part) for part in spoken)
    assert 3 < len(spoken) < len(sentences)
    assert 0 < total <= VOICE_FULL_MAX_CHARS
    assert spoken == sentences[: len(spoken)], "в озвучку не должно попадать обрезанное предложение"
    assert total + len(sentences[len(spoken)]) > VOICE_FULL_MAX_CHARS
    assert ui.bubble_text == expected
    assert ("final", expected) in events
    assert full._last_answer_text == expected


def test_repeat_long_answer_truncates_to_1200_with_note_and_ignores_short_mode(tmp_path: Path, monkeypatch) -> None:
    sentences = [f"Длинная фраза {i:02d}: " + "б" * 80 + "." for i in range(1, 16)]
    long_answer = " ".join(sentences)
    assert len(long_answer) > VOICE_FULL_MAX_CHARS

    pipeline, ui, _ = _build(tmp_path, monkeypatch)
    assert pipeline.voice_full_answers() is False
    pipeline._last_answer_text = long_answer
    events = _capture(pipeline)
    pipeline._dialog_until = 0.0

    pipeline.handle_user_text("повтори")
    spoken = _drain(pipeline)
    assert len(spoken) == 1
    replay = spoken[0]
    assert len(replay) <= VOICE_FULL_MAX_CHARS
    assert replay.endswith("Дальше — в чате.")
    assert replay.startswith(sentences[0])
    assert sentences[0] in replay
    assert sentences[-1] not in replay
    assert ui.bubble_text == replay
    assert events == [("user", "повтори"), ("final", replay)]
    assert pipeline.agent.asked == []

    # Длинный, но укладывающийся в 1200 ответ повторяется целиком, без пометки.
    medium = ("Короткий ответ. " * 50).strip()
    assert len(medium) <= VOICE_FULL_MAX_CHARS
    pipeline._last_answer_text = medium
    events.clear()
    _drain(pipeline)
    pipeline._dialog_until = 0.0
    pipeline.handle_user_text("скажи ещё раз")
    assert _drain(pipeline) == [sanitize(medium)]
    assert "Дальше — в чате." not in ui.bubble_text


# -------------------------------------------------------------------- tray
def _stub_app(pipeline=None, cfg: Config | None = None):
    from app import main as main_mod

    cfg = cfg or Config(system_audio_enabled=False, persist_dialog=False)

    class StubAction:
        def __init__(self) -> None:
            self.checked = False
            self.calls: list[bool] = []

        def setChecked(self, value) -> None:
            self.checked = bool(value)
            self.calls.append(self.checked)

    class StubUi:
        def __init__(self) -> None:
            self.notes: list[str] = []

        def notify(self, text, hold=4.0) -> None:
            self.notes.append(str(text))

    class StubPipeline:
        def __init__(self, cfg_obj, flag: bool = False) -> None:
            self.cfg = cfg_obj
            self.flag = flag
            self.calls: list[tuple[bool, bool]] = []

        def voice_full_answers(self) -> bool:
            return self.flag

        def set_voice_full_answers(self, enabled, persist=True) -> bool:
            self.calls.append((bool(enabled), bool(persist)))
            self.flag = bool(enabled)
            self.cfg.voice_full_answers = bool(enabled)
            return self.flag

    class StubApp:
        _voice_full_on = main_mod.PetApp._voice_full_on
        toggle_voice_full = main_mod.PetApp.toggle_voice_full

        def __init__(self, cfg_obj, pipeline_obj) -> None:
            self.cfg = cfg_obj
            self.pipeline = pipeline_obj
            self.ui = StubUi()
            self.act_voice_full = StubAction()

    owns_pipeline = pipeline is None
    if pipeline is None:
        pipeline = StubPipeline(cfg)
    app = StubApp(cfg, pipeline)
    app.act_voice_full.setChecked(app._voice_full_on())
    return app, pipeline, owns_pipeline


def test_tray_toggle_voice_full_stub_and_notifications() -> None:
    cfg = Config(system_audio_enabled=False, persist_dialog=False)
    saves: list[bool] = []
    cfg.save = lambda: saves.append(cfg.voice_full_answers)  # type: ignore[method-assign]
    app, stub_pipeline, _ = _stub_app(pipeline=None, cfg=cfg)
    assert app.act_voice_full.checked is False

    app.toggle_voice_full()
    assert stub_pipeline.calls == [(True, True)]
    assert cfg.voice_full_answers is True
    assert app.act_voice_full.checked is True
    assert app.ui.notes[-1] == FULL_ON_NOTE
    assert app._voice_full_on() is True

    app.toggle_voice_full()
    assert stub_pipeline.calls == [(True, True), (False, True)]
    assert cfg.voice_full_answers is False
    assert app.act_voice_full.checked is False
    assert app.ui.notes[-1] == FULL_OFF_NOTE

    # Без pipeline (до старта) переключается cfg и сохраняется.
    app2, _, _ = _stub_app(pipeline=None, cfg=cfg)
    app2.pipeline = None
    saves.clear()
    cfg.voice_full_answers = False
    app2.act_voice_full.setChecked(False)
    app2.toggle_voice_full()
    assert cfg.voice_full_answers is True
    assert saves == [True]
    assert app2.act_voice_full.checked is True
    assert app2.ui.notes[-1] == FULL_ON_NOTE
    app2.toggle_voice_full()
    assert cfg.voice_full_answers is False
    assert saves == [True, False]
    assert app2.ui.notes[-1] == FULL_OFF_NOTE


def test_tray_toggle_voice_full_with_real_pipeline_persists(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_path = config_dir / "config.json"
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", config_path)
    cfg = Config(system_audio_enabled=False, persist_dialog=False)
    cfg.save()
    pipeline, _, _ = _build(tmp_path, monkeypatch, cfg, real_save=True)
    app, _, _ = _stub_app(pipeline=pipeline, cfg=cfg)
    app.act_voice_full.setChecked(app._voice_full_on())

    app.toggle_voice_full()
    assert pipeline.voice_full_answers() is True
    assert cfg.voice_full_answers is True
    assert app.act_voice_full.checked is True
    assert app.ui.notes[-1] == FULL_ON_NOTE
    assert json.loads(config_path.read_text(encoding="utf-8"))["voice_full_answers"] is True

    app.toggle_voice_full()
    assert pipeline.voice_full_answers() is False
    assert cfg.voice_full_answers is False
    assert app.act_voice_full.checked is False
    assert app.ui.notes[-1] == FULL_OFF_NOTE
    assert json.loads(config_path.read_text(encoding="utf-8"))["voice_full_answers"] is False


def test_voice_mode_constants_and_streamer_contract() -> None:
    assert VOICE_FULL_MAX_CHARS == 1200
    assert VOICE_SHORT_MAX_SENTENCES == 3
    assert VOICE_SHORT_MAX_CHARS == 230
    streamer = SentenceStreamer()
    assert streamer.feed("Один. Два! Три?") == ["Один.", "Два!"]
    assert streamer.flush() == ["Три?"]
