"""Мия 3.6: версия, промпт, конфиг и связка Pipeline → эмоциональный голос."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

import app
from app import config as config_mod
from app import pipeline as pmod
from app.brain import dialog_memory, extras, fastpath, humor, prompt
from app.config import Config
from app.ui_state import UiState
from app.voice import emotion
from app.voice.emotion import current_emotion, profile_for


def test_version_capabilities_prompt_and_registry_36() -> None:
    assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")
    assert len(extras.MODULE_NAMES) == 25 and len(set(extras.MODULE_NAMES)) == 25
    cfg = SimpleNamespace(wake_words=["мия"])
    caps = fastpath.handle("что ты умеешь?", cfg=cfg)
    assert caps and "Мия 4.4" in caps
    low = caps.casefold()
    for word in ("голос", "игрив", "озорн", "быстрее", "громче", "дрож", "устал", "ночью", "характер"):
        assert word in low, word
    for phrase in (
        "что нового в 3.0?", "что нового в 3.1?", "что нового в 3.2?", "что нового в 3.3?",
        "что нового в 3.4?", "что нового в 3.5?", "что нового в 3.6?",
    ):
        assert fastpath.handle(phrase, cfg=cfg) == caps
    text = prompt.system_prompt("Мия", "").casefold()
    for word in (
        "3.6", "голос и эмоции", "игривая", "озорная", "возбужден", "дрож",
        "ниже", "медленнее", "тише", "устала", "ночью", "характер", "табу",
    ):
        assert word in text, word


def test_config_voice_emotion_defaults_and_old_config_load(tmp_path, monkeypatch) -> None:
    fresh = Config()
    assert fresh.voice_emotion_enabled is True and fresh.voice_emotion_strength == 1.0
    assert fresh.get("voice")["emotion_enabled"] is True
    assert fresh.get("voice")["emotion_strength"] == 1.0
    assert fresh.initiative_enabled is True and fresh.initiative_chance == 0.55
    assert fresh.initiative_cooldown_minutes == 2.0
    assert fresh.initiative_first_delay_seconds == 55.0 and fresh.initiative_poll_seconds == 30.0
    assert fresh.initiative_after_user_silence_seconds == 20.0 and fresh.initiative_max_per_day == 0
    init_sec = fresh.get("initiative")
    assert init_sec["enabled"] is True and init_sec["chance"] == 0.55 and init_sec["max_per_day"] == 0
    assert Config(initiative_chance=9).initiative_chance == 1.0
    assert Config(initiative_chance=-3).initiative_chance == 0.0
    assert Config(initiative_cooldown_minutes=-1).initiative_cooldown_minutes == 0.0
    assert Config(initiative_poll_seconds=1).initiative_poll_seconds == 5.0
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": 4, "name": "Мия", "voice": "ru-RU-SvetlanaNeural"}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config_mod, "CONFIG_PATH", path)
    cfg = Config.load()
    assert cfg.voice_emotion_enabled is True and cfg.voice_emotion_strength == 1.0
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["voice_emotion_enabled"] is True and saved["voice_emotion_strength"] == 1.0
    assert saved["version"] == 4


def test_current_emotion_follows_real_humor_state_and_offense_decay(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(humor, "HUMOR_PATH", tmp_path / "humor.json")
    cfg = Config(system_audio_enabled=False, persist_dialog=False, stt_streaming=False)
    monkeypatch.setattr(humor, "own_mood", lambda **kw: {"mood": "озорное", "key": "mischievous"})
    now = datetime.now()
    assert current_emotion(now=now, cfg=cfg) == "mischievous"
    humor.note_offense(now=now, cfg=cfg)
    assert humor.offense_level(now=now, cfg=cfg) >= humor.OFFENSE_THRESHOLD
    assert current_emotion(now=now, cfg=cfg) == "offended"
    # через 3 часа обида затухает вдвое (0.4→0.2 < порога) — возвращается настроение
    assert current_emotion(now=now + timedelta(hours=3, seconds=1), cfg=cfg) == "mischievous"
    off = Config(system_audio_enabled=False, voice_emotion_enabled=False)
    assert current_emotion(now=now, cfg=off) == "neutral"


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


class _RecordingTTS:
    instances: list["_RecordingTTS"] = []

    def __init__(self, *args, **kwargs) -> None:
        self.kwargs = kwargs
        self.calls: list[tuple[str, str | None]] = []
        self.emotion_enabled = True
        self.emotion_strength = 1.0
        _RecordingTTS.instances.append(self)

    def say(self, text: str, *, style: str | None = None) -> np.ndarray:
        self.calls.append((text, style))
        return np.ones(8, dtype=np.float32) * 0.1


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


class _DummyAgent:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def ask(self, text: str):
        yield ("final", "Ответ.")

    def reset(self) -> None:
        pass


def _build_pipeline(tmp_path, monkeypatch, cfg):
    cfg.save = lambda: None  # type: ignore[method-assign]
    _RecordingTTS.instances.clear()
    monkeypatch.setattr(pmod, "AudioOut", _DummyOut)
    monkeypatch.setattr(pmod, "TTSEngine", _RecordingTTS)
    monkeypatch.setattr(pmod, "STT", _DummySTT)
    monkeypatch.setattr(pmod, "SystemAudio", _DummySystemAudio)
    monkeypatch.setattr(pmod, "MicIn", _DummyMic)
    monkeypatch.setattr(pmod, "LLM", _DummyLLM)
    monkeypatch.setattr(pmod, "Agent", _DummyAgent)
    monkeypatch.setattr(pmod, "LESSONS_PATH", tmp_path / "lessons.json")
    monkeypatch.setattr(pmod, "HISTORY_PATH", tmp_path / "history.jsonl")
    monkeypatch.setattr(pmod, "api_key", lambda cfg=None: "")
    pipe = pmod.Pipeline(cfg, UiState(), silent_warmup=True)
    return pipe, _RecordingTTS.instances[-1]


def _run_speaker(pipe, lines: list[str]) -> None:
    for line in lines:
        pipe._speech.put(line)
    pipe._speech.put(None)
    pipe._speaker_loop()


def test_pipeline_applies_config_and_speaks_with_current_emotion(tmp_path, monkeypatch) -> None:
    cfg = Config(
        system_audio_enabled=False, persist_dialog=False, stt_streaming=False,
        voice_emotion_enabled=True, voice_emotion_strength=0.75,
    )
    pipe, tts = _build_pipeline(tmp_path, monkeypatch, cfg)
    assert tts.emotion_enabled is True and tts.emotion_strength == 0.75
    assert pipe._last_voice_emotion is None
    # реальный выбор эмоции по обиде (без fake current_emotion)
    monkeypatch.setattr(humor, "HUMOR_PATH", tmp_path / "humor.json")
    monkeypatch.setattr(humor, "own_mood", lambda **kw: {"key": "playful", "mood": "игривое"})
    monkeypatch.setattr(humor, "offense_level", lambda **kw: 0.0)
    _run_speaker(pipe, ["Привет, хороший мой."])
    assert tts.calls[-1] == ("Привет, хороший мой.", "playful")
    assert pipe._last_voice_emotion == "playful"
    # обида → тот же TTS получает «обиженный» профиль; голос меняется
    monkeypatch.setattr(humor, "offense_level", lambda **kw: 0.4)
    _run_speaker(pipe, ["Я не буду шутить."])
    assert tts.calls[-1] == ("Я не буду шутить.", "offended")
    assert pipe._last_voice_emotion == "offended"
    # выключенная эмоциональность → обычный вызов без style
    cfg.voice_emotion_enabled = False
    _run_speaker(pipe, ["Ровный голос."])
    assert tts.calls[-1] == ("Ровный голос.", None)
    assert pipe._last_voice_emotion == "neutral"
    assert profile_for("offended").tremolo_depth > 0


def test_pipeline_offense_priority_over_stormy_mood_and_silent_when_voice_off(tmp_path, monkeypatch) -> None:
    cfg = Config(system_audio_enabled=False, persist_dialog=False, stt_streaming=False)
    pipe, tts = _build_pipeline(tmp_path, monkeypatch, cfg)
    monkeypatch.setattr(humor, "HUMOR_PATH", tmp_path / "humor.json")
    monkeypatch.setattr(humor, "own_mood", lambda **kw: {"key": "tired", "mood": "усталое"})
    monkeypatch.setattr(humor, "offense_level", lambda **kw: 0.3)
    _run_speaker(pipe, ["Мне не до разговоров."])
    assert tts.calls[-1][1] == "offended"
    tts.calls.clear()
    pipe._voice_enabled = False
    _run_speaker(pipe, ["Тишина."])
    assert tts.calls == []
    assert emotion.current_emotion(now=datetime.now(), cfg=cfg) in emotion.VOICE_EMOTIONS
    assert dialog_memory.DIALOG_MEMORY_PATH.name == "dialog_memory.json"


def test_pipeline_voice_requests_per_utterance_style_and_proactive_initiative(tmp_path, monkeypatch) -> None:
    import app.brain.initiative as initiative

    cfg = Config(
        system_audio_enabled=False, persist_dialog=False, stt_streaming=False,
        voice_emotion_enabled=True, initiative_enabled=True,
    )
    pipe, tts = _build_pipeline(tmp_path, monkeypatch, cfg)
    monkeypatch.setattr(emotion, "current_emotion", lambda **kw: "calm")
    assert pipe._voice_emotion_now() == "calm"
    # явная просьба о тоне: следующий ответ звучит пошло-томно, потом возвращается настроение
    pipe._note_voice_request("Скажи пошло, детка")
    assert pipe._voice_emotion_now() == "sultry"
    _run_speaker(pipe, ["Ты сам напросился."])
    assert tts.calls[-1] == ("Ты сам напросился.", "sultry")
    pipe._voice_override = ("sultry", time.monotonic() - 1.0)
    assert pipe._voice_emotion_now() == "calm"
    # грустный/злой явный тон тоже выбирается
    for phrase, expected in (("Говори грустно", "sad"), ("Ответь злым голосом", "angry")):
        pipe._note_voice_request(phrase)
        assert pipe._voice_emotion_now() == expected
        _run_speaker(pipe, ["Проверка тона."])
        assert tts.calls[-1][1] == expected
    pipe._voice_override = None
    # разовый стиль для конкретной реплики (проактивная Мия) перебивает текущую эмоцию
    pipe._speech.put(pmod._SpokenText("Грустная реплика.", "sad"))
    pipe._speech.put("Обычная реплика.")
    pipe._speech.put(None)
    pipe._speaker_loop()
    assert tts.calls[-2:] == [("Грустная реплика.", "sad"), ("Обычная реплика.", "calm")]
    # инициатива: сама спрашивает/говорит, когда пользователь молчит, выбранным тоном
    called = []
    monkeypatch.setattr(
        initiative, "maybe_initiative",
        lambda **kw: called.append(kw) or {"text": "Ты там как, не залип?", "kind": "warm", "tone": "sultry"},
    )
    pipe._humor_last_user_ts = 0.0
    pipe._busy.clear()
    pipe.out.playing = False
    line = pipe._maybe_initiative_now()
    assert line == "Ты там как, не залип?" and called
    queued = pipe._speech.get_nowait()
    assert isinstance(queued, str) and queued == line and getattr(queued, "style", None) == "sultry"
    # busy / недавняя реплика пользователя / выключено / обида — не говорит
    called.clear()
    pipe._busy.set()
    assert pipe._maybe_initiative_now() is None and not called
    pipe._busy.clear()
    pipe._humor_last_user_ts = time.time()
    assert pipe._maybe_initiative_now() is None and not called
    pipe._humor_last_user_ts = 0.0
    pipe.cfg.initiative_enabled = False
    assert pipe._maybe_initiative_now() is None and not called
    pipe.cfg.initiative_enabled = True
    monkeypatch.setattr(pipe, "_humor_offense_active", lambda: True)
    assert pipe._maybe_initiative_now() is None and not called
    assert hasattr(pmod.Pipeline, "_initiative_loop")
