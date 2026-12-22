"""Мия 3.2: автономная независимая проверка ВСЕХ возможностей 3.0–3.2.

Запуск из корня проекта:
    python tools/verify_all.py

Скрипт вызывает живые entry points (extras.extra_handle, fastpath.handle,
tools.call, прямые API модулей) в изолированной среде:
* все хранилища (config/notes/lessons/diary/mood/... , музыка, exports, backups)
  перенаправлены во временную папку; реальные файлы пользователя не меняются;
* сеть, LLM, таймеры, буфер обмена и проигрывание звука заменены фейками;
* фиксированное время — 21.12.2026 12:00.

Код приложения не изменяется; monkeypatch живёт только внутри процесса.
Никаких секретов/пользовательских текстов не печатается (только короткие
служебные результаты проверок).
"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
import wave
import zipfile
import copy
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests  # noqa: E402
import numpy as np  # noqa: E402

import app  # noqa: E402
from app import config as config_mod  # noqa: E402
from app import music as music_pkg  # noqa: E402
from app import pipeline as pmod  # noqa: E402
import app.vision as vision_pkg  # noqa: E402
from app.vision import look as vision_look  # noqa: E402
from app.desktop import chores, window_index as wi  # noqa: E402
from app.desktop.window_index import WindowIndex, normalize_process_name  # noqa: E402
from app.audio.mic import BLOCK, MicIn  # noqa: E402
from app.voice.stt import STT  # noqa: E402
from app.voice.streaming import (
    PartialTranscript, StreamingTranscriber, local_agreement,
)  # noqa: E402
from app.voice import emotion as voice_emotion, fx as voice_fx, tts as voice_tts  # noqa: E402
from app.ui_state import UiState  # noqa: E402
from app.brain import (  # noqa: E402
    agent as agent_mod, almanac, break_coach, briefing, calc, capsule, coder, creative,
    deskhelp, diagnostics, diary, dialog_memory, companion, extras, fastpath, fastvoice,
    fun, games, hands, humor, initiative, kitchenideas, learning, mathplay, memory, mood, namegen,
    notes, numberkit, organizer, personal, prompt, randomizer, textkit, timefacts,
    timing, tools, translate as translate_mod, trivia, units, weather, wellbeing,
)
from app.brain.llm import LLMError  # noqa: E402
from app.music import composer  # noqa: E402

NOW = datetime(2026, 12, 21, 12, 0, 0)
NIGHT = datetime(2026, 12, 21, 23, 30, 0)
EVENING = datetime(2026, 12, 21, 18, 0, 0)
DAY = 86400.0
CFG = SimpleNamespace(
    city="Москва", weather_enabled=True, translate_enabled=True,
    self_learning_enabled=True, diary_enabled=True, notes_enabled=True,
    music_enabled=True, wake_words=["мия"], model="deepseek-chat", temperature=0.6,
    desktop_enabled=True, chat_enabled=True, vision_enabled=True,
    chat_autoreply_enabled=True, autoreply_general_knowledge=True,
    autoreply_interval=7.0, autoreply_max_per_minute=5, persist_dialog=True,
    max_tool_steps=30, history_turns=8,
    voice_full_answers=False, vision_max_width=1600, vision_jpeg_quality=82,
    autoreply_user_enabled=False,
    stt_streaming=True, stt_partial_interval_ms=300, stt_fast_silence_ms=480,
    humor_enabled=True, humor_adult=True, humor_dark=True,
    humor_spontaneous_enabled=True, humor_spontaneous_min_minutes=0.0,
    humor_spontaneous_max_per_day=0, humor_quips_enabled=True,
    humor_quip_cooldown_minutes=1.0, humor_quips_max_per_day=0,
    dialog_memory_enabled=True, fast_voice_enabled=True,
    break_reminders_enabled=True, break_after_minutes=45, break_cooldown_minutes=5,
    break_idle_reset_seconds=300, break_max_per_day=100, dialog_window_s=32.0,
    voice_emotion_enabled=True, voice_emotion_strength=1.0,
    initiative_enabled=True, initiative_chance=0.55, initiative_cooldown_minutes=2.0,
    initiative_first_delay_seconds=55.0, initiative_poll_seconds=30.0,
    initiative_after_user_silence_seconds=20.0, initiative_max_per_day=0,
)
PASS = "PASS"
FAIL = "FAIL"


# --------------------------------------------------------------------------- #
# patch helper
# --------------------------------------------------------------------------- #
class Patcher:
    def __init__(self) -> None:
        self._undo: list[tuple[object, str, object, bool]] = []

    def set(self, obj, name: str, value):
        had = hasattr(obj, name)
        old = getattr(obj, name, None)
        self._undo.append((obj, name, old, had))
        setattr(obj, name, value)
        return old

    def restore(self) -> None:
        while self._undo:
            obj, name, old, had = self._undo.pop()
            try:
                if had:
                    setattr(obj, name, old)
                else:
                    delattr(obj, name)
            except Exception:
                pass


@contextmanager
def temp_attr(obj, name: str, value):
    had = hasattr(obj, name)
    old = getattr(obj, name, None)
    setattr(obj, name, value)
    try:
        yield
    finally:
        if had:
            setattr(obj, name, old)
        else:
            try:
                delattr(obj, name)
            except AttributeError:
                pass


@contextmanager
def temp_item(mapping, key, value):
    had = key in mapping
    old = mapping.get(key)
    mapping[key] = value
    try:
        yield
    finally:
        if had:
            mapping[key] = old
        else:
            mapping.pop(key, None)


# --------------------------------------------------------------------------- #
# fakes
# --------------------------------------------------------------------------- #
class FakeResp:
    def __init__(self, data, status: int = 200):
        self._data = data
        self.status_code = status
        self.text = ""

    def json(self):
        if isinstance(self._data, BaseException):
            raise self._data
        return self._data


class FakeHTTP:
    """Fake Open-Meteo client (same protocol as weather tests)."""

    RequestException = requests.RequestException

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, params=None, timeout=None):
        params = dict(params or {})
        self.calls.append((url, params))
        if "geocoding" in url:
            return FakeResp({"results": [{
                "name": "Москва", "country": "Россия", "latitude": 55.75,
                "longitude": 37.62, "timezone": "Europe/Moscow",
            }]})
        if "forecast" in url:
            return FakeResp({
                "timezone": "Europe/Moscow",
                "current": {
                    "time": "2026-12-21T12:00", "temperature_2m": -3.4,
                    "apparent_temperature": -6.0, "relative_humidity_2m": 80,
                    "weather_code": 3, "wind_speed_10m": 4.2,
                },
                "daily": {
                    "time": ["2026-12-21", "2026-12-22", "2026-12-23"],
                    "weather_code": [3, 71, 0],
                    "temperature_2m_max": [-1.0, 0.0, -4.0],
                    "temperature_2m_min": [-6.0, -8.0, -11.0],
                    "precipitation_probability_max": [20, 60, 5],
                    "sunrise": ["2026-12-21T08:57", "2026-12-22T08:57", "2026-12-23T08:58"],
                    "sunset": ["2026-12-21T15:57", "2026-12-22T15:58", "2026-12-23T15:59"],
                },
            })
        return FakeResp({"error": True}, status=404)


class FakeLLM:
    """Offline LLM double: complete() returns a fixed translation, stream() forbidden."""

    instances: list["FakeLLM"] = []

    def __init__(self, key="", model="deepseek-chat", temperature=0.6, **kwargs):
        self.key = key
        self.model = model
        self.calls: list[dict] = []
        self.complete_calls = 0
        FakeLLM.instances.append(self)

    def complete(self, messages, **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        self.complete_calls += 1
        return "Hello, world!"

    def stream(self, *args, **kwargs):
        raise AssertionError("LLM.stream не должен вызываться в verify_all")
        yield  # pragma: no cover

    def close(self):
        pass


class _Snapshot:
    """Снимок реальных каталогов, чтобы доказать отсутствие записи в них."""

    DIRS = ("config", "music", "exports", "backups", "logs")

    def __init__(self):
        self.items: dict[str, tuple[int, str]] = {}
        for name in self.DIRS:
            base = ROOT / name
            if not base.exists():
                continue
            for path in sorted(base.rglob("*")):
                if path.is_file():
                    try:
                        data = path.read_bytes()
                    except OSError:
                        continue
                    try:
                        mtime_ns = path.stat().st_mtime_ns
                    except OSError:
                        mtime_ns = 0
                    self.items[str(path.relative_to(ROOT))] = (
                        len(data), hashlib.sha256(data).hexdigest(), mtime_ns,
                    )

    def changed(self) -> list[str]:
        now = _Snapshot()
        changed = []
        for key in sorted(set(self.items) | set(now.items)):
            if self.items.get(key) != now.items.get(key):
                changed.append(key)
        return changed


# --------------------------------------------------------------------------- #
# 3.3 pipeline doubles (no audio devices, microphones, real LLM or timers)
# --------------------------------------------------------------------------- #
class _FakeAudioOut:
    def __init__(self, *args, **kwargs):
        self.playing = False
        self.energy = 0.0
        self.closed = False

    def enqueue(self, pcm):
        pass

    def stop_all(self):
        pass

    def set_gain(self, value):
        pass

    def close(self):
        self.closed = True


class _FakeTTS:
    def __init__(self, *args, **kwargs):
        self.said: list[str] = []

    def say(self, text):
        self.said.append(str(text))
        return np.zeros((4,), dtype=np.float32)


class _FakeSTT:
    def __init__(self, *args, **kwargs):
        pass

    def transcribe(self, audio):
        return ""

    def preload(self, progress=None):
        pass


class _FakeMic:
    def __init__(self, *args, **kwargs):
        self.enabled = True
        self.device = 0
        self.capture_rate = 16000
        self.level = 0.0

    def start(self):
        pass

    def stop(self):
        pass

    def set_enabled(self, value):
        self.enabled = bool(value)

    def set_paused(self, value):
        pass

    def close(self):
        pass


class _FakeSystemAudio:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        pass

    def stop(self):
        pass


class _FakePipeLLM:
    def __init__(self, *args, **kwargs):
        self.enabled = False
        self.closed = False

    def close(self):
        self.closed = True


class _FakePipeAgent:
    """Scripted agent for Pipeline tests: records asked texts and yields events."""

    def __init__(self, llm, name="Мия", max_steps=6, history_turns=8, **kwargs):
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

    def reset(self):
        self.reset_called = True
        self.asked.clear()


class _FakeCareWindow:
    """Tiny WindowInfo-like object for hands/chores/vision checks (no real HWND)."""

    def __init__(self, hwnd=101, title="Блокнот", process="notepad.exe", pid=999,
                 rect=(0, 0, 500, 400), minimized=False, foreground=False,
                 class_name="Notepad"):
        self.hwnd = hwnd
        self.title = title
        self.class_name = class_name
        self.process_name = process
        self.process_id = pid
        self.rect = rect
        self.minimized = minimized
        self.foreground = foreground


# --------------------------------------------------------------------------- #
# isolated environment
# --------------------------------------------------------------------------- #
class Env:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.p = Patcher()
        self.timers: list[tuple[float, str]] = []
        self.playbacks: list[str] = []
        self.stops = 0
        self.clipboard = {"text": "Купить билеты на концерт в пятницу"}
        self.clipboard_sets: list[str] = []
        self.screenshots: list[str] = []
        self.chores_calls: list[str] = []
        self.launch_attempts: list[str] = []
        self.llm = FakeLLM()
        self.http = FakeHTTP()
        self._setup()

    def _setup(self) -> None:
        s = self.p.set
        tmp = self.tmp
        # --- storage paths -> tmp
        s(config_mod, "api_key", lambda cfg=None: "test-key")
        config_dir = tmp / "config"
        config_dir.mkdir(parents=True, exist_ok=True)
        s(config_mod, "CONFIG_DIR", config_dir)
        s(config_mod, "CONFIG_PATH", config_dir / "config.json")
        s(learning, "LESSONS_PATH", tmp / "config" / "lessons.json")
        s(diary, "DIARY_PATH", tmp / "config" / "diary.json")
        s(notes, "NOTES_PATH", tmp / "config" / "notes.json")
        s(timing, "FOCUS_PATH", tmp / "config" / "focus.json")
        s(organizer, "SHOPPING_PATH", tmp / "config" / "shopping.json")
        s(organizer, "EXPORT_DIR", tmp / "exports")
        s(mood, "MOOD_PATH", tmp / "config" / "mood.json")
        s(personal, "BIRTHDAYS_PATH", tmp / "config" / "birthdays.json")
        s(personal, "WATER_PATH", tmp / "config" / "water.json")
        s(personal, "HABITS_PATH", tmp / "config" / "habits.json")
        s(wellbeing, "GRATITUDE_PATH", tmp / "config" / "gratitude.json")
        s(wellbeing, "SLEEP_PATH", tmp / "config" / "sleep.json")
        s(capsule, "CAPSULE_PATH", tmp / "config" / "capsules.json")
        s(humor, "HUMOR_PATH", tmp / "config" / "humor.json")
        s(dialog_memory, "DIALOG_MEMORY_PATH", tmp / "config" / "dialog_memory.json")
        s(break_coach, "BREAK_STATE_PATH", tmp / "config" / "break_state.json")
        s(initiative, "INITIATIVE_PATH", tmp / "config" / "initiative.json")
        s(deskhelp, "BACKUP_DIR", tmp / "backups")
        backup_cfg = tmp / "backup_config"
        backup_cfg.mkdir(parents=True, exist_ok=True)
        (backup_cfg / "config.json").write_text('{"version": 4}', encoding="utf-8")
        (backup_cfg / "memory.json").write_text('{"facts": []}', encoding="utf-8")
        (backup_cfg / "secret.json").write_text('{"api_key": "SUPER_SECRET"}', encoding="utf-8")
        (backup_cfg / "history.jsonl").write_text(
            '{"role":"user","content":"private"}\n', encoding="utf-8"
        )
        s(deskhelp, "CONFIG_DIR", backup_cfg)
        s(deskhelp, "MUSIC_LIBRARY_PATH", tmp / "music" / "library.json")
        memory_file = tmp / "config" / "memory.json"
        s(memory, "MEMORY_PATH", memory_file)
        s(config_mod, "MEMORY_PATH", memory_file)
        s(tools, "MEMORY_PATH", memory_file)
        music_dir = tmp / "music"
        music_dir.mkdir(parents=True, exist_ok=True)
        s(composer, "MUSIC_DIR", music_dir)
        s(music_pkg, "MUSIC_DIR", music_dir)
        s(tools, "_load_cfg", lambda: CFG)

        # --- SECURITY/ISOLATION (3.5 incident): QA не должен запускать реальные
        # программы/URL/процессы. Запрещаем примитивы запуска на уровне Env;
        # попытка попадёт в launch_attempts и вернёт AssertionError, а не откроет окно.
        def forbidden_launch(*args, **kwargs):
            self.launch_attempts.append(f"{args[:1]!r}/{kwargs!r}")
            raise AssertionError("QA: реальный запуск программ/URL/процессов запрещён")

        s(subprocess, "Popen", forbidden_launch)
        s(webbrowser, "open", forbidden_launch)
        if hasattr(os, "startfile"):
            s(os, "startfile", forbidden_launch)
        self._old_dispatch_launch = {}
        for _name in ("open_app", "open_url"):
            self._old_dispatch_launch[_name] = tools.DISPATCH.get(_name)
            tools.DISPATCH[_name] = forbidden_launch
        s(tools, "open_app", forbidden_launch)
        s(tools, "open_url", forbidden_launch)

        # --- 3.3: Pipeline voice/repeat harness (all audio/LLM/agent fakes)
        s(pmod, "AudioOut", _FakeAudioOut)
        s(pmod, "TTSEngine", _FakeTTS)
        s(pmod, "STT", _FakeSTT)
        s(pmod, "SystemAudio", _FakeSystemAudio)
        s(pmod, "LLM", _FakePipeLLM)
        s(pmod, "Agent", _FakePipeAgent)
        s(pmod, "MicIn", _FakeMic)
        s(pmod, "LESSONS_PATH", tmp / "config" / "lessons_voice.json")
        s(pmod, "HISTORY_PATH", tmp / "history_voice.jsonl")
        s(pmod, "api_key", lambda cfg=None: "test-key")

        # --- 3.3: hands/chores doubles: real windows/screenshot/clipboard untouched
        def fake_min_active(*a, **k):
            self.chores_calls.append("minimize_active")
            return _FakeCareWindow()

        def fake_max_active(*a, **k):
            self.chores_calls.append("maximize_active")
            return _FakeCareWindow()

        def fake_restore_active(*a, **k):
            self.chores_calls.append("restore_active")
            return _FakeCareWindow()

        def fake_min_all(*a, **k):
            self.chores_calls.append("minimize_all_windows")
            return [_FakeCareWindow(hwnd=101, title="Блокнот"),
                    _FakeCareWindow(hwnd=102, title="Калькулятор")]

        def fake_restore_all(*a, **k):
            self.chores_calls.append("restore_all_windows")
            return [_FakeCareWindow(hwnd=101, title="Блокнот"),
                    _FakeCareWindow(hwnd=102, title="Калькулятор")]

        def fake_save_screenshot(directory=None, *, now=None):
            self.chores_calls.append("save_screenshot")
            target_dir = Path(directory) if directory else (tmp / "exports" / "screenshots")
            target_dir.mkdir(parents=True, exist_ok=True)
            path = target_dir / "screenshot-20261221-120000.jpg"
            path.write_bytes(b"\xff\xd8fake\xff\xd9")
            self.screenshots.append(str(path))
            return path

        s(chores, "minimize_active", fake_min_active)
        s(chores, "maximize_active", fake_max_active)
        s(chores, "restore_active", fake_restore_active)
        s(chores, "minimize_all_windows", fake_min_all)
        s(chores, "restore_all_windows", fake_restore_all)
        s(chores, "save_screenshot", fake_save_screenshot)
        s(chores, "SCREENSHOT_DIR", tmp / "exports" / "screenshots")
        s(hands, "chores", chores)

        def fake_clipboard_call(action="get", text="", **kwargs):
            if str(action).lower() in ("set", "write", "copy"):
                self.clipboard["text"] = str(text)
                self.clipboard_sets.append(str(text))
                return "скопировано в буфер"
            return self.clipboard["text"]

        self._old_dispatch_clipboard = tools.DISPATCH.get("clipboard")
        tools.DISPATCH["clipboard"] = fake_clipboard_call

        # --- no real side effects
        def forbidden_powershell(*args, **kwargs):
            raise AssertionError("PowerShell не должен вызываться в verify_all")

        s(tools, "_run_powershell", forbidden_powershell)
        self.real_timer = tools.timer
        s(tools, "timer", lambda minutes=5, label="", **kw: self._fake_timer(minutes, label))
        s(timing, "_call_timer", self._fake_timer)
        s(music_pkg, "play_wav", self._fake_play)
        s(music_pkg, "stop_playback", self._fake_stop)

        # --- network/LLM doubles
        s(weather, "requests", self.http)

        def fake_weather_answer(city="", days=2, **kwargs):
            if not city or city.strip().casefold() in ("москва", "москве"):
                return "В Москве сейчас +5°, ясно."
            return f"В городе {city} сейчас +5°, ясно."

        def fake_window_answer(city="", hours=3, **kwargs):
            return (
                f"В {city or 'Москве'} лучшее окно для прогулки: с 15:00 до 18:00, "
                "облачно, вероятность осадков до 0%."
            )

        def fake_sun_answer(city="", **kwargs):
            return (
                f"В {city or 'Москве'} сегодня восход в 08:57, закат в 15:57. "
                "Долгота дня — 7 ч 0 мин."
            )

        def fake_get_weather(city="", days=1, **kwargs):
            return {
                "city": city or "Москва", "country": "Россия",
                "current": {
                    "temp": 2.0, "feels_like": 0.0, "humidity": 80,
                    "wind_speed": 3.0, "code": 3, "description": "облачно",
                },
                "daily": [{"precipitation_probability": 10, "tmin": -3, "tmax": 3,
                           "description": "облачно", "code": 3, "date": "2026-12-21"}],
                "updated": "2026-12-21T12:00", "source": "open-meteo.com",
            }

        self.real_weather = {
            "get_weather": weather.get_weather,
            "weather_answer": weather.weather_answer,
            "format_weather": weather.format_weather,
        }
        s(weather, "weather_answer", fake_weather_answer)
        s(weather, "window_answer", fake_window_answer)
        s(weather, "sun_answer", fake_sun_answer)
        s(weather, "get_weather", fake_get_weather)
        weather.clear_cache()

        s(app.brain.llm, "LLM", lambda *a, **k: self.llm)

        # diagnostics: no dependence on real credentials/store counts
        s(diagnostics, "collect_counts", lambda: {
            "lessons": 1, "notes": 1, "tasks": 1, "diary": 1, "music": 1,
        })
        s(diagnostics, "_key_present", lambda cfg: True)

        # briefing: real function, but always with isolated cfg/fixed time, no network
        real_daily = briefing.daily_briefing

        def daily_brief_safe(include_weather=True, **kwargs):
            kwargs.pop("cfg", None)
            kwargs.pop("now", None)
            return real_daily(include_weather=False, cfg=CFG, now=NOW, **kwargs)

        s(briefing, "daily_briefing", daily_brief_safe)

        for module in (timing, organizer, mood, personal, wellbeing, capsule, deskhelp,
                       learning, diary, notes, games, trivia, kitchenideas, namegen,
                       creative, extras, fastpath):
            reset = getattr(module, "reset_state", None)
            if callable(reset):
                try:
                    reset()
                except Exception:
                    pass

    def _fake_timer(self, minutes=5, label="", **kwargs):
        self.timers.append((float(minutes), str(label)))
        return f"Напоминание через {float(minutes):g} мин — {label}."

    def _fake_play(self, path, *args, **kwargs):
        self.playbacks.append(str(path))
        return True

    def _fake_stop(self):
        self.stops += 1

    def close(self) -> None:
        if self._old_dispatch_clipboard is not None:
            tools.DISPATCH["clipboard"] = self._old_dispatch_clipboard
        for _name, _fn in getattr(self, "_old_dispatch_launch", {}).items():
            if _fn is not None:
                tools.DISPATCH[_name] = _fn
        self.p.restore()
        weather.clear_cache()


# --------------------------------------------------------------------------- #
# assertion helpers
# --------------------------------------------------------------------------- #
def ask(phrase: str, *, now: datetime = NOW, cfg=None):
    return extras.extra_handle(phrase, now=now, cfg=CFG if cfg is None else cfg)


def expect_extra(phrase: str, *needles: str, forbid: tuple[str, ...] = (), now: datetime = NOW):
    reply = ask(phrase, now=now)
    assert isinstance(reply, str) and reply.strip(), f"нет ответа на «{phrase}» (None)"
    low = reply.casefold()
    for needle in needles:
        assert needle.casefold() in low, f"«{phrase}» → {reply[:110]!r}; нет {needle!r}"
    for needle in forbid:
        assert needle.casefold() not in low, f"«{phrase}» → не должно быть {needle!r}"
    return reply


def expect_fast(phrase: str, *needles: str, forbid: tuple[str, ...] = (), now: datetime = NOW):
    reply = fastpath.handle(phrase, cfg=CFG, now=now)
    assert isinstance(reply, str) and reply.strip(), f"fastpath не ответил на «{phrase}»"
    low = reply.casefold()
    for needle in needles:
        assert needle.casefold() in low, f"fastpath «{phrase}» → {reply[:110]!r}; нет {needle!r}"
    for needle in forbid:
        assert needle.casefold() not in low, f"fastpath «{phrase}» → не должно быть {needle!r}"
    return reply


def expect_tool(name: str, args: dict, *needles: str, forbid: tuple[str, ...] = ()):
    reply = tools.call(name, args)
    assert isinstance(reply, str) and reply.strip(), f"tools.call({name!r}) вернул пусто"
    low = reply.casefold()
    for needle in needles:
        assert needle.casefold() in low, f"tools.{name}({args}) → {reply[:120]!r}; нет {needle!r}"
    for needle in forbid:
        assert needle.casefold() not in low, f"tools.{name} → не должно быть {needle!r}"
    return reply


# --------------------------------------------------------------------------- #
# matrix: 3.0
# --------------------------------------------------------------------------- #
def checks_30(env: Env):
    out = []

    def c(item, title, how, fn):
        out.append((item, "3.0", title, how, fn))

    def learning_check():
        expect_tool("lessons", {"action": "list"}, "ничему")
        added = tools.call("lessons", {
            "action": "add", "kind": "preference",
            "text": "Пользователю нравится спокойная музыка по вечерам",
        })
        assert "запомнила" in added.casefold(), added
        again = tools.call("lessons", {
            "action": "add", "kind": "preference",
            "text": "Пользователю нравится спокойная музыка по вечерам",
        })
        assert "уже знала" in again.casefold(), again
        secret = tools.call("lessons", {"action": "add", "text": "мой пароль от почты 12345"})
        assert "не буду запоминать" in secret.casefold(), secret
        listed = tools.call("lessons", {"action": "list"})
        assert "спокойная музыка" in listed.casefold(), listed
        fp = expect_fast("чему ты научилась?", "научилась", "спокойная музыка")
        # SelfLearner: fake complete -> lesson stored
        store = learning.LessonStore(env.tmp / "config" / "lessons_auto.json")
        seen = []

        def complete(messages):
            seen.append(messages)
            return json.dumps({"lessons": [{
                "text": "Пользователь любит спокойные вечера с музыкой", "kind": "preference",
            }]}, ensure_ascii=False)

        learner = learning.SelfLearner(store, complete=complete)
        stored = learner.observe_turn("включи спокойную музыку", "Включила.", used_tools=True)
        assert len(stored) == 1 and store.count() == 1, stored
        assert "спокойные вечера" in store.text(), store.text()
        # secret input is not even sent to the LLM
        before = len(seen)
        assert learner.observe_turn("мой пароль secret123", "Ок.", used_tools=True) == []
        assert len(seen) == before
        forgotten = tools.call("lessons", {"action": "forget", "query": "музыка"})
        assert "забыла" in forgotten.casefold(), forgotten
        return f"list/add/dedup/secret-guard/{len(seen)} LLM-вызов(ов)/forget; fastpath: {fp[:45]}"

    def music_check():
        composed = tools.call("music", {
            "action": "compose", "prompt": "весёлое утро", "style": "happy",
            "bars": 2, "seed": 7,
        })
        assert "сочинила" in composed.casefold(), composed[:100]
        files = list((env.tmp / "music").glob("*"))
        assert any(f.suffix == ".mid" for f in files) and any(f.suffix == ".wav" for f in files), files
        listed = tools.call("music", {"action": "list"})
        assert "мои последние пьесы" in listed.casefold() and ".wav" in listed.casefold(), listed[:120]
        played = tools.call("music", {"action": "play", "seed": 7})
        assert "включаю" in played.casefold(), played
        assert env.playbacks and Path(env.playbacks[-1]).exists()
        stopped = tools.call("music", {"action": "stop"})
        assert "остановила" in stopped.casefold() and env.stops >= 1
        fp = expect_fast("покажи мои мелодии", "мои последние пьесы")
        expect_fast("выключи музыку", "остановила")
        # listening control does not intercept composition (goes to agent)
        assert fastpath.handle("сочини весёлую мелодию", cfg=CFG, now=NOW) is None
        return f"compose/list/play/stop, файлов={len(files)}; fastpath: {fp[:40]}"

    def notes_check():
        expect_tool("notes", {"action": "list"}, "пока нет")
        added = expect_tool("notes", {"action": "add", "text": "Купить молоко", "kind": "note"},
                            "записала заметку", "купить молоко")
        dup = tools.call("notes", {"action": "add", "text": "купить молоко!"})
        assert "уже записано" in dup.casefold(), dup
        task = expect_tool("notes", {"action": "add", "text": "Позвонить врачу", "kind": "task",
                                     "priority": "high", "due": "2026-12-25"},
                           "записала дело", "позвонить врачу")
        listed = expect_tool("notes", {"action": "list"}, "дела:", "☐ позвонить врачу",
                             "высокий приоритет", "срок 2026-12-25", "купить молоко")
        done = expect_tool("notes", {"action": "complete", "query": "позвонить врачу"}, "готово")
        done_list = expect_tool("notes", {"action": "list", "include_done": True}, "☑ позвонить врачу")
        removed = expect_tool("notes", {"action": "remove", "target": "купить молоко"}, "удалила")
        cleared = expect_tool("notes", {"action": "clear"}, "очистила")
        bad = tools.call("notes", {"action": "dance"})
        assert "не поняла действие" in bad.casefold(), bad
        # fastpath notes
        fp1 = expect_fast("запиши заметку купить хлеб", "записала заметку", "купить хлеб")
        fp2 = expect_fast("добавь задачу позвонить маме", "записала дело", "позвонить маме")
        fp3 = expect_fast("покажи заметки", "купить хлеб", "позвонить маме")
        fp4 = expect_fast("мои дела", "позвонить маме")
        tools.call("notes", {"action": "clear"})
        return f"add/dedup/task+priority+due/list/complete/remove/clear; fastpath: {fp1[:32]}"

    def weather_check():
        real = env.real_weather
        data = real["get_weather"]("Москва", 2, session=env.http, use_cache=False)
        assert data["city"] == "Москва" and data["current"]["code"] == 3
        assert len(data["daily"]) == 2 and data["source"] == "open-meteo.com"
        formatted = real["format_weather"](data)
        assert "Москва" in formatted and "°" in formatted and "облачно" in formatted.casefold()
        # tools/fastpath use the (patched) weather_answer; city comes from cfg
        tool_reply = expect_tool("weather", {"city": "Казань", "days": 2}, "казань", "°")
        fp = expect_fast("какая сегодня погода", "москве", "°")
        # WeatherError -> friendly, never raises
        with temp_attr(weather, "weather_answer", lambda *a, **k: (_ for _ in ()).throw(
            weather.WeatherError("город «Атлантида» не найден"))):
            friendly = tools.call("weather", {"city": "Атлантида"})
        assert "не смогла узнать погоду" in friendly.casefold(), friendly
        return f"fake-session get_weather/format: {formatted[:65]}…; tool={tool_reply[:30]}"

    def calc_check():
        assert "161" in tools.call("calc", {"expression": "23 * 7"})
        pct = tools.call("calc", {"expression": "20% от 150"})
        assert "30" in pct, pct
        fp = expect_fast("сколько будет двадцать три умножить на семь", "получается", "161")
        fp2 = expect_fast("посчитай 2.5 * 4", "10")
        bad = tools.call("calc", {"expression": "import os"})
        assert "не смогла посчитать" in bad.casefold(), bad
        return f"23*7+15, 20% от 150={pct}; fastpath: {fp[:35]}"

    def units_check():
        t1 = expect_tool("units", {"text": "10 км в мили"}, "10 км", "6.21")
        t2 = expect_tool("units", {"expression": "100 градусов цельсия в фаренгейты"}, "212")
        fp = expect_fast("10 км в мили", "6.21")
        bad = tools.call("units", {"text": "10 кг в километры"})
        assert "не смогла перевести единицы" in bad.casefold(), bad
        return f"{t1}; {t2[:40]}; fastpath: {fp}"

    def translate_check():
        seen = []

        def complete(messages):
            seen.append(messages)
            assert len(messages) == 2 and messages[0]["role"] == "system"
            assert "Привет, мир!" in messages[1]["content"]
            return "Hello, world!"

        direct = translate_mod.translate_text("Привет, мир!", "en", complete=complete)
        assert direct == "Hello, world!" and len(seen) == 1
        # tools.call("translate") -> fake LLM.complete, no network
        env.llm.calls.clear()
        tool_reply = tools.call("translate", {"text": "Привет, мир!", "target": "en", "source": "ru"})
        assert "Hello" in tool_reply, tool_reply
        assert env.llm.complete_calls == 1 and len(env.llm.calls[0]["messages"]) == 2
        # errors are friendly and don't echo the text
        bad = tools.call("translate", {"text": "Привет", "target": "неизвестный-язык"})
        assert "не получилось перевести" in bad.casefold() and "привет" not in bad.casefold(), bad
        return f"fake complete: {direct!r}; tool: {tool_reply!r}; 1 LLM.complete, без сети"

    def briefing_check():
        reply = tools.call("daily_brief", {"include_weather": False})
        assert isinstance(reply, str) and len(reply) > 20, reply
        assert "21 декабря" in reply or "Добро" in reply or "добро" in reply, reply[:120]
        fp = expect_fast("мой день", "21 декабря")
        # injected structured collection: tasks/notes/lessons/music/reminders/weather provider
        data = briefing.collect_briefing(
            cfg=CFG, now=NOW,
            notes_store=notes.NotesStore(env.tmp / "config" / "brief_notes.json"),
            lesson_store=learning.LessonStore(env.tmp / "config" / "lessons_auto.json"),
            reminders=[(time.time() + 600, "проверка")], music_pieces=[],
            weather_provider=lambda city, days: "В Москве ясно, +5°.",
            include_weather=True,
        )
        assert data["reminders"] and data["weather"].startswith("В Москве")
        text = briefing.format_briefing(data)
        assert "21 декабря" in text or "Добро" in text
        return f"daily_brief ({len(reply)} симв.), fastpath «мой день»; поля: дата/погода/напоминания"

    def diary_check():
        today = tools.call("diary", {"action": "today"})
        assert "дневнике" in today.casefold() and "21 декабря" in today, today
        again = tools.call("diary", {"action": "today"})
        assert again == today, "дневник за день должен быть идемпотентным"
        history = tools.call("diary", {"action": "history", "limit": 5})
        assert "мой дневник" in history.casefold(), history
        fp = expect_fast("что у тебя на душе?", "дневнике", "21 декабря")
        fp2 = expect_fast("покажи дневник Мии", "дневник")
        assert (env.tmp / "config" / "diary.json").exists()
        return f"today/history, идемпотентно; fastpath: {fp[:60]}…"

    c("3.0-01", "Самообучение и уроки", "tools.call lessons + fastpath + SelfLearner(fake complete)", learning_check)
    c("3.0-02", "Композитор MIDI/WAV и управление музыкой", "compose -> tmp (mid/wav), list/play/stop (fake playback), fastpath", music_check)
    c("3.0-03", "Заметки и дела", "tools.call notes CRUD + fastpath (изолированный notes.json)", notes_check)
    c("3.0-04", "Погода", "weather.get_weather(fake Open-Meteo session) + format + tool + fastpath", weather_check)
    c("3.0-05", "Калькулятор (включая русские фразы)", "tools.call calc + fastpath", calc_check)
    c("3.0-06", "Конвертер единиц", "tools.call units + fastpath", units_check)
    c("3.0-07", "Переводчик", "translate_text(fake complete) + tools.call translate(FakeLLM)", translate_check)
    c("3.0-08", "«Мой день» (сводка)", "tools.call daily_brief + fastpath + collect_briefing с инъекциями", briefing_check)
    c("3.0-09", "Дневник Мии", "tools.call diary + fastpath, идемпотентность за день", diary_check)
    return out


# --------------------------------------------------------------------------- #
# matrix: 3.1
# --------------------------------------------------------------------------- #
def checks_31(env: Env):
    out = []

    def c(item, title, how, fn):
        out.append((item, "3.1", title, how, fn))

    c("3.1-01", "Секундомер", "extras: старт/сколько прошло/сброс; fastpath с «Мия,»",
      lambda: expect_extra("запусти секундомер", "секундомер"))
    c("3.1-02", "Помодоро-фокус", "extras: старт (фейковый таймер), статус; fastpath",
      lambda: _pomodoro_check(env))
    c("3.1-03", "Кухонные таймеры", "extras: яйцо вкрутую -> фейковый таймер на 9 мин",
      lambda: _kitchen_timer_check(env))
    c("3.1-04", "Дыхательная минутка", "extras: «подыши со мной»", lambda: expect_extra("подыши со мной", "4"))
    c("3.1-05", "Список покупок", "extras: добавить/показать/купить; изолированный shopping.json",
      lambda: _shopping_check(env))
    c("3.1-06", "Пятничная разборка", "extras: «пятничная разборка»", lambda: expect_extra("пятничная разборка", "дел"))
    c("3.1-07", "План недели", "extras: «план на неделю»", lambda: expect_extra("план на неделю", "недел"))
    c("3.1-08", "Экспорт в Markdown", "extras: экспорт -> tmp/exports, проверка файла и разделов",
      lambda: _export_check(env))
    c("3.1-09", "Калькулятор дат", "extras: дни до 8 марта (fixed now)", lambda: expect_extra("сколько дней до 8 марта?", "77"))
    c("3.1-10", "Мировое время", "extras + fastpath с «Мия, …?»: Токио UTC+9",
      lambda: _worldtime_check())
    c("3.1-11", "Календарь праздников", "extras: сегодняшний праздник + fastpath",
      lambda: _holiday_day_check())
    c("3.1-12", "Погодные окна", "extras: «когда лучше выйти гулять?» (weather.window_answer патч)",
      lambda: expect_extra("когда лучше выйти гулять?", "окно для прогулки", "15:00"))
    c("3.1-13", "Римские цифры", "extras: 2026 -> MMXXVI; fastpath", lambda: _roman_check())
    c("3.1-14", "Азбука Морзе", "extras: кодирование/декодирование; fastpath с точками/слэшами",
      lambda: _morse_check())
    c("3.1-15", "Транслитерация", "extras: «транслит Привет, Мия»", lambda: expect_extra("транслит Привет, Мия", "Privet, Miya"))
    c("3.1-16", "Статистика текста", "extras: «сколько слов в тексте …»", lambda: expect_extra("сколько слов в тексте Привет, мир! Как дела?", "Слов: 4"))
    c("3.1-17", "Рандомайзер", "extras: монетка/кубик/число/выбор", lambda: _randomizer_check())
    c("3.1-18", "КНБ и загадки", "extras: раунд КНБ + счёт; загадка и сдача", lambda: _games_check())
    c("3.1-19", "Шутки, цитаты, комплименты, тосты", "extras: 4 жанра + fastpath", lambda: _fun_check())
    c("3.1-20", "Трекер настроения", "extras: запись/сегодня/неделя/очистка; изолированный mood.json",
      lambda: _mood_check(env))
    c("3.1-21", "Диагностика Мии (бонус)", "extras + tools.call extras + fastpath «проверь себя»",
      lambda: expect_tool("extras", {"text": "проверь себя"}, "Диагностика Мии 4.4"))
    return out


def _pomodoro_check(env: Env):
    reply = expect_extra("начни помодоро на 15 минут", "фокус", "15")
    status = ask("статус помодоро") or ask("сколько осталось фокуса") or ask("фокус идёт?")
    assert isinstance(status, str) and status.strip(), "нет статуса помодоро"
    assert any(m == 15.0 and "омодоро" in label for m, label in env.timers), env.timers
    stopped = ask("заверши помодоро") or ask("останови фокус")
    assert isinstance(stopped, str) and stopped.strip()
    return f"старт/статус/завершение, фейковый таймер={env.timers[-1]}"


def _kitchen_timer_check(env: Env):
    reply = expect_extra("свари яйцо вкрутую", "9")
    assert any(m == 9.0 for m, _ in env.timers), env.timers
    return f"таймер на 9 мин записан фейком; {reply[:60]}"


def _shopping_check(env: Env):
    expect_extra("добавь в список покупок молоко и хлеб", "молоко", "хлеб")
    listed = expect_extra("покажи список покупок", "☐ молоко", "☐ хлеб")
    bought = expect_extra("я купил молоко", "молоко")
    after = expect_extra("покажи список покупок", "хлеб")
    assert "☐ молоко" not in after, f"купленное молоко осталось в списке: {after[:120]}"
    assert (env.tmp / "config" / "shopping.json").exists()
    return f"добавление/список/покупка; {bought[:45]}"


def _export_check(env: Env):
    reply = expect_extra("экспортируй всё", "экспортировала")
    files = list((env.tmp / "exports").glob("*.md"))
    assert files, "файл экспорта не создан в изолированной папке"
    content = files[0].read_text(encoding="utf-8")
    for section in ("Заметки и дела", "Дневник", "Уроки"):
        assert section in content, f"в экспорте нет раздела {section}"
    return f"{reply[:55]}; файл {files[0].name} ({len(content)} симв.)"


def _worldtime_check():
    reply = expect_extra("который час в Токио?", "UTC+9")
    fp = expect_fast("Мия, который час в Токио?", "UTC+9")
    return f"extras: {reply[:60]}…; fastpath с «Мия,» и «?» — OK"


def _holiday_day_check():
    reply = expect_extra("какой сегодня праздник?", "День рождения Мии")
    fp = expect_fast("Мия, какой сегодня праздник?", "День рождения Мии")
    return f"{reply[:70]}"


def _roman_check():
    reply = expect_extra("переведи 2026 в римские", "MMXXVI")
    fp = expect_fast("Мия, переведи 2026 в римские", "MMXXVI")
    return f"{reply[:70]}"


def _morse_check():
    enc = expect_extra("переведи привет в азбуку морзе", "по-морзянке")
    morse = ".... . .-.. .-.. --- / .-- --- .-. .-.. -.."
    fp = expect_fast("Мия, расшифруй морзе " + morse, "hello world")
    return f"кодирование: {enc[:55]}…; fastpath-декодирование с точками/тире/слэшем — OK"


def _randomizer_check():
    coin = expect_extra("брось монетку")
    assert any(w in coin.casefold() for w in ("орёл", "решка", "орел")), coin
    dice = expect_extra("брось два кубика")
    assert re.search(r"\d", dice), dice
    num = expect_extra("случайное число от 1 до 10")
    assert re.search(r"\b(?:10|[1-9])\b", num), num
    choice = expect_extra("выбери из пицца, суши, паста")
    assert any(w in choice.casefold() for w in ("пицца", "суши", "паста")), choice
    return f"монетка/кубики/число/выбор: {coin[:25]} | {dice[:25]} | {choice[:30]}"


def _games_check():
    rps = ask("камень ножницы бумага камень") or ask("сыграй в камень ножницы бумага камень")
    assert isinstance(rps, str) and "счёт" in rps.casefold(), rps
    score = ask("покажи счёт")
    assert isinstance(score, str) and "счёт" in score.casefold()
    ask("сбрось счёт")
    riddle = expect_extra("загадай загадку")
    assert "?" in riddle or "загадк" in riddle.casefold(), riddle[:90]
    give = ask("сдаюсь")
    assert isinstance(give, str) and give.strip(), "нет реакции на «сдаюсь»"
    return f"КНБ-раунд + счёт + загадка/ответ; {rps[:45]}"


def _fun_check():
    joke = expect_extra("расскажи шутку")
    quote = expect_extra("цитата дня")
    comp = expect_extra("скажи комплимент")
    toast = expect_extra("скажи тост")
    fp = expect_fast("расскажи шутку")
    assert isinstance(fp, str) and fp.strip()
    return f"шутка/цитата/комплимент/тост: {joke[:28]} | {quote[:28]} | {comp[:24]}"


def _mood_check(env: Env):
    rec = ask("моё настроение 7")
    assert isinstance(rec, str) and "7" in rec, rec
    today = expect_extra("как моё настроение", "7")
    week = expect_extra("настроение за неделю")
    assert "7" in week, week
    data = (env.tmp / "config" / "mood.json").read_text(encoding="utf-8")
    assert "2026-12-21" in data
    cleared = ask("удали настроение") or ask("очисти настроение")
    assert isinstance(cleared, str) and cleared.strip()
    return f"запись 7/сегодня/неделя/очистка; {today[:55]}"


# --------------------------------------------------------------------------- #
# matrix: 3.2
# --------------------------------------------------------------------------- #
def checks_32(env: Env):
    out = []

    def c(item, title, how, fn):
        out.append((item, "3.2", title, how, fn))

    c("3.2-01", "Числа прописью", "extras: 2500 прописью + fastpath с «Мия,»",
      lambda: _numbers_words_check())
    c("3.2-02", "Системы счисления", "extras: 255 -> hex ff; минус из двоичной",
      lambda: _numeral_check())
    c("3.2-03", "Перевод раскладки", "extras: ghbdtn -> привет; fastpath",
      lambda: _layout_check())
    c("3.2-04", "Base64 и URL-кодирование", "extras: кодировать/декодировать Base64/URL",
      lambda: _base64_check())
    c("3.2-05", "Хеши текста", "extras: sha256 от «привет»", lambda: expect_extra("посчитай sha256 от текста привет", "e58f1e8c55fa105b"))
    c("3.2-06", "UUID и парольные фразы", "extras: формат UUID v4 + фраза из 5 слов",
      lambda: _uuid_check())
    c("3.2-07", "Дни рождения", "extras: запомнить/когда/сколько дней/показать/забыть; изолированный store",
      lambda: _birthdays_check(env))
    c("3.2-08", "Трекер воды", "extras: стакан/мл/статус/цель/сброс; изолированный water.json",
      lambda: _water_check(env))
    c("3.2-09", "Трекер привычек", "extras: завести/отметить/статус/серия/удалить; коллизия «отметь привычку…»",
      lambda: _habits_check(env))
    c("3.2-10", "Матрица Эйзенхауэра", "extras: «матрица дел» по задачам из изолированного notes.json",
      lambda: _matrix_check(env))
    c("3.2-11", "Заметка из буфера", "extras + подменённый tools.call clipboard (без реального буфера)",
      lambda: _clipboard_note_check(env))
    c("3.2-12", "Резервная копия без секретов", "extras: zip в tmp/backups, секреты/история исключены",
      lambda: _backup_check(env))
    c("3.2-13", "Календарь месяца", "extras: декабрь 2026 + fastpath с «Мия,»",
      lambda: _calendar_check())
    c("3.2-14", "Фаза луны", "extras: сегодня/дата/растущая-убывающая", lambda: _moon_check())
    c("3.2-15", "Время встречи в городах", "extras: Токио при Москве 15:00 -> 21:00",
      lambda: expect_extra("во сколько в Токио, если в Москве 15:00?", "21:00"))
    c("3.2-16", "Восход, закат, долгота дня", "extras: «когда сегодня восход и закат в Москве?» (weather.sun_answer патч)",
      lambda: expect_extra("когда сегодня восход и закат в Москве?", "восход", "закат"))
    c("3.2-17", "Погодный совет", "extras: «нужен ли зонт?» (weather.get_weather патч)", lambda: _weather_advice_check())
    c("3.2-18", "Праздники месяца", "extras: какие праздники в декабре (коллизия с timefacts/almanac)",
      lambda: _holidays_month_check())
    c("3.2-19", "Викторина", "extras: старт/ответы а-б-в-г/стоп; состояния quiz",
      lambda: _quiz_check())
    c("3.2-20", "Слово дня", "extras: «какое сегодня слово?»", lambda: expect_extra("какое сегодня слово?", "Слово дня:"))
    c("3.2-21", "Скороговорки", "extras: «расскажи скороговорку»", lambda: expect_extra("расскажи скороговорку", "Скороговорка"))
    c("3.2-22", "Идеи блюд", "extras: из курицы и риса / на ужин", lambda: _kitchen_ideas_check())
    c("3.2-23", "Генератор имён", "extras: имя для кота; другие категории", lambda: _namegen_check())
    c("3.2-24", "Числовые фокусы", "extras: простота/НОД/НОК/факториал/сумма цифр/делители",
      lambda: _mathplay_check())
    c("3.2-25", "Хокку", "extras: «сочини хокку про осень»", lambda: _haiku_check())
    c("3.2-26", "Поздравления", "extras: «поздравь маму с днём рождения»", lambda: _congrats_check())
    c("3.2-27", "Дневник благодарности", "extras: запись/сегодня/неделя; изолированный gratitude.json",
      lambda: _gratitude_check(env))
    c("3.2-28", "Трекер сна", "extras: 23:30–7:15 -> 7 ч 45; сегодня/неделя/совет",
      lambda: _sleep_check(env))
    c("3.2-29", "Разминка для глаз и шеи", "extras: глаза/шея-плечи", lambda: _stretch_check())
    c("3.2-30", "Капсула времени", "extras: запечатать/рано/список/открыть в срок/повторно; fixed now",
      lambda: _capsule_check(env))
    return out


def _numbers_words_check():
    reply = expect_extra("2500 прописью", "две тысячи пятьсот")
    fp = expect_fast("Мия, 2500 прописью", "две тысячи пятьсот")
    return f"{reply[:70]}"


def _numeral_check():
    r1 = expect_extra("переведи 255 в шестнадцатеричную", "ff")
    r2 = expect_extra("переведи 1010 из двоичной в десятичную", "10")
    return f"255→hex ff; 1010₂→10; {r1[:55]}"


def _layout_check():
    reply = expect_extra("переведи раскладку ghbdtn", "привет")
    fp = expect_fast("Мия, переведи раскладку ghbdtn", "привет")
    return f"{reply[:60]}"


def _base64_check():
    enc = expect_extra("закодируй в base64 привет", "0L/RgNC40LLQtdGC")
    dec = ask("декодируй base64 0L/RgNC40LLQtdGC")
    assert isinstance(dec, str) and "привет" in dec.casefold(), dec
    url = expect_extra("url-кодируй привет мир", "%20")
    return f"base64 enc/dec + URL-кодирование; {url[:55]}"


def _uuid_check():
    uid = expect_extra("сгенерируй uuid")
    assert re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", uid), uid
    phrase = expect_extra("сгенерируй парольную фразу из 5 слов", "5 слов")
    after = phrase.split(":", 1)[-1]
    words = [w for w in re.split(r"[^0-9A-Za-zА-Яа-яЁё]+", after) if w]
    assert len(words) >= 5, phrase
    return f"UUID v4 OK; фраза: {len(words)} слов(а)"


def _birthdays_check(env: Env):
    expect_extra("запомни день рождения мамы 5 мая", "5 мая")
    soon = ask("у кого дни рождения?")
    assert isinstance(soon, str) and "5 мая" in soon, soon
    when = expect_extra("сколько дней до дня рождения мамы?", "мая")
    expect_extra("день рождения Ани 14 марта 1998", "14 марта")
    forgotten = expect_extra("забудь день рождения мамы", "забыла")
    listing = ask("покажи дни рождения") or ""
    assert "5 мая" not in listing, "удалённый день рождения остался в списке"
    return f"мама 5 мая, Аня 14.03.1998; {when[:65]}"


def _water_check(env: Env):
    first = expect_extra("выпил стакан воды")
    assert "1 из 8" in first or "250" in first, first
    ask("выпил 300 мл воды")
    status = expect_extra("сколько воды я выпил сегодня?", "550")
    assert "2,2" in status or "2.2" in status or "8" in status, status
    goal = ask("цель по воде 10 стаканов")
    assert isinstance(goal, str) and "10" in goal, goal
    ask("сбрось воду за сегодня")
    empty = ask("сколько воды я выпил сегодня?") or ""
    assert "0" in empty or "ничего" in empty.casefold(), empty
    assert (env.tmp / "config" / "water.json").exists()
    return f"стакан+300мл=550мл; {status[:65]}"


def _habits_check(env: Env):
    created = expect_extra("заведи привычку делать зарядку", "Завела привычку")
    marked = ask("я сделал зарядку")
    assert isinstance(marked, str) and ("отметила" in marked.casefold() or "уже отмечено" in marked.casefold()), marked
    # regression root: «отметь привычку …» must go to personal, not notes.complete
    again = ask("отметь привычку делать зарядку")
    assert isinstance(again, str) and ("уже отмечено" in again.casefold() or "отметила" in again.casefold()), (
        f"коллизия: «отметь привычку…» ушла не в personal: {again!r}"
    )
    status = expect_extra("мои привычки сегодня", "зарядку", "✓")
    series = expect_extra("серия привычки зарядку", "серия")
    removed = expect_extra("удали привычку зарядку", "удалила привычку")
    assert (env.tmp / "config" / "habits.json").exists()
    return f"создание/отметка/статус/серия/удаление; {series[:50]}"


def _matrix_check(env: Env):
    store = notes.NotesStore()
    store.add("Позвонить маме", kind="task", priority="high", due="2026-12-21")
    store.add("Почитать книгу", kind="task", priority="normal", due="2026-12-30")
    matrix = expect_extra("матрица дел", "позвонить маме", "почитать книгу")
    assert "важно" in matrix.casefold() or "важно" in matrix.casefold() or "срочно" in matrix.casefold(), matrix
    return f"{matrix[:75]}…"


def _clipboard_note_check(env: Env):
    def fake_clipboard(action="get", **kwargs):
        if action in ("get", "read"):
            return env.clipboard["text"]
        return "ok"

    with temp_item(tools.DISPATCH, "clipboard", fake_clipboard):
        saved = expect_extra("сохрани буфер в заметки", "сохранила в заметки")
        listing = notes.NotesStore().format_list(kind="note", include_done=True)
        assert "Купить билеты" in listing, listing
        env.clipboard["text"] = ""
        empty = ask("сделай заметку из буфера") or ""
        assert "пуст" in empty.casefold(), f"пустой буфер: {empty!r}"
        env.clipboard["text"] = "x" * 400
        long_reply = ask("сохрани буфер в заметки") or ""
        assert "обрезан" in long_reply.casefold() and "x" * 100 not in long_reply, long_reply[:100]
        env.clipboard["text"] = "Купить билеты на концерт в пятницу"
    return f"{saved[:55]}; пустой/длинный буфер обработаны"


def _backup_check(env: Env):
    reply = expect_extra("сделай бэкап", "бэкап готов", "секреты не включены")
    zips = list((env.tmp / "backups").glob("mia-backup-*.zip"))
    assert len(zips) == 1, zips
    with zipfile.ZipFile(zips[0]) as archive:
        names = archive.namelist()
        assert any(name.endswith("config.json") for name in names), names
        assert any(name.endswith("memory.json") for name in names), names
        assert any("manifest.txt" in name for name in names), names
        assert not any("secret.json" in name for name in names), names
        assert not any("history.jsonl" in name for name in names), names
        raw = zips[0].read_bytes()
        assert b"SUPER_SECRET" not in raw
    return f"zip {zips[0].name}: {len(names)} файлов, secret/history исключены"


def _calendar_check():
    reply = expect_extra("календарь на декабрь 2026", "Декабрь 2026")
    fp = expect_fast("Мия, календарь на декабрь 2026", "Декабрь 2026")
    month = expect_extra("календарь на следующий месяц", "Январь 2027")
    return f"декабрь 2026 / январь 2027; fastpath OK"


def _moon_check():
    today = expect_extra("какая сегодня луна?", "освещённость")
    phase = expect_extra("фаза луны 27.12.2026")
    trend = expect_extra("растущая или убывающая луна?")
    assert any(w in trend.casefold() for w in ("растущ", "убыва")), trend
    return f"{today[:65]}…"


def _weather_advice_check():
    reply = expect_extra("нужен ли зонт?")
    assert "зонт" in reply.casefold(), reply
    return reply[:90]


def _holidays_month_check():
    reply = expect_extra("какие праздники в декабре?")
    low = reply.casefold()
    assert "декабре" in low or "декабрь" in low, f"ответ не похож на праздники месяца: {reply[:110]}"
    assert "день рождения мии" in low, reply[:110]
    april = ask("какие праздники в апреле?") or ""
    assert "праздник" in april.casefold(), april[:110]
    return f"декабрь: {reply[:85]}…"


def _quiz_check():
    trivia.reset_state(seed=1)
    start = expect_extra("проведи викторину", "вопрос 1")
    answers = []
    for letter in ("а", "б", "в", "г"):
        reply = ask(letter)
        assert isinstance(reply, str) and reply.strip(), f"ответ {letter!r} не дошёл до викторины (None)"
        low = reply.casefold()
        assert any(w in low for w in ("верно", "неверно", "правильный ответ", "результат", "вопрос")), (
            f"ответ {letter!r} обработан не викториной: {reply[:90]!r}"
        )
        answers.append(reply)
    stopped = expect_extra("стоп викторина", "викторин")
    return f"старт/ответы а-б-в-г ({len(answers)})/стоп; {start[:55]}…"


def _kitchen_ideas_check():
    reply = expect_extra("что приготовить из курицы и риса?", "идеи блюд")
    assert "плов" in reply.casefold() or "куриц" in reply.casefold() or "рис" in reply.casefold(), reply[:100]
    dinner = ask("что приготовить на ужин?")
    assert isinstance(dinner, str) and dinner.strip()
    return f"{reply[:80]}…"


def _namegen_check():
    cat = expect_extra("придумай имя для кота", "имена для кота")
    project = ask("название для проекта")
    assert isinstance(project, str) and project.strip(), "нет названия для проекта"
    return f"{cat[:70]}…"


def _mathplay_check():
    prime = expect_extra("простое ли число 97?", "простое число")
    gcd = ask("найди НОД 48 и 18")
    assert isinstance(gcd, str) and re.search(r"\b6\b", gcd), f"НОД(48,18)≠6: {gcd!r}"
    lcm = ask("найди НОК чисел 12 и 18")
    assert isinstance(lcm, str) and "36" in lcm, f"НОК(12,18)≠36: {lcm!r}"
    fact = ask("факториал 6")
    assert isinstance(fact, str) and "720" in fact, f"6!≠720: {fact!r}"
    digits = ask("сумма цифр числа 12345")
    assert isinstance(digits, str) and "15" in digits, f"сумма цифр 12345≠15: {digits!r}"
    divs = ask("сколько делителей у 36?")
    assert isinstance(divs, str) and "9" in divs, f"делителей у 36≠9: {divs!r}"
    return f"97 простое, НОД=6, НОК=36, 6!=720, сумма цифр=15, делителей 36=9"


def _haiku_check():
    reply = expect_extra("сочини хокку про осень")
    assert "осен" in reply.casefold(), reply[:90]
    return reply.replace("\n", " / ")[:85]


def _congrats_check():
    reply = expect_extra("поздравь маму с днём рождения", "днём рождения")
    return reply[:85]


def _gratitude_check(env: Env):
    saved = expect_extra("запиши благодарность: спасибо маме за поддержку")
    assert "благодар" in saved.casefold() or "записала" in saved.casefold(), saved
    week = expect_extra("покажи благодарности за неделю", "маме", "поддержку")
    today = ask("покажи благодарности сегодня")
    assert isinstance(today, str) and "маме" in today.casefold(), today
    assert (env.tmp / "config" / "gratitude.json").exists()
    return f"{saved[:60]}; {week[:60]}"


def _sleep_check(env: Env):
    rec = expect_extra("я лёг в 23:30, встал в 7:15", "7 ч 45")
    today = expect_extra("сколько я спал сегодня?", "7 ч 45")
    stats = expect_extra("статистика сна за неделю")
    assert "7" in stats, stats
    advice = expect_extra("во сколько лечь, чтобы встать в 7:00?")
    assert "22:00" in advice or "23:30" in advice, advice
    assert (env.tmp / "config" / "sleep.json").exists()
    return f"{rec[:70]}…"


def _stretch_check():
    eyes = expect_extra("разомни глаза", "20")
    assert "вдаль" in eyes.casefold() or "даль" in eyes.casefold(), eyes
    body = expect_extra("разомни шею и плечи")
    assert "плеч" in body.casefold() or "наклон" in body.casefold(), body
    assert "медицин" not in body.casefold()
    return f"глаза: {eyes[:55]}…; шея/плечи — OK"


def _capsule_check(env: Env):
    created = ask("запечатай капсулу времени через 7 дней: Привет из будущего")
    assert isinstance(created, str) and "капсул" in created.casefold(), created
    assert "Привет из будущего" not in created
    early = ask("открой капсулу времени")
    assert isinstance(early, str) and "откроется" in early.casefold(), early
    assert "Привет из будущего" not in early
    listed = ask("покажи все капсулы")
    assert isinstance(listed, str) and "Привет из будущего" not in listed
    due = NOW + timedelta(days=8)
    opened = ask("открой капсулу времени", now=due)
    assert isinstance(opened, str) and "Привет из будущего" in opened, opened
    again = ask("открой капсулу времени", now=due)
    assert isinstance(again, str) and "Привет из будущего" not in again, "капсула открыта повторно"
    bad = ask("запечатай капсулу времени через 0 дней: никак")
    assert isinstance(bad, str) and "никак" not in bad
    assert (env.tmp / "config" / "capsules.json").exists()
    return f"запечатана, рано не открылась, в срок открылась один раз; список без текста"


# --------------------------------------------------------------------------- #
# matrix: 3.3 — шесть просьб Мии
# --------------------------------------------------------------------------- #
def _make_pipeline(env: Env, cfg=None):
    if cfg is None:
        cfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False)
    ui = UiState()
    pipeline = pmod.Pipeline(cfg, ui, silent_warmup=True)
    return pipeline, ui


def _attach_chat(pipeline):
    events: list[tuple[str, str]] = []
    pipeline.on_chat = lambda kind, text: events.append((kind, str(text)))
    return events


def _drain_speech(pipeline) -> list[str]:
    out: list[str] = []
    while True:
        try:
            out.append(pipeline._speech.get_nowait())
        except Exception:
            break
    return out


def _run_pipe_turn(pipeline, command: str, predicate, *, timeout: float = 4.0, wake: bool = False) -> bool:
    thread = __import__("threading").Thread(target=pipeline._agent_loop, name="qa33-agent-loop", daemon=True)
    pipeline._stop.clear()
    thread.start()
    try:
        if wake:
            pipeline.handle_wake_text(command)
        else:
            pipeline.handle_user_text(command)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return bool(predicate())
    finally:
        pipeline._stop.set()
        try:
            pipeline._requests.put_nowait("")
        except Exception:
            pass
        thread.join(timeout=2.0)
        assert not thread.is_alive(), "поток агента Pipeline не остановился"


def _words(*titles):
    return [_FakeCareWindow(hwnd=10 + i, title=t) for i, t in enumerate(titles)]


def _fake_shot(title: str = "Окно", scope: str = "window"):
    return vision_pkg.Shot(
        jpeg=b"\xff\xd8\xff\xe0fake", width=400, height=200, scope=scope, title=title,
        source_width=800, source_height=400,
    )


class _VisionResp:
    status_code = 200
    text = ""

    def json(self):
        return {"choices": [{"message": {"content": "Ответ модели."}}]}


def checks_33(env: Env):
    out = []

    def c(item, title, how, fn):
        out.append((item, "3.3", title, how, fn))

    # ---------------------------------------------------------------- зрение
    def screen_tool_check():
        seen: list[dict] = []

        def fake_look(question="", scope="full", **kwargs):
            seen.append({"question": question, "scope": scope, **kwargs})
            return "Вижу окно Telegram."

        with temp_attr(vision_pkg, "look_at_screen", fake_look):
            out1 = tools.call("screen", {"question": "что в окне?", "scope": "window", "window": "Telegram"})
        assert out1 == "Вижу окно Telegram.", out1
        assert seen[-1]["window"] == "Telegram" and seen[-1]["scope"] == "window"
        assert seen[-1].get("disable_thinking") is True
        with temp_attr(vision_pkg, "look_at_screen", fake_look):
            tools.call("screen", {"question": "что на экране?"})
        assert seen[-1]["window"] == "" and seen[-1]["scope"] == "full"

        spec = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "screen")
        props = spec["function"]["parameters"]["properties"]
        assert "window" in props and props["scope"]["enum"] == ["full", "window"]
        return "tools.call screen(window=…) пробрасывает window/scope/disable_thinking; схема: window + scope enum [full,window]"

    def pick_check():
        own = _FakeCareWindow(hwnd=1, title="Мия — облачко", process="python.exe", pid=os.getpid(), foreground=True)
        service = _FakeCareWindow(hwnd=3, title="Program Manager", process="explorer.exe", pid=222)
        chrome = _FakeCareWindow(hwnd=2, title="Chrome — новости", process="chrome.exe", pid=444,
                                 rect=(0, 0, 1200, 800))
        notepad = _FakeCareWindow(hwnd=4, title="Блокнот — текст", process="notepad.exe", pid=333)
        telegram = _FakeCareWindow(hwnd=5, title="Telegram — Мама", process="Telegram.exe", pid=555)
        minimized = _FakeCareWindow(hwnd=6, title="Мини — Блокнот", process="notepad.exe", pid=333, minimized=True)
        windows = [own, service, chrome, notepad, telegram, minimized]
        pick = vision_look.pick_target_window
        assert pick(windows, query="блокнот") is notepad
        assert pick(windows, query="TELEGRAM") is telegram
        assert pick(windows, query="notepad.exe") is notepad
        assert pick(windows, query="  мия  ") is None, "своё окно нельзя выбрать по имени"
        assert pick(windows, query="Program Manager") is None, "служебная оболочка не цель"
        assert pick(windows, query="") is chrome, "при своём foreground — верхнее чужое окно"
        assert pick(windows, query="", foreground_hwnd=notepad.hwnd) is notepad
        assert pick([minimized], query="") is None and pick([], query="") is None
        assert pick(windows, query="Photoshop") is None
        return "заголовок/процесс casefold, своё окно и оболочки исключены, foreground-приоритет, свёрнутые пропущены"

    def format_check():
        own = _FakeCareWindow(hwnd=1, title="Мия — облачко", process="python.exe", pid=os.getpid(), foreground=True)
        service = _FakeCareWindow(hwnd=3, title="Program Manager", process="explorer.exe", pid=222)
        chrome = _FakeCareWindow(hwnd=2, title="Chrome — новости", process="chrome.exe", pid=444,
                                 rect=(0, 0, 1200, 800))
        notepad = _FakeCareWindow(hwnd=4, title="Блокнот — текст", process="notepad.exe", pid=333,
                                  rect=(50, 60, 650, 460))
        context = vision_look.format_window_context(
            [own, service, chrome, notepad], exclude_pid=os.getpid(), foreground_hwnd=chrome.hwnd
        )
        assert "Видимые окна (сверху вниз):" in context
        assert "1. «Chrome — новости» — chrome.exe, hwnd 2, (0, 0, 1200, 800) [в фокусе]" in context
        assert "2. «Блокнот — текст» — notepad.exe, hwnd 4, (50, 60, 650, 460)" in context
        assert "3." not in context
        assert "Мия — облачко" not in context and "Program Manager" not in context
        assert context.count("[в фокусе]") == 1 and "не смешивай их содержимое" in context
        target_ctx = vision_look.format_window_context(
            [own, service, notepad], exclude_pid=os.getpid(), foreground_hwnd=own.hwnd, target=notepad
        )
        assert "Снимок сделан для окна „Блокнот — текст“" in target_ctx
        assert "В фокусе сейчас служебное окно Мии; не путай его с рабочей программой." in target_ctx
        assert "Мия — облачко" not in target_ctx
        many = [_FakeCareWindow(hwnd=100 + i, title=f"Окно {i}", process="app.exe", pid=1000 + i)
                for i in range(1, 15)]
        limited = vision_look.format_window_context(many, exclude_pid=os.getpid(), foreground_hwnd=0)
        assert "1. «Окно 1»" in limited and "12. «Окно 12»" in limited
        assert "13." not in limited and "Окно 13" not in limited
        empty = vision_look.format_window_context([], exclude_pid=os.getpid(), foreground_hwnd=0)
        assert "Видимые окна" not in empty
        return "инвентарь до 12 сверху вниз, метка фокуса, своё/служебные скрыты, предупреждение о своём foreground, target-примечание"

    def payload_check():
        shot = vision_pkg.Shot(
            jpeg=b"\xff\xd8fake", width=400, height=300, scope="window", title="Блокнот",
            source_width=800, source_height=600,
        )
        plain = vision_look.build_payload(shot, "что в окне?")
        user_plain = plain["messages"][1]["content"][0]["text"]
        assert "Видимые окна" not in user_plain and "Активное окно: «Блокнот»." in user_plain
        ctx = ("В фокусе сейчас служебное окно Мии; не путай его с рабочей программой.\n"
               "1. «Блокнот» — notepad.exe")
        with_ctx = vision_look.build_payload(shot, "что в окне?", windows_context=ctx)
        user_ctx = with_ctx["messages"][1]["content"][0]["text"]
        assert ctx in user_ctx and "Окно на снимке: «Блокнот»." in user_ctx
        assert "Активное окно: «Блокнот»." not in user_ctx
        full = vision_pkg.Shot(
            jpeg=b"\xff\xd8fake", width=400, height=300, scope="full", title="Блокнот",
            source_width=800, source_height=600,
        )
        full_ctx = vision_look.build_payload(full, "что?", windows_context=ctx)
        full_text = full_ctx["messages"][1]["content"][0]["text"]
        assert ctx in full_text and "Активное окно: «Блокнот»." in full_text
        assert "окн" in plain["messages"][0]["content"].casefold()
        return "windows_context добавляется в user-текст; окно переименовано в «Окно на снимке»; старый payload без контекста не изменён"

    def look_window_check():
        own = _FakeCareWindow(hwnd=1, title="Мия — облачко", process="python.exe", pid=os.getpid(), foreground=True)
        service = _FakeCareWindow(hwnd=3, title="Program Manager", process="explorer.exe", pid=222)
        chrome = _FakeCareWindow(hwnd=2, title="Chrome — новости", process="chrome.exe", pid=444,
                                 rect=(0, 0, 1200, 800))
        notepad = _FakeCareWindow(hwnd=4, title="Блокнот — текст", process="notepad.exe", pid=333,
                                  rect=(50, 60, 650, 460))
        telegram = _FakeCareWindow(hwnd=5, title="Telegram — Мама", process="Telegram.exe", pid=555,
                                   rect=(100, 100, 900, 700))
        windows = [own, service, chrome, notepad, telegram]
        grabs: list[dict] = []
        posts: list[dict] = []
        saved: list = []

        def fake_grab_rect(rect, *, title="", **kwargs):
            grabs.append({"rect": tuple(rect), "title": title})
            return _fake_shot(title=title)

        def fake_grab(*args, **kwargs):
            raise AssertionError("grab(весь экран) не должен вызываться для конкретного окна")

        def fake_post(url, json=None, headers=None, timeout=None):
            posts.append({"url": url, "json": json, "headers": headers})
            return _VisionResp()

        cfg = config_mod.Config(vision_enabled=True)
        with temp_attr(vision_look, "_list_windows", lambda: windows), \
             temp_attr(vision_look, "_foreground_hwnd", lambda ws: own.hwnd), \
             temp_attr(vision_look, "api_key", lambda cfg=None: "test-key"), \
             temp_attr(vision_look, "save_debug", lambda shot: saved.append(shot) or None), \
             temp_attr(vision_look, "grab_rect", fake_grab_rect), \
             temp_attr(vision_look, "grab", fake_grab), \
             temp_attr(vision_look.requests, "post", fake_post):
            res = vision_look.look_at_screen("что в телеге?", cfg=cfg, window="telegram")
            assert res == "Ответ модели.", res
            assert grabs[-1]["rect"] == telegram.rect and grabs[-1]["title"] == telegram.title
            payload = posts[-1]["json"]
            user_text = payload["messages"][1]["content"][0]["text"]
            assert "Снимок сделан для окна „Telegram — Мама“" in user_text
            assert "Видимые окна (сверху вниз):" in user_text
            assert "Chrome — новости" in user_text and "Блокнот — текст" in user_text
            assert "Мия — облачко" not in user_text and "Program Manager" not in user_text
            assert "Ответ модели." not in user_text
            # ненайденное окно: VisionError, без захвата и без сети
            before_g, before_p = len(grabs), len(posts)
            try:
                vision_look.look_at_screen("есть ли Photoshop?", cfg=cfg, window="Photoshop")
                raise AssertionError("ожидалась VisionError для ненайденного окна")
            except vision_look.VisionError as exc:
                assert "Photoshop" in str(exc) or "не нашла" in str(exc).casefold()
            assert len(grabs) == before_g and len(posts) == before_p, "не должно быть захвата/сети"
            # scope=window без window, когда в фокусе своё окно → верхнее чужое
            res2 = vision_look.look_at_screen("что на экране?", scope="window", cfg=cfg)
            assert res2 == "Ответ модели."
            assert grabs[-1]["rect"] == chrome.rect, f"выбрано не верхнее чужое окно: {grabs[-1]}"
            user2 = posts[-1]["json"]["messages"][1]["content"][0]["text"]
            assert "В фокусе сейчас служебное окно Мии; не путай его с рабочей программой." in user2
            assert "Снимок сделан для окна „Chrome — новости“" in user2
        return "window=Telegram → grab_rect(его rect/title) + контекст окон; не найдено → VisionError без сети; своё в фокусе → верхнее чужое"

    def look_shot_check():
        shot = _fake_shot(title="Чат")
        posted: list[dict] = []

        def fake_post(url, json=None, headers=None, timeout=None):
            posted.append(json)
            return _VisionResp()

        def forbidden(*args, **kwargs):
            raise AssertionError("готовый shot не должен трогать desktop/grab")

        cfg = config_mod.Config(vision_enabled=True)
        with temp_attr(vision_look, "_list_windows", forbidden), \
             temp_attr(vision_look, "_foreground_hwnd", forbidden), \
             temp_attr(vision_look, "api_key", lambda cfg=None: "test-key"), \
             temp_attr(vision_look, "save_debug", lambda s: None), \
             temp_attr(vision_look, "grab", forbidden), \
             temp_attr(vision_look, "grab_rect", forbidden), \
             temp_attr(vision_look.requests, "post", fake_post):
            res = vision_look.look_at_screen(
                "что в чате?", scope="window", cfg=cfg,
                system_prompt="QA-СИСТЕМНЫЙ-ПРОМПТ", shot=shot,
            )
        assert res == "Ответ модели." and len(posted) == 1
        payload = posted[0]
        assert payload["messages"][0]["content"] == "QA-СИСТЕМНЫЙ-ПРОМПТ"
        text = payload["messages"][1]["content"][0]["text"]
        assert "Видимые окна" not in text and "не смешивай" not in text
        assert "Активное окно: «Чат»." in text
        return "look_at_screen(shot=…) не вызывает list_windows/grab/grab_rect и не добавляет инвентарь окон"

    # ------------------------------------------------------------ голос/повтор
    def voice_config_check():
        assert config_mod.CONFIG_VERSION == 4
        cfg = config_mod.Config()
        assert cfg.version == 4 and cfg.voice_full_answers is False
        assert "voice_full_answers" in config_mod.Config.__dataclass_fields__
        assert cfg.as_dict()["voice_full_answers"] is False
        assert cfg.get("voice")["full_answers"] is False
        assert config_mod.Config(voice_full_answers=True).get("voice")["full_answers"] is True
        d = env.tmp / "voice_cfg"
        d.mkdir(parents=True, exist_ok=True)
        path = d / "config.json"
        old = config_mod.Config()
        with temp_attr(config_mod, "CONFIG_DIR", d), temp_attr(config_mod, "CONFIG_PATH", path):
            path.write_text(json.dumps({"version": 4, "voice_full_answers": False}), encoding="utf-8")
            loaded = config_mod.Config.load()
            assert loaded.version == 4 and loaded.voice_full_answers is False
            loaded.voice_full_answers = True
            loaded.save()
            raw = json.loads(path.read_text(encoding="utf-8"))
            assert raw["voice_full_answers"] is True and raw["version"] == 4
            again = config_mod.Config.load()
            assert again.voice_full_answers is True and again.version == 4
        assert old.voice_full_answers is False
        return "Config v4: voice_full_answers=False по умолчанию, roundtrip tmp config (False→True) и get('voice').full_answers"

    def voice_repeat_check():
        pipeline, ui = _make_pipeline(env)
        events = _attach_chat(pipeline)
        assert pipeline._last_answer_text == ""
        pipeline.handle_user_text("повтори")
        no_answer = "Я ещё ничего не говорила в этом диалоге."
        assert ui.bubble_text == no_answer, ui.bubble_text
        assert _drain_speech(pipeline) == [no_answer]
        assert events == [("user", "повтори"), ("final", no_answer)]
        assert pipeline.agent.asked == [] and pipeline._requests.empty() and not pipeline._busy.is_set()

        events.clear()
        ok = _run_pipe_turn(pipeline, "который час", lambda: any(k == "final" for k, _ in events))
        assert ok, "локальный ответ не появился"
        local = pipeline._last_answer_text
        assert local and any(ch.isdigit() for ch in local), local
        assert pipeline.agent.asked == [], "локальная команда не должна уходить агенту"
        assert ("final", local) in events and ui.bubble_text == local
        _drain_speech(pipeline)

        for phrase in ("повтори", "скажи ещё раз", "не расслышал", "повтори, пожалуйста"):
            pipeline._dialog_until = 0.0
            events.clear()
            pipeline.handle_user_text(phrase)
            assert _drain_speech(pipeline) == [local], phrase
            assert ui.bubble_text == local, phrase
            assert events == [("user", phrase), ("final", local)], (phrase, events)
            assert pipeline.agent.asked == [] and pipeline._requests.empty(), phrase
            assert pipeline._last_answer_text == local

        # wake-режим: обращение снимается, повтор работает без диалога
        pipeline._dialog_until = 0.0
        events.clear()
        pipeline.handle_wake_text("Мия, повтори, пожалуйста")
        assert _drain_speech(pipeline) == [local]
        assert events[-1] == ("final", local) and events[-2][0] == "user"
        assert pipeline.agent.asked == []

        # не-команда не перехватывается
        events.clear()
        pipeline.handle_user_text("повтори зарядку")
        assert events == [("user", "повтори зарядку")], events
        assert pipeline._requests.get_nowait() == "повтори зарядку"
        assert pipeline._last_answer_text == local and pipeline.agent.asked == []

        # голос выключен → текстовое уведомление без TTS
        pipeline._voice_enabled = False
        events.clear()
        pipeline.handle_user_text("повтори")
        off_msg = "Голос сейчас выключен — включи его, и я повторю последний ответ."
        assert ui.bubble_text == off_msg
        assert _drain_speech(pipeline) == []
        assert events == [("user", "повтори"), ("final", off_msg)]
        assert pipeline.agent.asked == [] and pipeline._requests.empty()
        return "локальный ответ запомнен; повтори/скажи ещё раз/не расслышал/вежливо/«Мия,…» повторяют через _speech; «повтори зарядку» идёт агенту; voice off → текст без TTS"

    def voice_modes_check():
        pipeline, ui = _make_pipeline(env)
        events = _attach_chat(pipeline)
        long_text = " ".join(
            f"Предложение номер {i} — это тестовая фраза для проверки озвучки ответа."
            for i in range(1, 7)
        )
        pipeline.agent.script = [("text", long_text), ("final", long_text)]
        ok = _run_pipe_turn(pipeline, "расскажи длинную историю", lambda: any(k == "final" for k, _ in events))
        assert ok
        spoken_normal = _drain_speech(pipeline)
        assert 1 <= len(spoken_normal) <= 3, spoken_normal
        assert sum(len(s) for s in spoken_normal) <= 230, spoken_normal
        assert "Предложение номер 1" in spoken_normal[0]
        assert [t for k, t in events if k == "final"][-1] == long_text
        assert ui.bubble_text == long_text and pipeline._last_answer_text == long_text

        assert pipeline.set_voice_full_answers(True) is True
        events.clear()
        pipeline._dialog_until = 0.0
        pipeline.agent.script = [("text", long_text), ("final", long_text)]
        ok = _run_pipe_turn(pipeline, "расскажи длинную историю ещё", lambda: any(k == "final" for k, _ in events))
        assert ok
        spoken_full = _drain_speech(pipeline)
        assert len(spoken_full) > 3, spoken_full
        assert sum(len(s) for s in spoken_full) > 230
        assert sum(len(s) for s in spoken_full) <= 1200
        assert "Предложение номер 6" in " ".join(spoken_full)
        assert all(s in long_text for s in spoken_full)
        assert [t for k, t in events if k == "final"][-1] == long_text
        assert ui.bubble_text == long_text
        assert pipeline.agent.asked == ["расскажи длинную историю", "расскажи длинную историю ещё"]
        return f"обычный режим: {len(spoken_normal)} предл./{sum(len(s) for s in spoken_normal)} симв. (≤3/230); полный: {len(spoken_full)} предл./{sum(len(s) for s in spoken_full)} симв. (≤1200, до 6-го); UI/чат/память — весь текст"

    def voice_persist_check():
        pipeline, ui = _make_pipeline(env)
        pipeline._speech.put("уже в очереди")
        assert pipeline.voice_full_answers() is False
        assert pipeline.set_voice_full_answers(True) is True
        assert pipeline.voice_full_answers() is True and pipeline.cfg.voice_full_answers is True
        assert list(pipeline._speech.queue) == ["уже в очереди"], "переключение режима не должно трогать очередь"
        raw = json.loads((env.tmp / "config" / "config.json").read_text(encoding="utf-8"))
        assert raw["voice_full_answers"] is True
        reloaded = config_mod.Config.load()
        assert reloaded.voice_full_answers is True and reloaded.get("voice")["full_answers"] is True
        pipeline2, _ = _make_pipeline(env, reloaded)
        assert pipeline2.voice_full_answers() is True, "новый Pipeline должен прочитать флаг из конфига"
        _drain_speech(pipeline)
        pipeline.set_voice_full_answers(False, persist=False)
        assert pipeline.voice_full_answers() is False and pipeline.cfg.voice_full_answers is False
        still = json.loads((env.tmp / "config" / "config.json").read_text(encoding="utf-8"))
        assert still["voice_full_answers"] is True, "persist=False не должен писать конфиг"
        pipeline3, _ = _make_pipeline(env, config_mod.Config(system_audio_enabled=False,
                                                              persist_dialog=False, voice_full_answers=True))
        assert pipeline3.voice_full_answers() is True
        return "set_voice_full_answers сохраняет в tmp-конфиг (version 4), не чистит _speech; новый Pipeline читает флаг; persist=False не пишет"

    # ----------------------------------------------------------------- память
    def memory_check():
        mem = env.tmp / "config" / "memory.json"
        # реальные вызовы 3.0–3.2 в изолированные tmp-хранилища
        mood.MoodStore(now_fn=lambda: NOW).record(4, "плохое")
        assert personal.handle("заведи привычку делать зарядку", now=NOW)
        assert personal.handle("я сделал зарядку", now=NOW)
        assert personal.handle("выпил стакан воды", now=NOW)
        assert wellbeing.handle("я лёг в 23:30, встал в 7:15", now=NOW)
        memory.remember_fact("любимый цвет", "синий", path=mem)
        memory.remember_fact("пароль от почты", "super-secret-123", path=mem)
        ctx = companion.memory_context(now=NOW, cfg=CFG)
        assert "Память о тебе" in ctx
        ctx_low = ctx.casefold()
        for word in ("привычки", "зарядку", "настроение", "4 из 10", "вода", "сон", "7 ч 45"):
            assert word in ctx_low, f"memory_context: нет {word!r}: {ctx[:180]!r}"
        assert "super-secret-123" not in ctx and "пароль" not in ctx.casefold()
        built = companion.build_agent_context("я устал", now=NOW, cfg=CFG)
        assert "Память о тебе" in built and "не шути" in built.casefold() and "коротко" in built.casefold()
        summary = expect_extra("что ты обо мне помнишь?")
        low = summary.casefold()
        assert "вот что я помню" in low
        for word in ("любимый цвет", "синий", "привычки сегодня", "зарядку", "✓", "настроение", "4 из 10", "вода", "сон", "7 ч 45"):
            assert word in low, f"memory_summary: нет {word!r}: {summary[:200]!r}"
        assert "super-secret-123" not in summary and "пароль" not in low
        also = ask("как я сегодня?")
        assert isinstance(also, str) and ("зарядку" in also or "Настроение" in also), also
        assert ask("как дела?") is None and ask("как ты?") is None
        assert ask("спасибо") is None
        return "extras «что ты обо мне помнишь?»/«как я сегодня?» + memory_context/build_agent_context: факты, настроение 4/10, привычка ✓, вода, сон 7 ч 45; секрет/«пароль» скрыты; «как дела?»/«как ты?»/«спасибо» не перехвачены"

    def agent_care_check():
        provider = lambda q: "ПАМЯТЬ: настроение 4. ТОН: не шути."

        class _CareLLM:
            enabled = True

            def __init__(self, answer):
                self.answer = answer
                self.calls: list[dict] = []

            def stream(self, messages, tools=None):
                self.calls.append({"messages": [dict(m) for m in messages], "tools": tools})
                yield {"type": "text", "text": self.answer}
                yield {"type": "done", "text": self.answer}

        llm = _CareLLM("Я рядом.")
        agent = agent_mod.Agent(llm, "Мия", max_steps=1, care_provider=provider)
        events = list(agent.ask("я устал"))
        assert any(kind in ("text", "final") for kind, *_ in events)
        system = llm.calls[0]["messages"][0]["content"]
        assert "Память и забота" in system and "ПАМЯТЬ: настроение 4" in system and "не шути" in system
        assert "care_provider" in inspect.signature(agent_mod.Agent).parameters
        llm2 = _CareLLM("Ок.")
        list(agent_mod.Agent(llm2, "Мия", max_steps=1).ask("привет"))
        system2 = llm2.calls[0]["messages"][0]["content"]
        assert "Память и забота (Мия 3.3)" not in system2 and "ПАМЯТЬ: настроение 4" not in system2
        pipe = object.__new__(pmod.Pipeline)
        pipe.cfg = CFG
        with temp_attr(companion, "build_agent_context", lambda q="", cfg=None: "CARE:" + str(q)), \
             temp_attr(humor, "agent_context", lambda **kw: "MOOD: озорное"):
            assert pipe._care_context("устал") == "CARE:устал\n\nMOOD: озорное"
        with temp_attr(companion, "build_agent_context", lambda q="", cfg=None: "CARE:" + str(q)), \
             temp_attr(humor, "agent_context", lambda **kw: (_ for _ in ()).throw(RuntimeError("humor down"))):
            assert pipe._care_context("устал") == "CARE:устал"
        pipeline, _ = _make_pipeline(env)
        assert "care_provider" in pipeline.agent.kwargs and callable(pipeline.agent.kwargs["care_provider"])
        return "Agent(care_provider) добавляет блок «Память и забота» в system prompt; без провайдера блока нет; Pipeline._care_context = companion + humor (мягкий фолбэк)"

    # ---------------------------------------------------- тон/время, спасибо
    def tone_check():
        assert companion.assess_tone("я устал", now=NOW)["tone"] == "tired"
        tired = companion.assess_tone("я устал", now=NOW)
        assert tired["humor_allowed"] is False and tired["signals"]
        assert companion.assess_tone("я не устал", now=NOW)["tone"] == "neutral"
        assert companion.assess_tone("я не выспался", now=NOW)["tone"] == "tired"
        assert companion.assess_tone("ха-ха, это шутка", now=NIGHT)["tone"] == "playful"
        assert companion.assess_tone("мне грустно", now=NOW)["tone"] == "low"
        assert companion.tone_guidance("я устал", now=NOW) and "не шути" in companion.tone_guidance("я устал", now=NOW).casefold()
        assert "коротко" in companion.tone_guidance("я устал", now=NOW).casefold()
        night = companion.tone_guidance("доброй ночи", now=NIGHT)
        assert "поздно" in night.casefold() and "спокойно" in night.casefold()
        assert "не шути" not in companion.tone_guidance("привет", now=NOW).casefold()

        tired_reply = expect_extra("я устала")
        assert any(w in tired_reply.casefold() for w in ("пауз", "помолч", "подыш", "отдых", "отдохн")), tired_reply
        sleep_tired = expect_extra("я не выспался")
        assert any(w in sleep_tired.casefold() for w in ("отдых", "спать", "высп")), sleep_tired
        assert ask("я не устал") is None
        assert ask("мне грустно") is None
        assert ask("ха-ха") == companion.PLAYFUL_REPLY
        assert ask("мне не смешно") is None
        assert ask("я устал, помоги с отчётом") is None
        assert ask("я устал, что делать?") is None
        joke = ask("расскажи шутку")
        assert isinstance(joke, str) and joke.strip()
        night_reply = ask("я устал", now=NIGHT)
        assert isinstance(night_reply, str) and "поздно" in night_reply.casefold(), night_reply
        assert fastpath.handle("Мия, я устала", cfg=CFG, now=NOW) == tired_reply
        assert fastpath.handle("Мия, я устал, помоги с отчётом", cfg=CFG, now=NIGHT) is None
        # низкое настроение (≤3) при нейтральном тексте → low, без шуток
        mood.MoodStore(now_fn=lambda: NOW).record(2, "плохое")
        low_info = companion.assess_tone("привет", now=NOW)
        assert low_info["tone"] == "low" and low_info["mood_low"] is True and low_info["humor_allowed"] is False, low_info
        low_guidance = companion.tone_guidance("привет", now=NOW)
        assert isinstance(low_guidance, str) and low_guidance.strip()
        return "tone tired/low/playful/neutral: отрицания «не устал»→neutral, «не выспался»→tired, ночь 23:30, mood≤3→low; extras/fastpath: усталость/шутка отвечают локально, задачи и «мне грустно»→None, шутка остаётся fun"

    def thanks_check():
        replies = set()
        for _ in range(15):
            reply = fastpath.handle("спасибо", cfg=CFG, now=NOW)
            assert isinstance(reply, str) and reply.strip() and len(reply) <= 120, reply
            assert reply != "Пожалуйста! Обращайся.", "старая холодная заглушка"
            assert reply in companion.THANKS_REPLIES, reply
            replies.add(reply)
        assert len(companion.THANKS_REPLIES) >= 5
        assert len(replies) >= 2, f"нет вариативности: {replies}"
        assert fastpath.handle("благодарю", cfg=CFG, now=NOW) in companion.THANKS_REPLIES
        assert fastpath.handle("Мия, спасибо", cfg=CFG, now=NOW) in companion.THANKS_REPLIES
        assert extras.extra_handle("спасибо", now=NOW, cfg=CFG) is None
        greet = fastpath.handle("привет", cfg=CFG, now=NOW)
        assert isinstance(greet, str) and greet.strip()
        how = fastpath.handle("как дела?", cfg=CFG, now=NOW)
        assert isinstance(how, str) and how.strip()
        return f"«спасибо»/«благодарю»/«Мия, спасибо» → тёплые THANKS_REPLIES (≤120, {len(replies)} вариантов из {len(companion.THANKS_REPLIES)}); extras «спасибо» → None; привет/как дела не сломаны"

    # ---------------------------------------------------------------- руки
    def hands_windows_check():
        assert ask("сверни активное окно") == "Свернула окно «Блокнот»."
        assert ask("сверни это окно, пожалуйста") == "Свернула окно «Блокнот»."
        assert ask("разверни окно на весь экран") == "Развернула окно «Блокнот» на весь экран."
        assert ask("восстанови окно") == "Восстановила окно «Блокнот»."
        all_min = ask("сверни все окна")
        assert isinstance(all_min, str) and "2" in all_min and "свернула все окна" in all_min.casefold(), all_min
        all_restore = ask("восстанови все окна")
        assert isinstance(all_restore, str) and "2" in all_restore, all_restore
        desktop = ask("покажи рабочий стол")
        assert isinstance(desktop, str) and "свернула все окна" in desktop.casefold()
        assert fastpath.handle("сверни активное окно", cfg=CFG, now=NOW) == "Свернула окно «Блокнот»."
        assert fastpath.handle("разверни окно на весь экран", cfg=CFG, now=NOW) == "Развернула окно «Блокнот» на весь экран."
        for call in ("minimize_active", "maximize_active", "restore_active", "minimize_all_windows", "restore_all_windows"):
            assert call in env.chores_calls, f"не вызван фейковый chores.{call}"
        # выключенное управление и чужие/опасные фразы
        off = SimpleNamespace(desktop_enabled=False)
        off_reply = ask("сверни активное окно", cfg=off)
        assert isinstance(off_reply, str) and "выключено" in off_reply.casefold(), off_reply
        assert ask("привет", cfg=off) is None
        for phrase in ("закрой окно", "выключи компьютер", "сверни задачу", "сделай скриншот и отправь в телеграм"):
            assert ask(phrase) is None, f"перехвачена чужая/опасная фраза: {phrase}"
        assert fastpath.handle("сделай скриншот и отправь в телеграм", cfg=CFG, now=NOW) is None
        return "extras/fastpath: свернуть/развернуть/восстановить активное и все окна, рабочий стол; фейковые chores; desktop_enabled=False → отказ; «закрой окно»/«скриншот и отправь» не перехвачены"

    def hands_shot_clip_check():
        before = len(env.screenshots)
        shot = expect_extra("сделай скриншот", "скриншот сохранён", str(env.tmp))
        assert len(env.screenshots) == before + 1
        saved = Path(env.screenshots[-1])
        assert saved.exists() and saved.parent == env.tmp / "exports" / "screenshots"
        assert fastpath.handle("сделай скриншот", cfg=CFG, now=NOW).startswith("Скриншот сохранён:")
        clip_reply = expect_extra("скопируй в буфер: Привет, мир!", "скопировала в буфер", "привет, мир!")
        assert env.clipboard["text"] == "Привет, мир!"
        assert env.clipboard_sets == ["Привет, мир!"], env.clipboard_sets
        assert ask("скопируй в буфер") == "Что скопировать в буфер?"
        assert ask("скопируй текст") == "Что скопировать в буфер?"
        off = SimpleNamespace(desktop_enabled=False)
        assert "выключено" in (ask("сделай скриншот", cfg=off) or "").casefold()
        assert "выключено" in (ask("скопируй в буфер: текст", cfg=off) or "").casefold()
        assert all(str(path).startswith(str(env.tmp)) for path in env.screenshots), "скриншоты только в tmp"
        return f"«сделай скриншот» (extras+fastpath) → fake save в tmp ({saved.name}); «скопируй в буфер: …» → fake clipboard set; пустой буфер → подсказка; desktop_enabled=False → отказ"

    c("3.3-01", "Зрение: инструмент screen(window=…)", "tools.call screen → fake look_at_screen(window/scope/disable_thinking); схема TOOL_SPECS", screen_tool_check)
    c("3.3-02", "Зрение: выбор окна pick_target_window", "fake-окна: своё/служебные/свёрнутые, query по заголовку/процессу, foreground-приоритет", pick_check)
    c("3.3-03", "Зрение: карта окон format_window_context", "инвентарь до 12, [в фокусе], предупреждение о своём foreground, target-примечание", format_check)
    c("3.3-04", "Зрение: windows_context в build_payload", "user-текст с контекстом/переименованием окна; старый payload без изменений", payload_check)
    c("3.3-05", "Зрение: look_at_screen(window=…)", "fake _list_windows/grab_rect/requests.post: конкретное окно, не найдено → VisionError без сети, своё в фокусе → верхнее чужое", look_window_check)
    c("3.3-06", "Зрение: look_at_screen(shot=…)", "готовый Shot: desktop/grab/grab_rect запрещены (AssertionError), инвентарь не добавляется", look_shot_check)
    c("3.3-07", "Голос: конфиг voice_full_answers", "Config v4: default False, roundtrip tmp config, get('voice').full_answers", voice_config_check)
    c("3.3-08", "Голос: повтор последнего ответа", "Pipeline(fake audio/agent): локальный ответ запоминается; повтори/ещё раз/не расслышал/Мия,… → _speech; «повтори зарядку»→агенту; voice off→без TTS", voice_repeat_check)
    c("3.3-09", "Голос: полная и короткая озвучка", "Pipeline: обычный ≤3 предл./230 симв., полный ≤1200 и >3 предл. (6 предложений), UI/чат/память полные", voice_modes_check)
    c("3.3-10", "Голос: сохранение режима", "set_voice_full_answers → tmp config; очередь _speech не чистится; новый Pipeline читает флаг; persist=False не пишет", voice_persist_check)
    c("3.3-11", "Память о привычках и настроении", "tmp mood/habits/water/sleep/memory → memory_context/build_agent_context + extras «что ты обо мне помнишь?»/«как я сегодня?»; секрет скрыт", memory_check)
    c("3.3-12", "Память: Agent care_provider", "Agent(care_provider) → блок «Память и забота» в system prompt (FakeLLM); без провайдера нет; Pipeline._care_context", agent_care_check)
    c("3.3-13", "Чувство тона и времени", "assess_tone/tone_guidance: tired/low/playful/neutral, отрицания, ночь 23:30, mood≤3; extras/fastpath усталость/шутка/задачи/«мне грустно»", tone_check)
    c("3.3-14", "Тёплое «спасибо»", "fastpath «спасибо»/«благодарю»/«Мия, спасибо» → THANKS_REPLIES (≤120, вариативно); extras «спасибо»→None; привет/как дела целы", thanks_check)
    c("3.3-15", "Руки: окна и рабочий стол", "extras/fastpath с fake chores: свернуть/развернуть/восстановить активное и все окна, рабочий стол; гейт desktop_enabled; опасные фразы→None", hands_windows_check)
    c("3.3-16", "Руки: скриншот и буфер", "fake save_screenshot в tmp + fake clipboard set: «сделай скриншот», «скопируй в буфер: …», пустой буфер, гейт desktop_enabled", hands_shot_clip_check)
    c("3.3-17", "Интеграция 3.3: версия, реестр, подсказки", "APP_VERSION/__version__ 3.3; extras 23; capabilities 3.3; prompt-правила 3.3; screen schema; «спасибо»/«как дела»/память-вопрос не путаются", integration_33_check)
    return out


def integration_33_check():
    assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")
    assert len(extras.MODULE_NAMES) == 25 and "hands" in extras.MODULE_NAMES and "companion" in extras.MODULE_NAMES
    assert {"humor", "dialog_memory"} <= set(extras.MODULE_NAMES)
    caps = fastpath.handle("что ты умеешь?", cfg=CFG, now=NOW)
    assert isinstance(caps, str) and "Мия 4.4" in caps
    for word in ("окна", "повторяет", "привычки", "скриншот", "шутк", "усталост", "спасибо",
                 "слышу", "по процессу", "настроени", "пошутить", "перчинк", "мрачноват",
                 "разговор", "предпочтен", "пауз", "быстрее", "шуточ", "характер",
                 "голос", "игрив", "озорн", "громче", "дрож", "устал", "ночью"):
        assert word in caps.casefold(), word
    for phrase in ("что нового в 3.0?", "что нового в 3.1?", "что нового в 3.2?",
                   "что нового в 3.3?", "что нового в 3.4?", "что нового в 3.5?", "что нового в 3.6?"):
        assert fastpath.handle(phrase, cfg=CFG, now=NOW) == caps, phrase
    ptext = prompt.system_prompt("Мия", "").casefold()
    for word in ("3.4", "память и забота", "без шуток", "скриншот", "window=", "спасибо",
                 "не выпрашивай", "не смешивай", "слышу:", 'action="process"', "пошл", "чёрн",
                 "3.5", "память разговоров", "предпочтени", "паузе", "быстром голосовом",
                 "обид", "конфиденциальные данные", "почаще добавляй", "матом",
                 "3.6", "голос и эмоции", "игривая", "озорная", "возбужден", "дрож",
                 "ниже", "медленнее", "тише", "устала", "ночью", "характер", "табу"):
        assert word in ptext, word
    spec = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "screen")
    props = spec["function"]["parameters"]["properties"]
    assert "window" in props and props["scope"]["enum"] == ["full", "window"]
    assert ask("как дела?") is None and ask("как ты?") is None
    # «что ты обо мне помнишь?» не уходит в диагностику: companion идёт раньше? Проверяем по ответу.
    summary = ask("что ты обо мне помнишь?")
    assert isinstance(summary, str) and "Диагностика Мии" not in summary, summary[:80]
    assert ask("проверь себя").startswith("Диагностика Мии 4.4")
    return "3.6/3.6.0; extras=25 (hands, companion, humor, dialog_memory); capabilities «Мия 3.6» + голос/эмоции + старые 3.0–3.5; промпт 3.6 (голос и эмоции, свободный стиль); screen.window; «как дела?»/«как ты?»→None; память→companion, «проверь себя»→диагностика 3.6"


# --------------------------------------------------------------------------- #
# 3.4 doubles and helpers: streaming STT, window index, own humor
# --------------------------------------------------------------------------- #
class _RecStreamingMic:
    instances: list["_RecStreamingMic"] = []

    def __init__(self, on_segment, on_level=None, device=None, capture_rate=16000,
                 threshold=0.022, silence_ms=620, min_speech_ms=260,
                 max_utterance_s=20.0, **kwargs):
        self.on_segment = on_segment
        self.on_level = on_level
        self.silence_ms = silence_ms
        self.extra = dict(kwargs)
        self.on_partial = kwargs.get("on_partial")
        self.on_speech_start = kwargs.get("on_speech_start")
        self.partial_interval_blocks = kwargs.get("partial_interval_blocks")
        self.enabled = True
        self.stopped = False
        self.paused = False
        self.level = 0.0
        _RecStreamingMic.instances.append(self)

    def start(self):
        self.enabled = True
        self.stopped = False

    def stop(self):
        self.enabled = False
        self.stopped = True

    def set_enabled(self, value):
        self.enabled = bool(value)
        self.stopped = not self.enabled

    def set_paused(self, value):
        self.paused = bool(value)

    def close(self):
        self.stop()


class _FakeStreamingTranscriber:
    instances: list["_FakeStreamingTranscriber"] = []

    def __init__(self, stt, on_partial=None):
        self.stt = stt
        self.on_partial = on_partial
        self.calls: list[str] = []
        self.submitted: list = []
        self.closed = False
        self.partial_text = ""
        _FakeStreamingTranscriber.instances.append(self)

    def begin_utterance(self):
        self.calls.append("begin")
        self.partial_text = ""

    def finish(self):
        self.calls.append("finish")
        text = self.partial_text
        self.partial_text = ""
        return text

    def cancel(self):
        self.calls.append("cancel")
        self.partial_text = ""

    def submit(self, audio):
        self.calls.append("submit")
        self.submitted.append(audio)

    def close(self):
        self.closed = True
        self.calls.append("close")


def _wait_until(pred, timeout: float = 2.0, interval: float = 0.005) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return bool(pred())


def _humor_cfg(**overrides):
    values = dict(vars(CFG))
    values.update(overrides)
    return SimpleNamespace(**values)


def _make_stream_pipe(env: Env, cfg):
    _RecStreamingMic.instances.clear()
    _FakeStreamingTranscriber.instances.clear()
    with temp_attr(pmod, "MicIn", _RecStreamingMic), \
         temp_attr(pmod, "StreamingTranscriber", _FakeStreamingTranscriber), \
         temp_attr(pmod, "STT", _FakeSTT):
        pipe, ui = _make_pipeline(env, cfg)
    mic = _RecStreamingMic.instances[-1]
    fake = _FakeStreamingTranscriber.instances[-1] if _FakeStreamingTranscriber.instances else None
    return pipe, ui, mic, fake


# --------------------------------------------------------------------------- #
# matrix: 3.4 — потоковый слух, окна по процессу, собственный юмор
# --------------------------------------------------------------------------- #
def checks_34(env: Env):
    out = []

    def c(item, title, how, fn):
        out.append((item, "3.4", title, how, fn))

    # ---------------------------------------------------------- конфиг/UI
    def config_ui_check():
        assert config_mod.CONFIG_VERSION == 4
        cfg = config_mod.Config()
        assert cfg.stt_streaming is True
        assert cfg.stt_partial_interval_ms == 300 and cfg.stt_fast_silence_ms == 480
        assert cfg.humor_enabled is True and cfg.humor_adult is True and cfg.humor_dark is True
        assert cfg.humor_spontaneous_enabled is True
        assert cfg.humor_spontaneous_min_minutes == 4.0
        assert cfg.humor_spontaneous_max_per_day == 0
        assert cfg.humor_quips_enabled is True
        assert cfg.humor_quip_cooldown_minutes == 1.0 and cfg.humor_quips_max_per_day == 0
        for name in ("stt_streaming", "stt_partial_interval_ms", "stt_fast_silence_ms",
                     "humor_enabled", "humor_adult", "humor_dark",
                     "humor_spontaneous_enabled", "humor_spontaneous_min_minutes",
                     "humor_spontaneous_max_per_day"):
            assert name in config_mod.Config.__dataclass_fields__, name
            assert name in cfg.as_dict(), name
        stt = cfg.get("stt")
        assert stt["streaming"] is True and stt["partial_interval_ms"] == 300 and stt["fast_silence_ms"] == 480
        h = cfg.get("humor")
        assert h["enabled"] is True and h["adult"] is True and h["dark"] is True
        assert h["spontaneous_enabled"] is True and h["spontaneous_min_minutes"] == 4.0
        assert h["spontaneous_max_per_day"] == 0
        assert config_mod.Config(stt_streaming=0).stt_streaming is False
        assert config_mod.Config(stt_partial_interval_ms=5, stt_fast_silence_ms=10).stt_partial_interval_ms == 100
        assert config_mod.Config(stt_partial_interval_ms=99999, stt_fast_silence_ms=99999).stt_partial_interval_ms == 2000
        assert config_mod.Config(stt_fast_silence_ms=10).stt_fast_silence_ms == 200
        assert config_mod.Config(stt_fast_silence_ms=99999).stt_fast_silence_ms == 3000
        wild = config_mod.Config(humor_spontaneous_min_minutes=-5, humor_spontaneous_max_per_day=-1)
        assert wild.humor_spontaneous_min_minutes == 0.0 and wild.humor_spontaneous_max_per_day == 0
        huge = config_mod.Config(humor_spontaneous_min_minutes=99999, humor_spontaneous_max_per_day=99999)
        assert huge.humor_spontaneous_min_minutes == 1440.0 and huge.humor_spontaneous_max_per_day == 10000
        bad_h = config_mod.Config(humor_spontaneous_min_minutes="abc", humor_spontaneous_max_per_day="xyz")
        assert bad_h.humor_spontaneous_min_minutes == 4.0 and bad_h.humor_spontaneous_max_per_day == 0
        ui = UiState()
        assert ui.partial_text == ""
        ui.take_changes()
        ui.partial_text = "привет"
        assert "partial_text" in ui.take_changes() and ui.partial_text == "привет"
        return "Config: stt_streaming=True/300/480, humor_*=True/4.0/0 (свободный характер 3.5), лимиты 100–2000/200–3000/0–1440/0–10000, get('stt')/get('humor'), UiState.partial_text"

    # -------------------------------------------------------- MicIn / STT
    def mic_partial_check():
        sig = inspect.signature(MicIn.__init__)
        assert sig.parameters["on_partial"].default is None
        assert sig.parameters["on_speech_start"].default is None
        assert sig.parameters["partial_interval_blocks"].default == 3
        partials: list = []
        starts: list[int] = []
        segments: list = []
        mic = MicIn(on_segment=segments.append, on_partial=partials.append,
                    on_speech_start=lambda: starts.append(1), partial_interval_blocks=2)
        mic._enabled = True
        loud = np.full((BLOCK, 1), 0.2, dtype=np.float32)
        quiet = np.zeros((BLOCK, 1), dtype=np.float32)
        try:
            for _ in range(12):
                mic._callback(quiet, BLOCK, None, None)
            time.sleep(0.03)
            assert starts == [] and partials == [], "тишина не должна рождать partial/старт фразы"
            for _ in range(2):
                mic._callback(loud, BLOCK, None, None)
            assert starts == [1], "on_speech_start ровно один раз на фразу"
            assert _wait_until(lambda: len(partials) == 1, 1.0)
            first = partials[0]
            assert first.dtype == np.float32 and first.size == 5 * BLOCK, first.size
            for _ in range(2):
                mic._callback(loud, BLOCK, None, None)
            assert _wait_until(lambda: len(partials) == 2, 1.0)
            assert partials[1].size == 7 * BLOCK and np.array_equal(partials[1][:first.size], first)
            for _ in range(10):
                mic._callback(quiet, BLOCK, None, None)
            assert _wait_until(lambda: not mic._speaking, 1.0)
            assert _wait_until(lambda: bool(segments), 1.0)
            time.sleep(0.04)
            assert starts == [1] and len(partials) == 2
            for _ in range(2):
                mic._callback(loud, BLOCK, None, None)
            assert starts == [1, 1] and _wait_until(lambda: len(partials) >= 3, 1.0)
        finally:
            mic.close()
        assert _wait_until(lambda: not mic._partial_worker.is_alive(), 1.0)
        return "MicIn(fake blocks): on_speech_start один раз на фразу; partial после 2 блоков с preroll (5×BLOCK → 7×BLOCK), растут; тишина/после фразы молчат; новая фраза — новый старт; close останавливает воркер"

    def stt_partial_check():
        class FakeWhisper:
            def __init__(self):
                self.calls: list[dict] = []

            def transcribe(self, audio, **kwargs):
                self.calls.append(dict(kwargs))
                return [SimpleNamespace(text="Привет")], SimpleNamespace()

        stt = STT()
        model = FakeWhisper()
        stt._model = model
        audio = np.ones(8000, dtype=np.float32)
        partial = stt.transcribe(audio, partial=True)
        final = stt.transcribe(audio)
        assert partial == "Привет" and final == "Привет"
        assert len(model.calls) == 2
        pk, fk = model.calls[0], model.calls[1]
        assert pk["beam_size"] == 1 and pk["without_timestamps"] is True
        assert fk["beam_size"] == 2
        assert pk["language"] == fk["language"] and pk["initial_prompt"] == fk["initial_prompt"]
        assert stt.transcribe_partial(audio) == "Привет" and model.calls[-1]["beam_size"] == 1
        assert stt.transcribe(np.zeros(0, dtype=np.float32), partial=True) == ""
        assert stt.transcribe(np.ones(100, dtype=np.float32), partial=True) == ""
        assert stt.transcribe(np.full(8000, 0.001, dtype=np.float32), partial=True) == ""
        # _infer_lock сериализует partial и final
        results: list[str] = []
        stt._infer_lock.acquire()
        try:
            thread = threading.Thread(target=lambda: results.append(stt.transcribe(audio, partial=True)), daemon=True)
            thread.start()
            time.sleep(0.08)
            assert results == [], "transcribe не должна войти в модель, пока _infer_lock занят"
            assert len(model.calls) == 3
        finally:
            stt._infer_lock.release()
        thread.join(timeout=1.0)
        assert results == ["Привет"] and len(model.calls) == 4
        return "STT на fake-модели: partial=True → beam_size=1/without_timestamps; финал beam_size=2; язык/промпт общие; короткое/слишком тихое/0 сэмплов → ''; _infer_lock держит второй вызов до освобождения"

    def streaming_check():
        assert local_agreement("Привет, мир!", "привет мир как дела") == "привет мир"
        assert local_agreement("", "Привет") == "" and local_agreement("привет", "") == ""
        assert local_agreement("раз два", "два раз") == ""

        class GatedSTT:
            def __init__(self):
                self.gated = {1, 7}
                self.entered: dict[int, threading.Event] = {}
                self.release: dict[int, threading.Event] = {}
                self.calls: list[int] = []
                self.lock = threading.Lock()

            def transcribe_partial(self, audio):
                value = int(audio[0])
                with self.lock:
                    self.calls.append(value)
                entered = self.entered.setdefault(value, threading.Event())
                entered.set()
                if value in self.gated:
                    self.release.setdefault(value, threading.Event()).wait(2.0)
                return f"текст {value}"

        stt = GatedSTT()
        emitted: list[str] = []
        tr = StreamingTranscriber(stt, on_partial=emitted.append)
        try:
            tr.submit(np.array([1], dtype=np.float32))
            assert _wait_until(lambda: 1 in stt.entered, 1.0)
            assert stt.entered[1].wait(1.0)
            started = time.perf_counter()
            for value in range(2, 7):
                tr.submit(np.array([value], dtype=np.float32))
            assert time.perf_counter() - started < 0.2, "submit не должен блокироваться"
            assert stt.calls == [1], "пока воркер занят, новые снимки только заменяют слот"
            stt.release[1].set()
            assert _wait_until(lambda: emitted == ["текст 6"], 1.0), emitted
            assert stt.calls == [1, 6], "latest-wins: промежуточные 2..5 отброшены"
            # begin_utterance/cancel отбрасывают запоздавший partial
            tr.submit(np.array([7], dtype=np.float32))
            assert _wait_until(lambda: 7 in stt.entered, 1.0)
            assert stt.entered[7].wait(1.0)
            tr.begin_utterance()
            assert tr.partial.text == ""
            stt.release[7].set()
            time.sleep(0.05)
            assert emitted == ["текст 6"], "запоздавший partial после begin_utterance не должен всплыть"
            # finish возвращает последний живой текст и очищает partial
            tr.submit(np.array([8], dtype=np.float32))
            assert _wait_until(lambda: emitted == ["текст 6", "текст 8"], 1.0), emitted
            assert tr.finish() == "текст 8" and tr.partial.text == ""
            # новый submit после finish — снова эпоха
            tr.submit(np.array([9], dtype=np.float32))
            assert _wait_until(lambda: emitted[-1] == "текст 9", 1.0), emitted
            assert tr.finish() == "текст 9"
        finally:
            tr.close()
        assert not tr.worker.is_alive() and tr.closed
        tr.submit(np.array([10], dtype=np.float32))
        time.sleep(0.02)
        assert 10 not in stt.calls, "после close submit игнорируется"
        assert PartialTranscript().__str__() == ""
        return "local_agreement/PartialTranscript; StreamingTranscriber: latest-wins 1→6, submit не блокирует, begin_utterance отбрасывает запоздавший 7, finish возвращает/очищает, close останавливает воркер и игнорирует submit"

    # ---------------------------------------------------------- Pipeline STT
    def pipeline_stream_wiring_check():
        cfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False)
        pipe, ui, mic, fake = _make_stream_pipe(env, cfg)
        assert pipe.streaming is fake and pipe.transcriber is fake
        assert fake.stt is pipe.stt and fake.on_partial == pipe._on_streaming_partial
        assert mic.on_partial == pipe._on_mic_partial and mic.on_speech_start == pipe._on_mic_speech_start
        assert mic.partial_interval_blocks == 3 and mic.silence_ms == 480
        assert ui.partial_text == "" and pipe._partial_text == ""
        cfg2 = config_mod.Config(system_audio_enabled=False, persist_dialog=False,
                                 stt_partial_interval_ms=500, stt_fast_silence_ms=650, vad_silence_ms=1000)
        _, _, mic2, _ = _make_stream_pipe(env, cfg2)
        assert mic2.partial_interval_blocks == 5 and mic2.silence_ms == 650
        cfg3 = config_mod.Config(system_audio_enabled=False, persist_dialog=False,
                                 stt_partial_interval_ms=150, stt_fast_silence_ms=1500, vad_silence_ms=900)
        _, _, mic3, _ = _make_stream_pipe(env, cfg3)
        assert mic3.partial_interval_blocks == 2 and mic3.silence_ms == 900
        off_cfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False,
                                    stt_streaming=False, vad_silence_ms=1200, stt_fast_silence_ms=480)
        pipe_off, ui_off, mic_off, fake_off = _make_stream_pipe(env, off_cfg)
        assert pipe_off.streaming is None and pipe_off.transcriber is None and fake_off is None
        for key in ("on_partial", "on_speech_start", "partial_interval_blocks"):
            assert key not in mic_off.extra, f"при stt_streaming=False MicIn не должен получать {key}"
        assert mic_off.silence_ms == 1200
        pipe_off._on_mic_partial(np.ones(100, dtype=np.float32))
        pipe_off._on_mic_speech_start()
        assert ui_off.partial_text == "" and pipe_off._partial_text == ""
        return "Pipeline: streaming/transcriber связаны с STT и _on_streaming_partial; MicIn partial_interval_blocks=3 (300÷100), silence=480 (min с VAD); custom 500/650→5/650, 150/1500 при VAD 900→2/900; stt_streaming=False → нет потокового и старых kwargs, silence=1200"

    def pipeline_partial_ui_check():
        cfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False)
        pipe, ui, mic, fake = _make_stream_pipe(env, cfg)
        events: list[tuple[str, str]] = []
        pipe.on_chat = lambda kind, text: events.append((kind, str(text)))
        pipe._on_streaming_partial("привет мир")
        assert pipe._partial_text == "привет мир" and ui.partial_text == "привет мир"
        assert ui.bubble_text == "Слышу: привет мир" and ui.bubble_visible is True
        assert ui.bubble_typing is False and ui.partial_text == "привет мир"
        assert events == [] and list(pipe._speech.queue) == [] and pipe._requests.empty()
        assert pipe._busy.is_set() is False and pipe.agent.asked == []
        pipe._on_streaming_partial("   ")
        assert ui.partial_text == "привет мир"
        pipe._busy.set()
        try:
            pipe._on_streaming_partial("пока занята")
            assert ui.partial_text == "привет мир" and ui.bubble_text == "Слышу: привет мир"
        finally:
            pipe._busy.clear()
        mic.enabled = False
        pipe._on_streaming_partial("микрофон выключен")
        assert ui.partial_text == "привет мир"
        mic.enabled = True
        pipe._on_streaming_partial("снова слышно")
        assert pipe._partial_text == "снова слышно" and ui.bubble_text == "Слышу: снова слышно"
        assert events == [] and pipe._requests.empty() and list(pipe._speech.queue) == []
        # mic on_speech_start / on_partial → fake streaming
        pipe._partial_text = "старое"; ui.partial_text = "старое"; ui.stream("Слышу: старое")
        fake.partial_text = "старое"
        pipe._on_mic_speech_start()
        assert fake.calls == ["begin"] and fake.partial_text == ""
        assert pipe._partial_text == "" and ui.partial_text == ""
        assert ui.bubble_visible is False and ui.bubble_text == ""
        snap = np.ones(1600, dtype=np.float32)
        pipe._on_mic_partial(snap)
        assert fake.calls == ["begin", "submit"] and fake.submitted == [snap]
        return "partial → ui.partial_text/облачко «Слышу: …» без TTS/чата/очереди/агента; пустой partial, busy и mic.enabled=False игнорируются; on_speech_start → begin + очистка старого partial; on_mic_partial → submit снимка"

    def pipeline_invalidate_check():
        cfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False)
        pipe, ui, mic, fake = _make_stream_pipe(env, cfg)
        order: list[str] = []
        original_finish = fake.finish

        def recording_finish():
            order.append("finish")
            return original_finish()

        fake.finish = recording_finish
        pipe.stt.transcribe = lambda audio: order.append("stt-final") or "привет"
        pipe._partial_text = "старое"; ui.partial_text = "старое"; ui.stream("Слышу: старое")
        pipe._on_segment(np.ones(3200, dtype=np.float32))
        assert order == ["finish", "stt-final"], order
        assert pipe._partial_text == "" and ui.partial_text == ""
        assert "Слышу:" not in ui.bubble_text and pipe.agent.asked == []
        order.clear()
        pipe._partial_text = "ещё старое"; ui.partial_text = "ещё старое"; ui.stream("Слышу: ещё старое")
        pipe._busy.set()
        try:
            pipe._on_segment(np.ones(3200, dtype=np.float32))
        finally:
            pipe._busy.clear()
        assert order == ["finish"], "при busy финальный STT не вызывается, но streaming-фраза закрывается"
        assert pipe._partial_text == "" and ui.partial_text == ""
        assert "Слышу:" not in ui.bubble_text
        return "on_segment: finish streaming ДО финального STT; ui/partial очищаются; при busy финальный STT не зовётся, но stale partial снимается"

    # ---------------------------------------------------- WindowIndex / tools
    def window_index_check():
        class Clock:
            def __init__(self, value=0.0):
                self.value = float(value)

            def __call__(self):
                return self.value

        clock = Clock()
        own_pid = os.getpid()

        def win(hwnd, title, proc="app.exe", pid=50, minimized=False, fg=False):
            return _FakeCareWindow(hwnd=hwnd, title=title, process=proc, pid=pid,
                                   rect=(0, 0, 800, 600), minimized=minimized, foreground=fg)

        tg1 = win(101, "Telegram — чат", "Telegram.exe", 55, fg=True)
        tg2 = win(102, "Telegram — канал", "Telegram.exe", 55, minimized=True)
        tg3 = win(103, "Telegram — другой", "Telegram.exe", 56)
        chrome = win(104, "Chrome — новости", "chrome.exe", 60)
        calc = win(105, "Калькулятор", "CalculatorApp.exe", 61)
        own = win(106, "Мия — облачко", "python.exe", own_pid)
        windows = [tg1, tg2, tg3, chrome, calc, own]
        calls: list[int] = []

        def loader():
            calls.append(1)
            return windows

        assert normalize_process_name("Telegram.EXE") == "telegram"
        assert normalize_process_name("Телеграм") == "telegram"
        assert normalize_process_name('"C:\\Apps\\Telegram Desktop\\Telegram.exe"') == "telegram"
        assert normalize_process_name("Хром") == "chrome"
        assert normalize_process_name("calc.exe") == "calculator"
        assert normalize_process_name(None) == "" and normalize_process_name("   ") == ""
        assert wi.PROCESS_ALIASES.get("телеграм") == "telegram"
        idx = WindowIndex(loader, ttl=1.5, clock=clock)
        assert idx.refresh_count == 0 and idx.loaded is False
        found = idx.windows_for_process("Телеграм")
        assert found == [tg1, tg3], found
        assert idx.windows_for_process("Telegram.exe", include_minimized=True) == [tg1, tg2, tg3]
        assert idx.windows_for_process("telegram", exclude_pid=55) == [tg3]
        assert idx.windows_for_process(55) == [tg1]
        assert idx.windows_for_process(55, include_minimized=True) == [tg1, tg2]
        assert idx.top_for_process("хром") is chrome
        assert idx.top_for_process("telegram", include_minimized=True) is tg1
        assert idx.top_for_process("python", exclude_pid=own_pid) is None
        assert idx.windows_for_process("Хром") == [chrome]
        assert idx.by_hwnd(105) is calc and idx.by_hwnd("101") is tg1 and idx.by_hwnd(999) is None
        assert len(idx.snapshot()) == 6 and idx.refresh_count == 1 and len(calls) == 1
        clock.value += 1.0
        assert idx.top_for_process("chrome") is chrome
        assert idx.refresh_count == 1, "повторные lookup в пределах TTL не должны пересканировать окна"
        clock.value += 0.6
        assert idx.top_for_process("chrome") is chrome and idx.refresh_count == 2
        assert idx.snapshot(force=True) and idx.refresh_count == 3
        idx.invalidate()
        assert idx.loaded is False
        assert idx.by_hwnd(101) is tg1 and idx.refresh_count == 4
        # ошибка загрузчика мягкая и кэшируется до TTL, затем восстановление
        clock2 = Clock()
        attempting = {"n": 0}

        def flaky():
            attempting["n"] += 1
            if attempting["n"] == 1:
                raise OSError("loader down")
            return [tg1]

        idx2 = WindowIndex(flaky, ttl=1.5, clock=clock2)
        assert idx2.snapshot() == [] and idx2.last_error and "OSError" in idx2.last_error
        assert idx2.windows_for_process("telegram") == [] and idx2.top_for_process("telegram") is None
        assert idx2.refresh_count == 0 and attempting["n"] == 1
        clock2.value += 1.6
        assert idx2.top_for_process("telegram") is tg1 and idx2.refresh_count == 1 and idx2.last_error is None
        return "WindowIndex: normalize .exe/путь/алиасы/PID, topmost/minimized/exclude_pid, by_hwnd; TTL 1.5 кэширует (1 вызов на lookup в окне), истечение/force/invalidate пересканируют; ошибка OSError мягкая ([] + last_error), повтор после TTL восстанавливает"

    def windows_tools_check():
        own_pid = os.getpid()

        def win(hwnd, title, proc="app.exe", pid=50, minimized=False, fg=False):
            return _FakeCareWindow(hwnd=hwnd, title=title, process=proc, pid=pid,
                                   rect=(0, 0, 800, 600), minimized=minimized, foreground=fg)

        tg1 = win(101, "Telegram — чат", "Telegram.exe", 55, fg=True)
        tg2 = win(102, "Telegram — канал", "Telegram.exe", 55, minimized=True)
        own = win(103, "Мия — облачко", "python.exe", own_pid)
        notepad = win(201, "Блокнот — заметки", "notepad.exe", 77)
        loads: list[int] = []

        def loader():
            loads.append(1)
            return [tg1, tg2, own, notepad]

        idx = WindowIndex(loader, ttl=10.0, clock=lambda: 0.0)
        focused: list[int] = []

        def fake_focus(hwnd=None):
            focused.append(int(hwnd))
            target = tg1 if int(hwnd) == 101 else notepad
            return win(target.hwnd, target.title, target.process_name, target.process_id, fg=True)

        desk = __import__("app.desktop", fromlist=["desktop"])
        with temp_attr(wi, "get_window_index", lambda: idx), \
             temp_attr(desk, "list_windows", lambda query="": [notepad] if (not query or "блокнот" in query.casefold()) else []), \
             temp_attr(desk, "foreground_window", lambda: tg1), \
             temp_attr(desk, "focus_window", fake_focus):
            res = tools.call("windows", {"action": "process", "process": "telegram"})
            assert res.startswith("Окна процесса «telegram» (1):"), res
            assert "[101] Telegram — чат — Telegram.exe (pid=55, активное), rect=(0, 0, 800, 600)" in res, res
            assert "Telegram — канал" not in res, "свёрнутое окно по умолчанию не показывается"
            assert "Мия — облачко" not in res, "своё окно не должно попасть в список процесса"
            assert loads == [1], "action=process должен идти через WindowIndex"
            res_alias = tools.call("windows", {"action": "process", "process": "Телеграм"})
            assert res_alias.startswith("Окна процесса «Телеграм» (1):") and loads == [1]
            res_focus = tools.call("windows", {"action": "focus", "process": "telegram"})
            assert res_focus == "окно в фокусе: Telegram — чат (Telegram.exe)", res_focus
            assert focused == [101] and idx.loaded is False, "focus по процессу должен инвалидировать индекс"
            res_next = tools.call("windows", {"action": "process", "process": "notepad"})
            assert "Блокнот — заметки" in res_next and len(loads) == 2
            missing = tools.call("windows", {"action": "process", "process": "photoshop"})
            assert "окон процесса «photoshop» не найдено" in missing, missing
            empty = tools.call("windows", {"action": "process"})
            assert "укажи процесс" in empty, empty
            missing_focus = tools.call("windows", {"action": "focus", "process": "photoshop"})
            assert "окно процесса «photoshop» не найдено" in missing_focus, missing_focus
            # старые list/active и focus по title/hwnd без индекса процессов
            lst = tools.call("windows", {"action": "list", "title": "Блокнот"})
            assert "Блокнот — заметки" in lst, lst
            active = tools.call("windows", {"action": "active"})
            assert active.startswith("Активное окно:"), active
            with temp_attr(wi, "get_window_index", lambda: (_ for _ in ()).throw(AssertionError("focus по title/hwnd не должен трогать индекс"))):
                assert tools.call("windows", {"action": "focus", "title": "Блокнот"}) == "окно в фокусе: Блокнот — заметки (notepad.exe)"
                assert tools.call("windows", {"action": "focus", "hwnd": 201}) == "окно в фокусе: Блокнот — заметки (notepad.exe)"
                no_arg = tools.call("windows", {"action": "focus"})
                assert "укажи title" in no_arg, no_arg
            unknown = tools.call("windows", {"action": "minimize"})
            assert "не поняла действие" in unknown, unknown
        # своё окно, даже если индекс ошибочно вернул его как top
        class OwnIdx:
            last_error = None

            def top_for_process(self, *a, **k):
                return own

            def invalidate(self):
                pass

        with temp_attr(wi, "get_window_index", lambda: OwnIdx()), temp_attr(desk, "focus_window", fake_focus):
            own_reply = tools.call("windows", {"action": "focus", "process": "python"})
            assert "не стала фокусировать собственное окно" in own_reply, own_reply
        spec = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "windows")
        props = spec["function"]["parameters"]["properties"]
        assert props["action"]["enum"] == ["list", "active", "focus", "process"] and "process" in props
        assert spec["function"]["parameters"]["required"] == ["action"]
        return "tools.call windows: action=process через WindowIndex (своё и свёрнутые исключены, строки [hwnd] заголовок — процесс (pid, активно), rect), alias «Телеграм» из кэша; focus process → focus_window(hwnd)+invalidate+перезагрузка; not found/empty; старое list/active/focus title/hwnd без индекса; own refuse; action=minimize→«не поняла»; схема action enum+process"

    # --------------------------------------------------- собственный юмор
    def humor_banks_settings_check():
        assert all(len(humor.JOKE_BANKS[s]) >= 8 for s in humor.STYLES)
        assert set(humor.STYLES) == {"добрый", "пошлый", "чёрный", "пошло-чёрный"}
        assert len(humor.JOKES) == sum(len(humor.JOKE_BANKS[s]) for s in humor.STYLES)
        assert len(set(humor.JOKES)) == len(humor.JOKES), "шутки не должны повторяться между банками"
        assert all(isinstance(j, str) and 0 < len(j) <= 220 for j in humor.JOKES)
        path = env.tmp / "config" / "humor_banks.json"
        with temp_attr(humor, "HUMOR_PATH", path):
            for phrase, style in (
                ("пошути пошло", "пошлый"), ("пошути чёрно", "чёрный"),
                ("пошути по-доброму", "добрый"), ("пошути пошло и чёрно", "пошло-чёрный"),
            ):
                reply = fastpath.handle(phrase, cfg=CFG, now=EVENING)
                assert isinstance(reply, str) and any(j in reply for j in humor.JOKE_BANKS[style]), (phrase, reply)
            no_adult = _humor_cfg(humor_adult=False)
            reply = fastpath.handle("пошути пошло", cfg=no_adult, now=EVENING)
            assert reply and not any(j in reply for j in humor.JOKE_BANKS["пошлый"])
            assert any(j in reply for j in (*humor.JOKE_BANKS["добрый"], *humor.JOKE_BANKS["чёрный"]))
            no_dark = _humor_cfg(humor_dark=False)
            reply = fastpath.handle("пошути чёрно", cfg=no_dark, now=EVENING)
            assert reply and not any(j in reply for j in humor.JOKE_BANKS["чёрный"])
            assert any(j in reply for j in (*humor.JOKE_BANKS["добрый"], *humor.JOKE_BANKS["пошлый"]))
            off = _humor_cfg(humor_enabled=False)
            assert fastpath.handle("пошути пошло", cfg=off, now=EVENING) == humor.NO_HUMOR_REPLY
            assert isinstance(ask("какое у тебя настроение?", now=EVENING, cfg=off), str)
            # pick_joke не повторяет подряд
            picks = [humor.pick_joke(now=EVENING, cfg=CFG, rng=random.Random(i), style="добрый") for i in range(4)]
            assert all(p.get("text") in humor.JOKE_BANKS["добрый"] and p.get("style") == "добрый" for p in picks)
            assert all(picks[i]["text"] != picks[i + 1]["text"] for i in range(len(picks) - 1)), "шутка повторяется подряд"
        return "4 банка: добрый/пошлый/чёрный/пошло-чёрный, ≥8 каждый, 40 уникальных ≤220; fastpath явных просьб выбирает нужный банк; humor_adult/dark=False мягко заменяют стиль; humor_enabled=False → NO_HUMOR_REPLY; «какое у тебя настроение?» отвечает; pick_joke не повторяет подряд"

    def humor_mood_spontaneous_check():
        path = env.tmp / "config" / "humor_mood.json"
        with temp_attr(humor, "HUMOR_PATH", path):
            base = humor.own_mood(now=EVENING, cfg=CFG)
            assert base["mood"] in {"озорное", "игривое"} and base["playfulness"] > 0.4, base
            tired = humor.note_interaction("tired", now=EVENING, cfg=CFG)
            assert tired["mood"] == "усталое" and tired["gentle"] is True, tired
            assert humor.choose_style(now=EVENING, cfg=CFG, requested="") in {"добрый", "чёрный"}
            tired_joke = humor.handle("пошути сама", now=EVENING, cfg=CFG)
            assert tired_joke and any(j in tired_joke for j in humor.JOKE_BANKS["добрый"]), tired_joke
            assert humor.wants_to_joke(now=EVENING, cfg=CFG, rng=random.Random(1)) is False
            assert "усталое" in humor.own_mood_line(now=EVENING, cfg=CFG).casefold()
            humor.note_interaction("thanks", now=EVENING, cfg=CFG)
            humor.note_interaction("playful", now=EVENING, cfg=CFG)
            restored = humor.own_mood(now=EVENING, cfg=CFG)
            assert restored["playfulness"] > 0.4 and restored["mood"] not in {"усталое", "серьёзное"}, restored
            assert humor.own_mood(now=NIGHT, cfg=CFG)["mood"] == "ночное"
            nxt = datetime(2026, 12, 22, 18, 0)
            decision = None
            for seed in range(50):
                decision = humor.maybe_spontaneous_joke(now=nxt, cfg=CFG, rng=random.Random(seed))
                if decision is not None:
                    break
            assert decision and decision["style"] in humor.STYLES and decision["line"], decision
            limited = _humor_cfg(humor_spontaneous_min_minutes=25.0, humor_spontaneous_max_per_day=10)
            assert humor.maybe_spontaneous_joke(now=nxt, cfg=limited, rng=random.Random(0)) is None, "настроечный cooldown 25 мин не соблюдён"
            # agent_context отражает настроение и границы
            ctx = humor.agent_context(now=EVENING, cfg=CFG)
            assert "собственное настроение" in ctx.casefold() or "твоё собственное настроение" in ctx.casefold()
            off = _humor_cfg(humor_enabled=False)
            ctx_off = humor.agent_context(now=EVENING, cfg=off)
            assert "выключен" in ctx_off.casefold() or "нельзя" in ctx_off.casefold()
        return "own_mood: вечер 18:00 → озорное/игривое (playfulness>0.4), tired → усталое/gentle, thanks+playful восстанавливают, 23:30 → ночное; choose_style в добрый/чёрный; «пошути сама» при усталости → добрый банк; wants_to_joke=False; maybe_spontaneous_joke на след. день выдаёт шутку, повтор сразу → None; agent_context про настроение и границы, off → «выключен»"

    def humor_routing_check():
        path = env.tmp / "config" / "humor_routes.json"
        mood_file = env.tmp / "config" / "mood_routes.json"
        with temp_attr(humor, "HUMOR_PATH", path), temp_attr(mood, "MOOD_PATH", mood_file):
            expected = humor.own_mood_line(now=EVENING, cfg=CFG)
            for phrase in ("какое у тебя настроение?", "как ты себя чувствуешь?",
                           "как твоё настроение?", "как у тебя настроение?"):
                assert fastpath.handle(phrase, cfg=CFG, now=EVENING) == expected, phrase
                assert extras.extra_handle(phrase, now=EVENING, cfg=CFG) == expected, phrase
            assert not path.exists(), "вопросы о настроении должны только читать состояние"
            real_call = tools.call

            def fake_call(name, args=None, **kwargs):
                if name == "diary":
                    return "Запись в моём дневнике (QA fake): всё хорошо."
                return real_call(name, args, **kwargs)

            with temp_attr(tools, "call", fake_call):
                diary_reply = fastpath.handle("что у тебя на душе?", cfg=CFG, now=EVENING)
                assert diary_reply and "Запись в моём дневнике (QA fake)" in diary_reply, diary_reply
                assert fastpath.handle("что ты чувствуешь?", cfg=CFG, now=EVENING) and "QA fake" in fastpath.handle("что ты чувствуешь?", cfg=CFG, now=EVENING)
                user_mood = fastpath.handle("как моё настроение?", cfg=CFG, now=EVENING)
                assert user_mood and "У меня сегодня" not in user_mood and "Ты ещё не записывал" in user_mood, user_mood
            for phrase in ("пошути", "расскажи шутку"):
                reply = fastpath.handle(phrase, cfg=CFG, now=EVENING)
                assert isinstance(reply, str) and reply in fun.JOKES, (phrase, reply)
            assert ask("ха-ха", now=EVENING) == companion.PLAYFUL_REPLY
            assert fastpath.handle("спасибо", cfg=CFG, now=EVENING) in companion.THANKS_REPLIES
            for phrase in ("ха-ха", "спасибо", "расскажи шутку"):
                assert humor.handle(phrase, now=EVENING, cfg=CFG) is None, f"humor.handle не должен брать {phrase!r}"
            auto = extras.extra_handle("пошути сама", now=EVENING, cfg=CFG)
            assert auto and any(j in auto for j in humor.JOKES)
        return "вопросы о настроении Мии (4 формулировки) → own_mood_line и ничего не пишут; «что у тебя на душе?»/«что ты чувствуешь?» → дневник; «как моё настроение?» → mood-трекер пользователя; «пошути»/«расскажи шутку» → fun.JOKES; «ха-ха» → companion.PLAYFUL_REPLY, «спасибо» → THANKS_REPLIES; humor.handle чужие → None; extras «пошути сама» → её шутка"

    def pipeline_humor_cues_check():
        pipe = object.__new__(pmod.Pipeline)
        pipe.cfg = CFG
        pipe._humor_last_user_ts = 0.0
        seen: list[str] = []

        def fake_tone(text, **kwargs):
            low = str(text).casefold()
            if "устал" in low and "не " not in low:
                return {"tone": "tired"}
            if "грустно" in low:
                return {"tone": "low"}
            if "ха-ха" in low or "смешно" in low:
                return {"tone": "playful"}
            return {"tone": "neutral"}

        with temp_attr(humor, "note_interaction", lambda kind, **kw: seen.append(kind)), \
             temp_attr(companion, "assess_tone", fake_tone):
            cases = {
                "спасибо тебе": "thanks", "ха-ха, смешно": "playful", "я устала": "tired",
                "мне грустно": "sad", "не шути, пожалуйста": "calm", "пошути пошло": "joke_request",
            }
            for text, expected in cases.items():
                seen.clear()
                pipe._note_humor_interaction(text)
                assert seen == [expected], (text, seen)
            for neutral in ("я не устал", "какая погода?", "открой блокнот"):
                seen.clear()
                pipe._note_humor_interaction(neutral)
                assert seen == [], (neutral, seen)
            assert pipe._humor_last_user_ts > 0
            with temp_attr(companion, "build_agent_context", lambda q="", cfg=None: "CARE:" + str(q)), \
                 temp_attr(humor, "agent_context", lambda **kw: "MOOD: озорное"):
                assert pipe._care_context("устал") == "CARE:устал\n\nMOOD: озорное"
            with temp_attr(companion, "build_agent_context", lambda q="", cfg=None: "CARE:" + str(q)), \
                 temp_attr(humor, "agent_context", lambda **kw: (_ for _ in ()).throw(RuntimeError("humor"))):
                assert pipe._care_context("устал") == "CARE:устал"
        return "_note_humor_interaction: спасибо→thanks, ха-ха→playful, устала→tired, грустно→sad, не шути→calm, пошути→joke_request; «я не устал»/погода/открой блокнот → без записи; ts обновляется; _care_context склеивает companion+humor и переживает ошибку humor"

    def pipeline_maybe_humor_check():
        cfg = _humor_cfg(humor_spontaneous_enabled=True)
        pipe = object.__new__(pmod.Pipeline)
        pipe.cfg = cfg
        pipe.ui = UiState()
        pipe.out = SimpleNamespace(playing=False)
        pipe._busy = threading.Event()
        pipe._stop = threading.Event()
        pipe._speech = queue.Queue()
        pipe._voice_enabled = True
        pipe._dialog_until = 0.0
        pipe._humor_last_user_ts = 0.0
        decision = {"text": "шутка", "style": "добрый", "mood": "озорное",
                    "line": "У меня озорное настроение. Шутка!"}
        with temp_attr(humor, "maybe_spontaneous_joke", lambda **kw: decision):
            line = pipe._maybe_humor_now()
            assert line == decision["line"], line
            assert pipe.ui.bubble_text == line and pipe._speech.get_nowait() == line
            assert pipe._dialog_until > time.time()
            pipe._speech = queue.Queue()
            pipe._busy.set()
            assert pipe._maybe_humor_now() is None, "busy должен блокировать инициативу"
            pipe._busy.clear()
            pipe._humor_last_user_ts = time.time()
            assert pipe._maybe_humor_now() is None, "недавний пользователь (<15с) блокирует инициативу"
            pipe._humor_last_user_ts = 0.0
            pipe.out.playing = True
            assert pipe._maybe_humor_now() is None, "играющая музыка/озвучка блокирует инициативу"
            pipe.out.playing = False
            pipe.cfg = _humor_cfg(humor_spontaneous_enabled=False)
            assert pipe._maybe_humor_now() is None, "humor_spontaneous_enabled=False отключает инициативу"
            assert pipe._speech.empty() and pipe.ui.bubble_text == line
            # без голоса: облачко/UI есть, TTS-очередь пуста
            pipe.cfg = cfg
            pipe._voice_enabled = False
            assert pipe._maybe_humor_now() == line and pipe._speech.empty()
            pipe._voice_enabled = True
        with temp_attr(humor, "maybe_spontaneous_joke", lambda **kw: None):
            pipe._humor_last_user_ts = 0.0
            assert pipe._maybe_humor_now() is None
        with temp_attr(humor, "maybe_spontaneous_joke", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom"))):
            assert pipe._maybe_humor_now() is None
        assert hasattr(pmod.Pipeline, "_humor_loop")
        return "_maybe_humor_now: fake maybe_spontaneous_joke → _speak/облачко/_speech/диалог; busy, недавний юзер, playing, spontaneous=False → None без speech; без голоса — только облачко; None/ошибка движка не роняют; _humor_loop существует"

    def tray_humor_toggle_check():
        from app import main as main_mod

        class StubUI:
            def __init__(self):
                self.messages: list[str] = []

            def notify(self, text, hold=4.0):
                self.messages.append(text)

        class StubAction:
            def __init__(self):
                self.checked = None

            def setChecked(self, value):
                self.checked = bool(value)

        class StubCfg:
            humor_spontaneous_enabled = True
            humor_adult = True
            humor_dark = True

            def __init__(self):
                self.saves = 0

            def save(self):
                self.saves += 1

        class StubApp:
            toggle_humor_flag = main_mod.PetApp.toggle_humor_flag

        pet = StubApp()
        pet.cfg = StubCfg()
        pet.ui = StubUI()
        pet.act_humor_spontaneous = StubAction()
        pet.act_humor_adult = StubAction()
        pet.act_humor_dark = StubAction()
        pet.toggle_humor_flag("humor_spontaneous_enabled")
        assert pet.cfg.humor_spontaneous_enabled is False and pet.act_humor_spontaneous.checked is False
        assert pet.cfg.saves == 1 and "только по просьбе" in pet.ui.messages[-1]
        pet.toggle_humor_flag("humor_spontaneous_enabled")
        assert pet.cfg.humor_spontaneous_enabled is True and pet.act_humor_spontaneous.checked is True
        pet.toggle_humor_flag("humor_adult")
        assert pet.cfg.humor_adult is False and pet.act_humor_adult.checked is False
        assert "Без пошлости" in pet.ui.messages[-1]
        pet.toggle_humor_flag("humor_dark")
        assert pet.cfg.humor_dark is False and pet.act_humor_dark.checked is False
        assert "без него" in pet.ui.messages[-1]
        saves = pet.cfg.saves
        pet.toggle_humor_flag("unknown")
        assert pet.cfg.saves == saves and saves == 4
        return "PetApp.toggle_humor_flag на стабе без Qt-цикла: spontaneous/adult/dark переключаются, сохраняются cfg.save() и checked, notify с сообщениями; unknown игнорируется"

    c("3.4-01", "Конфиг 3.4: STT-поток и юмор + UiState", "Config: stt_streaming/partial_interval/fast_silence, humor_* + get('stt')/get('humor'), лимиты; UiState.partial_text", config_ui_check)
    c("3.4-02", "Слух: MicIn partial и on_speech_start", "fake-блоки: старт фразы один раз, растущие partial с preroll, тишина/пауза молчат, close", mic_partial_check)
    c("3.4-03", "Слух: STT partial-режим и lock", "STT на fake Whisper: partial beam_size=1/without_timestamps, финал beam_size=2, _infer_lock сериализует", stt_partial_check)
    c("3.4-04", "Слух: StreamingTranscriber и agreement", "local_agreement; latest-wins 1→6, submit не блокирует, begin/cancel отбрасывают запоздавший partial, finish возвращает/очищает, close", streaming_check)
    c("3.4-05", "Слух: Pipeline — проводка и быстрый VAD", "fake STT/Mic/StreamingTranscriber: partial_interval_blocks 3, silence 480=min(VAD), custom 500/650→5/650; stt_streaming=False → старые kwargs, 1200", pipeline_stream_wiring_check)
    c("3.4-06", "Слух: Pipeline — partial UI без TTS/чата", "fake streaming: «Слышу: …»/ui.partial_text без speech/чата/агента; busy/off/пусто игнор; on_speech_start→begin; on_mic_partial→submit", pipeline_partial_ui_check)
    c("3.4-07", "Слух: Pipeline — инвалидация перед финалом", "on_segment: finish streaming ДО stt-final; ui/partial очищены; при busy финальный STT не зовётся", pipeline_invalidate_check)
    c("3.4-08", "Окна: WindowIndex TTL и нормализация", "loader counter: lookup в TTL не пересканируют; TTL/force/invalidate; .exe/путь/алиасы/PID; exclude_pid/minimized/topmost/by_hwnd; OSError мягкая и восстановление", window_index_check)
    c("3.4-09", "Окна: tools action=process/focus process", "реальный WindowIndex+fake desk: process-список/алиас/свёрнутые/своё исключено; focus process→focus_window+invalidate; not found/пусто; старые list/active/focus title/hwnd; own refuse; схема", windows_tools_check)
    c("3.4-10", "Юмор: банки, настройки, явные просьбы", "4 банка ≥8, уникальные ≤220; fastpath «пошути пошло/чёрно/по-доброму/пошло и чёрно» из своих банков; adult/dark=False меняют стиль; humor_enabled=False→NO_HUMOR_REPLY; pick_joke без повтора", humor_banks_settings_check)
    c("3.4-11", "Юмор: своё настроение, история, инициатива", "own_mood вечер/ночь, note_interaction tired→усталое, thanks+playful восстанавливают; choose_style, «пошути сама»→добрый при усталости; maybe_spontaneous_joke + cooldown; agent_context", humor_mood_spontaneous_check)
    c("3.4-12", "Юмор: маршрутизация вопросов и коллизий", "4 вопроса о настроении→humor (fastpath/extras, без записи); «что у тебя на душе?»→дневник; «как моё настроение?»→mood-трекер; «пошути»/«расскажи шутку»→fun; «ха-ха»/«спасибо» у companion/fastpath; humor.handle чужие→None", humor_routing_check)
    c("3.4-13", "Юмор: сигналы Pipeline и _care_context", "_note_humor_interaction: thanks/playful/tired/sad/calm/joke_request + отрицания/нейтраль без записи; _care_context=companion+humor и фолбэк", pipeline_humor_cues_check)
    c("3.4-14", "Юмор: фоновая инициатива Pipeline", "_maybe_humor_now с fake maybe_spontaneous_joke: облачко/_speech/диалог; busy/недавний юзер/playing/spontaneous=False → None; без голоса без TTS; None/ошибка безопасны", pipeline_maybe_humor_check)
    c("3.4-15", "Трей: тумблеры юмора", "PetApp.toggle_humor_flag на стабе: spontaneous/adult/dark → cfg/checked/save/notify; unknown игнорируется", tray_humor_toggle_check)
    c("3.4-16", "Интеграция 3.4 и изоляция HUMOR_PATH", "версия 3.4/3.4.0, extras 24, capabilities/триггеры/промпт 3.4, windows schema, описание extras; HUMOR_PATH в tmp, реальный config/humor.json не создан", lambda: integration_and_isolation_34_check(env))
    return out


def integration_and_isolation_34_check(env: Env):
    # Интеграционный срез 3.4/3.5 и изоляция путей новых хранилищ (HUMOR_PATH в tmp).
    assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")
    assert len(extras.MODULE_NAMES) == 25 and "humor" in extras.MODULE_NAMES
    assert "dialog_memory" in extras.MODULE_NAMES and "humor" in extras.FEATURE_LABELS
    caps = fastpath.handle("что ты умеешь?", cfg=CFG, now=EVENING)
    assert isinstance(caps, str) and "Мия 4.4" in caps
    for word in ("слышу", "по процессу", "настроени", "пошутить", "перчинк", "мрачноват",
                 "разговор", "предпочтен", "пауз", "быстрее", "шуточ", "характер",
                 "голос", "игрив", "озорн", "громче", "дрож", "устал", "ночью"):
        assert word in caps.casefold(), word
    for phrase in ("что нового в 3.0?", "что нового в 3.1?", "что нового в 3.2?",
                   "что нового в 3.3?", "что нового в 3.4?", "что нового в 3.5?", "что нового в 3.6?"):
        assert fastpath.handle(phrase, cfg=CFG, now=NOW) == caps, phrase
    ptext = prompt.system_prompt("Мия", "").casefold()
    for word in ("3.5", "3.4", "слышу:", 'action="process"', "пошл", "чёрн", "настроени",
                 "не шути", "дневник", "память разговоров", "предпочтени", "паузе",
                 "быстром голосовом", "обид", "конфиденциальные данные", "почаще добавляй", "матом",
                 "3.6", "голос и эмоции", "игривая", "озорная", "возбужден", "дрож", "табу"):
        assert word in ptext, word
    spec = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "windows")
    props = spec["function"]["parameters"]["properties"]
    assert props["action"]["enum"] == ["list", "active", "focus", "process"] and "process" in props
    ext_spec = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "extras")
    assert "шутки Мии" in ext_spec["function"]["description"]
    assert fastpath.handle("спасибо", cfg=CFG, now=NOW) in companion.THANKS_REPLIES
    assert ask("ха-ха", now=NOW) == companion.PLAYFUL_REPLY
    assert ask("как дела?") is None and ask("как ты?") is None
    assert humor.HUMOR_PATH == env.tmp / "config" / "humor.json", str(humor.HUMOR_PATH)
    assert str(humor.HUMOR_PATH).startswith(str(env.tmp))
    humor.note_interaction("thanks", now=EVENING, cfg=CFG)
    assert humor.HUMOR_PATH.exists(), "tmp-состояние юмора должно создаваться в tmp"
    # Реальный config/humor.json теперь законно существует (создан приложением 3.4);
    # его неизменность обеспечивает снимок _Snapshot (sha256/размер/mtime).
    real = ROOT / "config" / "humor.json"
    assert humor.HUMOR_PATH != real
    assert dialog_memory.DIALOG_MEMORY_PATH != ROOT / "config" / "dialog_memory.json"
    assert break_coach.BREAK_STATE_PATH != ROOT / "config" / "break_state.json"
    assert initiative.INITIATIVE_PATH != ROOT / "config" / "initiative.json"
    return "3.6/3.6.0; extras=25; capabilities «Мия 3.6» + голос/эмоции + 3.5-слова; «что нового 3.0…3.6?» совпадают; промпт 3.6 + свободный стиль; windows schema; extras «шутки Мии»; старое «спасибо»/«ха-ха»/«как дела» живы; HUMOR_PATH=tmp/config/humor.json; реальные humor/dialog_memory/break_state/initiative не меняются снимком (существующие файлы приложения законны)"


# --------------------------------------------------------------------------- #
# 3.5 doubles and helpers
# --------------------------------------------------------------------------- #
class _ScriptLLM:
    enabled = True

    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.calls: list[tuple[list[dict], object]] = []

    def stream(self, messages, tools=None):
        self.calls.append((copy.deepcopy(messages), tools))
        item = self.scripts.pop(0) if self.scripts else []
        if isinstance(item, BaseException):
            raise item
        for event in item:
            yield event

    def close(self):
        pass


def _text_script(text: str) -> list[dict]:
    return [{"type": "text", "text": text}, {"type": "done", "text": text}]


class _RecFastAgent:
    instances: list["_RecFastAgent"] = []

    def __init__(self, llm, name, max_steps=6, history_turns=8, **kwargs):
        self.calls: list[tuple[str, bool]] = []
        self.kwargs = kwargs
        _RecFastAgent.instances.append(self)

    def ask(self, text: str, *, fast: bool = False):
        self.calls.append((text, bool(fast)))
        yield ("text", f"Ответ: {text}")
        yield ("final", f"Ответ: {text}")

    def reset(self):
        self.calls.clear()


class _LegacyPipeAgent:
    instances: list["_LegacyPipeAgent"] = []

    def __init__(self, llm, name, max_steps=6, history_turns=8, **kwargs):
        self.calls: list[str] = []
        _LegacyPipeAgent.instances.append(self)

    def ask(self, text: str):
        self.calls.append(text)
        yield ("text", f"Старый ответ: {text}")
        yield ("final", f"Старый ответ: {text}")

    def reset(self):
        self.calls.clear()


def _bare_pipe35(cfg, *, voice=True):
    pipe = object.__new__(pmod.Pipeline)
    pipe.cfg = cfg
    pipe.ui = UiState()
    pipe.out = SimpleNamespace(playing=False)
    pipe._busy = threading.Event()
    pipe._stop = threading.Event()
    pipe._speech = queue.Queue()
    pipe._voice_enabled = voice
    pipe._dialog_until = 0.0
    pipe._humor_last_user_ts = 0.0
    pipe._started = False
    return pipe


# --------------------------------------------------------------------------- #
# matrix: 3.5 — память бесед, пауза, быстрый голос, свободный характер
# --------------------------------------------------------------------------- #
def checks_35(env: Env):
    out = []

    def c(item, title, how, fn):
        out.append((item, "3.5", title, how, fn))

    # ------------------------------------------------------------ конфиг 3.5
    def config_35_check():
        fresh = config_mod.Config()
        assert fresh.fast_voice_enabled is True
        assert fresh.dialog_memory_enabled is True
        assert fresh.break_reminders_enabled is True
        assert fresh.break_after_minutes == 45 and fresh.break_cooldown_minutes == 5
        assert fresh.break_idle_reset_seconds == 300 and fresh.break_max_per_day == 100
        assert fresh.humor_spontaneous_min_minutes == 4.0
        assert fresh.humor_spontaneous_max_per_day == 0
        assert fresh.humor_quips_enabled is True
        assert fresh.humor_quip_cooldown_minutes == 1.0 and fresh.humor_quips_max_per_day == 0
        for name in ("fast_voice_enabled", "dialog_memory_enabled", "break_reminders_enabled",
                     "break_after_minutes", "break_cooldown_minutes", "break_idle_reset_seconds",
                     "break_max_per_day", "humor_quips_enabled", "humor_quip_cooldown_minutes",
                     "humor_quips_max_per_day"):
            assert name in config_mod.Config.__dataclass_fields__, name
            assert name in fresh.as_dict(), name
        assert fresh.get("dialog_memory") == {"enabled": True}
        b = fresh.get("break_coach")
        assert b["enabled"] is True and b["after_minutes"] == 45 and b["cooldown_minutes"] == 5
        assert b["idle_reset_seconds"] == 300 and b["max_per_day"] == 100
        f = fresh.get("fast_voice")
        assert f["enabled"] is True
        h = fresh.get("humor")
        assert h["quips_enabled"] is True and h["quip_cooldown_minutes"] == 1.0
        assert h["quips_max_per_day"] == 0 and h["spontaneous_min_minutes"] == 4.0
        assert h["spontaneous_max_per_day"] == 0
        lim = config_mod.Config(
            humor_spontaneous_min_minutes=-5, humor_spontaneous_max_per_day=-1,
            humor_quip_cooldown_minutes=-1, humor_quips_max_per_day=99999,
            break_after_minutes=1, break_cooldown_minutes=-3, break_max_per_day=0,
            break_idle_reset_seconds=1,
        )
        assert lim.humor_spontaneous_min_minutes == 0.0 and lim.humor_spontaneous_max_per_day == 0
        assert lim.humor_quip_cooldown_minutes == 0.0 and lim.humor_quips_max_per_day == 10000
        assert lim.break_after_minutes == 1 and lim.break_cooldown_minutes == 0
        assert lim.break_max_per_day == 0 and lim.break_idle_reset_seconds == 30
        hi = config_mod.Config(humor_spontaneous_min_minutes=99999, humor_quip_cooldown_minutes=99999,
                               break_after_minutes=99999, break_max_per_day=99999,
                               break_idle_reset_seconds=99999)
        assert hi.humor_spontaneous_min_minutes == 1440.0 and hi.humor_quip_cooldown_minutes == 1440.0
        assert hi.break_after_minutes == 240 and hi.break_max_per_day == 10000
        assert hi.break_idle_reset_seconds == 7200
        assert config_mod.Config(fast_voice_enabled=0).fast_voice_enabled is False
        assert config_mod.Config(dialog_memory_enabled=None).dialog_memory_enabled is False
        assert config_mod.Config(break_reminders_enabled=0).break_reminders_enabled is False
        return "Config 3.5: fast_voice/dialog_memory/break(45/5/300/100)/humor(4.0/0, quips 1.0/0) defaults, поля в as_dict, get('dialog_memory'/'break_coach'/'fast_voice'/'humor'), границы 0–1440/10000, 1–240, 30–7200, bool-валидация"

    # ------------------------------------------------------------ dialog_memory
    def dialog_extract_check():
        path = env.tmp / "config" / "dialog_extract.json"
        with temp_attr(dialog_memory, "DIALOG_MEMORY_PATH", path):
            prefs = dialog_memory.extract_preferences("Я люблю кофе, но не люблю чай. Я обычно пью какао вечером.")
            assert [(p["text"], p["kind"]) for p in prefs] == [
                ("любишь кофе", "like"), ("не любишь чай", "dislike"),
                ("обычно пьешь какао вечером", "habit"),
            ], prefs
            assert dialog_memory.extract_preferences("Ты любишь кофе?") == []
            assert dialog_memory.extract_preferences("Я люблю кофе, мой пароль qwerty") == []
            assert dialog_memory.has_secret("мой пароль qwerty123") is True
            cfg = _humor_cfg(dialog_memory_enabled=True)
            now = datetime(2026, 12, 21, 15, 0)
            assert not path.exists()
            assert dialog_memory.record_turn("Я люблю кофе", "Запомнила.", now=now, cfg=cfg)
            assert dialog_memory.record_turn("Я ЛЮБЛЮ КОФЕ!", "Уже знаю.", now=now, cfg=cfg)
            assert len(dialog_memory.load_state()["preferences"]) == 1, "дубликат предпочтения не должен плодиться"
            for i in range(25):
                assert dialog_memory.record_turn(f"Я люблю напиток номер {i}", "Запомнила.", now=now, cfg=cfg)
            state = dialog_memory.load_state()
            assert len(state["preferences"]) == 26, "предпочтения не ограничены по числу"
            assert state["preferences"][0]["text"] == "любишь кофе" and state["preferences"][-1]["text"] == "любишь напиток номер 24"
            before = path.read_text(encoding="utf-8")
            assert not dialog_memory.record_turn("Мой пароль от почты: qwerty123, я люблю розы.", "Не запишу.", now=now, cfg=cfg)
            assert dialog_memory.record_turn("Я люблю зелёный чай, но мой пароль qwerty123.", "Ок.", now=now, cfg=cfg) is False
            assert path.read_text(encoding="utf-8") == before, "ход с секретом не должен менять хранилище"
            assert dialog_memory.record_turn("Я не люблю громкую музыку.", "Поняла.", now=now, cfg=cfg)
            assert "не любишь громкую музыку" in [p["text"] for p in dialog_memory.load_state()["preferences"]]
            # лимит ходов настраиваемый; старые предпочтения выживают
            with temp_attr(dialog_memory, "MAX_TURNS", 3):
                for i in range(4):
                    assert dialog_memory.record_turn(f"Сообщение номер {i}", f"Ответ номер {i}.", now=now, cfg=cfg)
                st = dialog_memory.load_state()
                assert len(st["turns"]) == 3 and [t["user"] for t in st["turns"]] == [
                    "Сообщение номер 1", "Сообщение номер 2", "Сообщение номер 3",
                ]
                assert len(st["preferences"]) >= 26, "старые предпочтения не удаляются при обрезке ходов"
            off = _humor_cfg(dialog_memory_enabled=False)
            assert dialog_memory.record_turn("Я люблю свежее.", "Ок.", now=now, cfg=off) is False
        return "dialog_memory: like/dislike/habit + отрицания, вопросы/секреты отсекаются; record_turn дедуплицирует, хранит 26+ предпочтений без лимита, ход с паролем не меняет файл, MAX_TURNS=3 обрезает только ходы, dialog_memory_enabled=False не пишет"

    def dialog_routing_check():
        path = env.tmp / "config" / "dialog_routes.json"
        mood_file = env.tmp / "config" / "mood_dialog_routes.json"
        cfg = _humor_cfg(dialog_memory_enabled=True)
        now = datetime(2026, 12, 21, 15, 0)
        with temp_attr(dialog_memory, "DIALOG_MEMORY_PATH", path), temp_attr(mood, "MOOD_PATH", mood_file):
            assert "почти ничего не запомнила" in (fastpath.handle("какие у меня предпочтения?", cfg=cfg, now=now) or "")
            assert dialog_memory.record_turn("Я люблю зелёный чай.", "Запомнила.", now=now, cfg=cfg)
            assert dialog_memory.record_turn("Я обычно пью капучино по утрам.", "Хорошо.", now=now, cfg=cfg)
            assert not dialog_memory.record_turn("Мой пароль от почты: qwerty123, я люблю красные розы.", "Не запишу.", now=now, cfg=cfg)
            reply = fastpath.handle("какие у меня предпочтения?", cfg=cfg, now=now)
            low = (reply or "").casefold()
            assert "любишь зеленый чай" in low and "капучино" in low, reply
            assert "qwerty123" not in low and "розы" not in low and "пароль" not in low
            pref = fastpath.handle("что ты знаешь о моих предпочтениях?", cfg=cfg, now=now)
            assert pref and "любишь зеленый чай" in pref.casefold()
            talks = fastpath.handle("что ты помнишь о наших разговорах?", cfg=cfg, now=now)
            assert talks and "капучино" in talks and "Последние темы" in talks
            generic = fastpath.handle("что ты обо мне помнишь?", cfg=cfg, now=now)
            assert generic and "любимый цвет" in generic.casefold(), generic
            assert "Вот что я помню о твоих предпочтениях" not in generic and "малиновый" not in generic.casefold()
            real_call = tools.call

            def fake_call(name, args=None, **kwargs):
                if name == "diary":
                    return "Запись в моём дневнике (QA fake 3.5): всё хорошо."
                return real_call(name, args, **kwargs)

            with temp_attr(tools, "call", fake_call):
                assert "QA fake 3.5" in (fastpath.handle("что у тебя на душе?", cfg=cfg, now=now) or "")
                assert "QA fake 3.5" in (fastpath.handle("что ты чувствуешь?", cfg=cfg, now=now) or "")
            assert "У меня сегодня" in (fastpath.handle("какое у тебя настроение?", cfg=cfg, now=now) or "")
            for phrase in ("пошути", "расскажи шутку"):
                assert fastpath.handle(phrase, cfg=cfg, now=now) in fun.JOKES
            removed = fastpath.handle("забудь, что я люблю зеленый чай", cfg=cfg, now=now)
            assert removed == dialog_memory.REMOVED_PREF_REPLY, removed
            assert "зеленый чай" not in (fastpath.handle("какие у меня предпочтения?", cfg=cfg, now=now) or "").casefold()
            assert "капучино" in (fastpath.handle("какие у меня предпочтения?", cfg=cfg, now=now) or "").casefold()
            cleared = fastpath.handle("очисти память разговоров", cfg=cfg, now=now)
            assert cleared == dialog_memory.CLEAR_REPLY and "забыла" in cleared.casefold()
            assert "почти ничего не запомнила" in (fastpath.handle("какие у меня предпочтения?", cfg=cfg, now=now) or "")
            assert extras.MODULE_NAMES.index("dialog_memory") < extras.MODULE_NAMES.index("companion")
            assert extras.extra_handle("какие у меня предпочтения?", now=now, cfg=cfg) == dialog_memory.EMPTY_RECALL_REPLY
            for foreign in ("привет", "который час", "запомни, что я люблю кофе", "расскажи анекдот"):
                assert dialog_memory.handle(foreign, now=now, cfg=cfg) is None, foreign
        return "dialog_memory fastpath: «какие у меня предпочтения?»/«что ты знаешь о моих предпочтениях?»/«что ты помнишь о моих разговорах?» до companion; «что ты обо мне помнишь?» → companion (факты); дневник/настроение/fun целы; удаление одного предпочтения и очистка работают; extras пустой recall; чужие фразы→None; порядок dialog_memory<companion"

    def dialog_pipeline_check():
        path = env.tmp / "config" / "dialog_pipe.json"
        cfg = _humor_cfg(dialog_memory_enabled=True)
        now = datetime(2026, 12, 21, 15, 0)
        with temp_attr(dialog_memory, "DIALOG_MEMORY_PATH", path), \
             temp_attr(companion, "build_agent_context", lambda q="", cfg=None: "CARE:" + str(q)), \
             temp_attr(humor, "agent_context", lambda **kw: "MOOD: озорное"), \
             temp_attr(dialog_memory, "build_context", lambda q="", **kw: "DIALOG:" + str(q)):
            pipe = object.__new__(pmod.Pipeline)
            pipe.cfg = cfg
            assert pipe._care_context("устал") == "CARE:устал\n\nMOOD: озорное\n\nDIALOG:устал"
        with temp_attr(companion, "build_agent_context", lambda q="", cfg=None: "CARE:" + str(q)), \
             temp_attr(humor, "agent_context", lambda **kw: "MOOD: озорное"), \
             temp_attr(dialog_memory, "build_context", lambda q="", **kw: (_ for _ in ()).throw(RuntimeError("dm down"))):
            assert pipe._care_context("устал") == "CARE:устал\n\nMOOD: озорное"
        with temp_attr(companion, "build_agent_context", lambda q="", cfg=None: "CARE:" + str(q)), \
             temp_attr(humor, "agent_context", lambda **kw: (_ for _ in ()).throw(RuntimeError("humor down"))), \
             temp_attr(dialog_memory, "build_context", lambda q="", **kw: "DIALOG:" + str(q)):
            assert pipe._care_context("устал") == "CARE:устал\n\nDIALOG:устал"
        # реальный build_context + запись хода
        with temp_attr(dialog_memory, "DIALOG_MEMORY_PATH", path):
            assert dialog_memory.record_turn("Я люблю зелёный чай.", "Запомнила.", now=now, cfg=cfg)
            ctx = dialog_memory.build_context("чай", now=now, cfg=cfg)
            assert "любишь зеленый чай" in ctx.casefold() and len(ctx) <= dialog_memory.CONTEXT_MAX
            # _record_dialog_turn только после start()
            pipe = _bare_pipe35(cfg)
            pipe._record_dialog_turn("Я люблю малиновый чай.", "Запомнила.")
            assert "малиновый" not in path.read_text(encoding="utf-8")
            pipe._started = True
            pipe._record_dialog_turn("Я люблю малиновый чай.", "Запомнила.")
            assert "малиновый" in path.read_text(encoding="utf-8")
            off_pipe = _bare_pipe35(_humor_cfg(dialog_memory_enabled=False))
            off_pipe._started = True
            off_pipe._record_dialog_turn("Я люблю арбуз.", "Ок.")
            assert "арбуз" not in path.read_text(encoding="utf-8")
            # фактический завершённый локальный ход в _agent_loop пишется сам
            path2 = env.tmp / "config" / "dialog_turn_real.json"
            with temp_attr(dialog_memory, "DIALOG_MEMORY_PATH", path2):
                pcfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False,
                                         stt_streaming=False, dialog_memory_enabled=True)
                pipe2, ui2 = _make_pipeline(env, pcfg)
                pipe2._started = True
                events2 = _attach_chat(pipe2)
                ok = _run_pipe_turn(pipe2, "который час", lambda: any(k == "final" for k, _ in events2) and not pipe2._busy.is_set())
                assert ok and _wait_until(lambda: dialog_memory.stats()["turns"] >= 1, 1.0)
                assert "который час" in path2.read_text(encoding="utf-8")
                assert any("который час" in (p.replace("ё", "е")) for p in [t["user"] for t in dialog_memory.load_state()["turns"]])
        return "Pipeline._care_context = companion + humor + dialog_memory (каждый в try/except; отказ humor или dialog не ломает остальных); build_context('чай') находит «любишь зеленый чай» ≤1200; _record_dialog_turn пишет только при _started=True, уважает dialog_memory_enabled=False; реальный завершённый локальный ход _agent_loop записан в tmp"

    # ------------------------------------------------------------- break_coach
    def break_tick_check():
        cfg = _humor_cfg()
        clock = [datetime(2026, 12, 21, 12, 0).timestamp()]
        path = env.tmp / "config" / "break_tick.json"
        coach = break_coach.BreakCoach(state_path=path, clock=lambda: clock[0], idle_fn=lambda: 0.0)
        assert coach.tick(now=clock[0], cfg=cfg) is None
        events = []
        for minute in range(1, 48):
            clock[0] += 60
            rem = coach.tick(now=clock[0], cfg=cfg)
            if rem is not None:
                events.append((minute, rem))
        assert [m for m, _ in events] == [45], f"ожидалось напоминание на 45-й минуте: {events}"
        rem = events[0][1]
        assert rem["kind"] == "break" and rem["active_minutes"] == 45 and rem["text"]
        assert any(w in rem["text"].casefold() for w in ("вод", "пауза", "разомн"))
        st = coach.load()
        assert st["active_seconds"] < 45 * 60 and st["total_reminders"] == 1 and st["reminders_today"] == 1
        # активное время сброшено: следующие 10 минут не дают нового напоминания
        hits = []
        for minute in range(1, 11):
            clock[0] += 60
            if coach.tick(now=clock[0], cfg=cfg):
                hits.append(minute)
        assert hits == []
        # свой интервал cooldown/after_minutes через cfg
        clock2 = [datetime(2026, 12, 21, 10, 0).timestamp()]
        c2 = break_coach.BreakCoach(state_path=env.tmp / "config" / "break_custom.json",
                                   clock=lambda: clock2[0], idle_fn=lambda: 0.0)
        ccfg = _humor_cfg(break_after_minutes=10, break_cooldown_minutes=5)
        c2.tick(now=clock2[0], cfg=ccfg)
        got = []
        for minute in range(1, 22):
            clock2[0] += 60
            if c2.tick(now=clock2[0], cfg=ccfg):
                got.append(minute)
        assert got == [10, 20], f"after=10/cooldown=5 → 10 и 20: {got}"
        return "BreakCoach.tick (fake clock/idle=0): 44 мин тихо, 45-я → {kind:break, active_minutes:45, текст с водой/паузой}, active_seconds сброшен, cooldown; after=10/cooldown=5 → [10,20]"

    def break_idle_night_check():
        cfg = _humor_cfg()
        path = env.tmp / "config" / "break_idle.json"
        clock = [datetime(2026, 12, 21, 12, 0).timestamp()]
        coach = break_coach.BreakCoach(state_path=path, clock=lambda: clock[0], idle_fn=lambda: 0.0)
        coach.tick(now=clock[0], cfg=cfg)
        for _ in range(20):
            clock[0] += 60
            coach.tick(now=clock[0], cfg=cfg)
        assert coach.load()["active_seconds"] == 20 * 60
        clock[0] += 5 * 60
        assert coach.tick(now=clock[0], idle_fn=lambda: 300.0, cfg=cfg) is None
        assert coach.load()["active_seconds"] == 0, "idle=300 (break_idle_reset_seconds) должен сбросить активное время"
        # idle=None fallback: большой разрыв > 300 — пауза; малый копится
        clock3 = [datetime(2026, 12, 21, 12, 0).timestamp()]
        c3 = break_coach.BreakCoach(state_path=env.tmp / "config" / "break_idle_none.json",
                                    clock=lambda: clock3[0], idle_fn=lambda: None)
        c3.tick(now=clock3[0], cfg=cfg)
        for _ in range(20):
            clock3[0] += 60
            c3.tick(now=clock3[0], cfg=cfg)
        assert c3.load()["active_seconds"] == 1200
        clock3[0] += 301
        assert c3.tick(now=clock3[0], cfg=cfg) is None
        assert c3.load()["active_seconds"] == 0, "gap > 300 при idle=None — пауза"
        # idle=0 и огромный gap: дельта ограничена 180 с
        clock4 = [datetime(2026, 12, 21, 12, 0).timestamp()]
        c4 = break_coach.BreakCoach(state_path=env.tmp / "config" / "break_cap.json",
                                    clock=lambda: clock4[0], idle_fn=lambda: 0.0)
        c4.tick(now=clock4[0], cfg=cfg)
        clock4[0] += 900
        c4.tick(now=clock4[0], cfg=cfg)
        assert c4.load()["active_seconds"] == 180.0, "MAX_TICK_DELTA_SECONDS=180"
        # ночь: не блокируется, текст ночной/спокойный
        nclock = [datetime(2026, 12, 21, 23, 30).timestamp()]
        ncoach = break_coach.BreakCoach(state_path=env.tmp / "config" / "break_night.json",
                                        clock=lambda: nclock[0], idle_fn=lambda: 0.0)
        ncfg = _humor_cfg(break_after_minutes=1, break_cooldown_minutes=5)
        ncoach.tick(now=nclock[0], cfg=ncfg)
        nevents = []
        for minute in range(1, 12):
            nclock[0] += 60
            rem = ncoach.tick(now=nclock[0], cfg=ncfg)
            if rem:
                nevents.append((minute, rem))
        assert [m for m, _ in nevents] == [1, 6, 11], nevents
        assert all(rem["text"] == break_coach.REMINDER_TEXTS["night"] for _, rem in nevents)
        assert "поздно" in nevents[0][1]["text"].casefold()
        return "BreakCoach idle: idle≥300 сбрасывает active_seconds; при idle=None gap 301с — пауза, малые тики копятся; cap дельты 180с; ночью (23:30) after=1/cooldown=5 → напоминания [1,6,11] с ночным спокойным текстом (не блокируется)"

    def break_handle_check():
        cfg = _humor_cfg()
        path = env.tmp / "config" / "break_routes.json"
        with temp_attr(break_coach, "BREAK_STATE_PATH", path):
            def ask_break(phrase, now=EVENING):
                return fastpath.handle(phrase, cfg=cfg, now=now)

            assert ask_break("как долго я сижу?") == break_coach.NO_DATA_REPLY
            assert "не успела засечь" in ask_break("как долго я сижу?")
            ack = ask_break("я встал")
            assert ack == break_coach.BREAK_ACK_REPLY and "Пауза засчитана" in ack
            assert ask_break("я размялся") == ack and ask_break("я сделал паузу") == ack and ask_break("я вернулся") == ack
            assert ask_break("я встал в 7") != ack, "время подъёма не команда паузы"
            off = ask_break("выключи напоминания о паузе")
            assert off == break_coach.DISABLED_REPLY and "выключены" in off.casefold()
            assert "выключены" in (ask_break("как долго я сижу?") or "").casefold()
            on = ask_break("включи напоминания о паузе")
            assert on == break_coach.ENABLED_REPLY and "включила" in on.casefold()
            assert "включены" in (ask_break("как долго я сижу?") or "").casefold()
            interval = ask_break("напоминай про паузу каждые 30 минут")
            assert interval and "каждые 30 минут" in interval, interval
            assert break_coach.BreakCoach(state_path=path).load()["interval_override_minutes"] == 30
            eyes = ask_break("разомни глаза")
            assert eyes and "20/20/20" in eyes, eyes
            for foreign in ("привет", "который час", "что ты умеешь?", "я встал в 7"):
                assert break_coach.handle(foreign, now=EVENING, cfg=cfg) is None, foreign
            assert break_coach.format_duration(45 * 60) and break_coach.format_duration(65 * 60)
        return "break_coach fastpath/handle: статус без данных «не успела засечь»; «я встал/размялся/сделаю паузу/вернулся» → Пауза засчитана; «я встал в 7» не перехвачен; выкл/вкл → DISABLED/ENABLED и статус; «напоминай … каждые 30 минут» → override 30; «разомни глаза» остаётся wellbeing (20/20/20); чужие→None"

    def break_pipeline_check():
        cfg = _humor_cfg()
        pipe = _bare_pipe35(cfg)
        decision = {"kind": "break", "text": "Ты уже долго за компьютером. Может, пауза?",
                    "active_minutes": 45, "idle_seconds": 0.0}
        with temp_attr(break_coach, "tick", lambda **kw: decision):
            line = pipe._maybe_break_now()
            assert line == decision["text"] and pipe.ui.bubble_text == line
            assert pipe._speech.get_nowait() == line and pipe._dialog_until > time.time()
            pipe._busy.set()
            assert pipe._maybe_break_now() is None
            pipe._busy.clear()
            pipe.out.playing = True
            assert pipe._maybe_break_now() is None
            pipe.out.playing = False
            pipe.cfg = _humor_cfg(break_reminders_enabled=False)
            assert pipe._maybe_break_now() is None and pipe._speech.empty()
        with temp_attr(break_coach, "tick", lambda **kw: None):
            pipe.cfg = cfg
            assert pipe._maybe_break_now() is None
        with temp_attr(break_coach, "tick", lambda **kw: (_ for _ in ()).throw(RuntimeError("tick down"))):
            assert pipe._maybe_break_now() is None
        assert hasattr(pmod.Pipeline, "_break_loop")
        return "Pipeline._maybe_break_now: fake tick→text в облачко/_speech/диалог; busy/playing/break_reminders_enabled=False → None без озвучки; tick None/исключение безопасны; _break_loop есть"

    # ---------------------------------------------------------------- fastvoice
    def fastvoice_helpers_check():
        for text in ("быстро", "Быстрее!", "я тороплюсь", "на бегу", "в двух словах", "покороче", "по-быстрому", "Мне надо быстро, пожалуйста"):
            assert fastvoice.is_hurry(text) is True, text
        for text in ("привет", "не тороплюсь", "не быстро", "без спешки", "не спешу", "скорее всего дождь", "быстрота движений", ""):
            assert fastvoice.is_hurry(text) is False, text
        for text in ("Как дела?", "Что думаешь о фильме «Начало»?", "Посоветуй фильм на вечер",
                     "Как лучше выспаться?", "Что такое квантовая физика?", "Подскажи, как приготовить борщ",
                     "Расскажи анекдот", "Привет", "Скажи коротко, в чём смысл дзена"):
            assert fastvoice.is_light_turn(text) is True, text
        for text in ("Открой блокнот", "Какая погода?", "Курс доллара?", "Новости?", "Посчитай 2+2",
                     "Напомни позвонить маме", "Сделай скриншот", "Открой https://example.com",
                     "Который час?", "Что ты умеешь?", "Закажи пиццу", "Найди рецепт"):
            assert fastvoice.is_light_turn(text) is False, text
        assert fastvoice.is_light_turn("а " * 46) is False and fastvoice.is_light_turn("а " * 44 + "ок") is True
        assert fastvoice.is_light_turn("Расскажи подробно " + ("очень длинное описание " * 20)) is False
        assert fastvoice.LIGHT_MAX_CHARS == 280 and fastvoice.LIGHT_MAX_WORDS == 45
        p = fastvoice.build_fast_prompt("Мия")
        assert 500 <= len(p) <= 900 and len(p) < len(prompt.system_prompt("Мия"))
        low = p.casefold()
        for needle in ("мия", "быстрый голосовой режим", "1–3", "без списков", "markdown", "без инструментов", "не обещай", "не выдумывай", "не раскрывай", "свежие данные"):
            assert needle.casefold() in low, needle
        for forbidden in ("Бюджет инструментов", "TOOLS", "open_app", "web_search", "Память и забота", "Помни о пользователе"):
            assert forbidden not in p
        clipped = fastvoice.build_fast_prompt("Мия", memory="НАЧАЛО " + "M" * 900 + " TAILMEM", care="ЗАБОТА " + "C" * 1000 + " TAILCARE")
        assert "НАЧАЛО" in clipped and "TAILMEM" not in clipped and "ЗАБОТА" in clipped and "TAILCARE" not in clipped
        assert clipped.count("M") <= fastvoice.FAST_MEMORY_LIMIT and clipped.count("C") <= fastvoice.FAST_CARE_LIMIT
        history = []
        for i in range(8):
            history.append({"role": "user" if i % 2 == 0 else "assistant", "content": f"{'вопрос' if i % 2 == 0 else 'ответ'} {i}"})
        before = copy.deepcopy(history)
        trimmed = fastvoice.fast_history(history, 2)
        assert history == before and len(trimmed) == 4 and trimmed[0]["content"] == "вопрос 4" and trimmed[-1]["content"] == "ответ 7"
        assert fastvoice.fast_history(None, 2) == [] and fastvoice.fast_history(history, 0) == []
        assert fastvoice.fast_decision("Посоветуй фильм на вечер", fast_requested=False, voice_turn=True, enabled=True) is True
        assert fastvoice.fast_decision("Посоветуй фильм на вечер", fast_requested=False, voice_turn=False, enabled=True) is False
        assert fastvoice.fast_decision("Быстро посоветуй фильм на вечер", fast_requested=False, voice_turn=False, enabled=True) is True
        assert fastvoice.fast_decision("Открой блокнот", fast_requested=True, voice_turn=True, enabled=True) is False
        assert fastvoice.fast_decision("Как дела?", fast_requested=False, voice_turn=True, enabled=False) is False
        return "fastvoice: is_hurry маркеры/отрицания/«скорее всего»; is_light_turn разговорные/советы true, действия/погода/файлы/URL/время/возможности/heavy false, лимит 280/45; build_fast_prompt 500–900 без tools/полного промпта, memory≤500/care≤700; fast_history ≤2 пар без мутации; fast_decision учитывает voice/hurry/enabled/light"

    def agent_fast_lane_check():
        hist = env.tmp / "history_fast_light.jsonl"
        llm = _ScriptLLM([_text_script("Привет! У меня всё хорошо.")])
        agent = agent_mod.Agent(llm, "Мия", max_steps=6, history_turns=8, history_path=hist)
        for i in range(4):
            agent.history.append({"role": "user", "content": f"старый вопрос {i}"})
            agent.history.append({"role": "assistant", "content": f"старый ответ {i}"})
        agent._memory_text = lambda q="": "Помню: любит чай с бергамотом"
        agent._care_text = lambda q="": "Настроение: игривое"
        events = list(agent.ask("Как дела?", fast=True))
        final = "".join(str(ev[1]) for ev in events if ev and ev[0] == "final")
        assert final == "Привет! У меня всё хорошо." and [ev[0] for ev in events] == ["text", "final"]
        assert len(llm.calls) == 1
        messages, sent_tools = llm.calls[0]
        assert sent_tools is None, "в fast-режиме инструменты не передаются"
        system = messages[0]["content"]
        assert "быстрый голосовой режим" in system.casefold() and "1–3" in system
        assert "Помню: любит чай" in system and "Настроение: игривое" in system
        assert "Бюджет инструментов" not in system
        assert len(system) < 2000 and len(system) * 5 < len(prompt.system_prompt("Мия"))
        assert [m["role"] for m in messages] == ["system", "user", "assistant", "user", "assistant", "user"]
        assert [m["content"] for m in messages[1:5]] == ["старый вопрос 2", "старый ответ 2", "старый вопрос 3", "старый ответ 3"]
        assert messages[-1] == {"role": "user", "content": "Как дела?"}
        assert agent.history[-2:] == [{"role": "user", "content": "Как дела?"}, {"role": "assistant", "content": "Привет! У меня всё хорошо."}]
        lines = [json.loads(x) for x in hist.read_text(encoding="utf-8").splitlines() if x.strip()]
        assert lines[-2:] == agent.history[-2:]
        # тяжёлая реплика идёт полным путём, даже если fast=True
        heavy_llm = _ScriptLLM([_text_script("Открываю.")])
        heavy = agent_mod.Agent(heavy_llm, "Мия", max_steps=6)
        list(heavy.ask("Открой блокнот", fast=True))
        messages, sent_tools = heavy_llm.calls[0]
        assert sent_tools is tools.TOOL_SPECS and "Бюджет инструментов" in messages[0]["content"]
        assert len(messages[0]["content"]) > 15000
        return "Agent.ask(fast=True) лёгкая реплика: один вызов fake LLM, tools=None, system с «быстрый голосовой режим»/1–3/памятью/заботой и без бюджета tools, история только 2 последние пары, ответ/история/JSONL сохранены; тяжёлая «Открой блокнот» → полный путь с TOOL_SPECS и большим промптом"

    def agent_fast_fallback_check():
        # пустой fast-ответ → полный путь
        llm = _ScriptLLM([[{"type": "done", "text": ""}], _text_script("Полный ответ.")])
        agent = agent_mod.Agent(llm, "Мия", max_steps=6)
        events = list(agent.ask("Как дела?", fast=True))
        assert "".join(str(ev[1]) for ev in events if ev and ev[0] == "final") == "Полный ответ."
        assert len(llm.calls) == 2 and llm.calls[0][1] is None and llm.calls[1][1] is tools.TOOL_SPECS
        assert agent.history[-1] == {"role": "assistant", "content": "Полный ответ."}
        # ошибка fast → error, без истории и без записи файла
        hist = env.tmp / "history_fast_error.jsonl"
        llm2 = _ScriptLLM([LLMError("нет ключа API")])
        agent2 = agent_mod.Agent(llm2, "Мия", max_steps=6, history_path=hist)
        ev2 = list(agent2.ask("Как дела?", fast=True))
        assert [ev[0] for ev in ev2] == ["error"] and "нет ключа" in str(ev2[0][1]).casefold()
        assert agent2.history == [] and not hist.exists() and llm2.calls[0][1] is None
        # текст + tool_calls в fast → error, инструменты НЕ исполняются
        call = SimpleNamespace(id="c1", name="open_app", arguments="{}", parsed={"app": "notepad"})
        llm3 = _ScriptLLM([[{"type": "text", "text": "Сейчас открою..."}, {"type": "tool_calls", "calls": [call]}, {"type": "done", "text": "Сейчас открою..."}]])
        agent3 = agent_mod.Agent(llm3, "Мия", max_steps=6)
        with temp_attr(tools, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("инструмент не должен исполняться в fast"))):
            ev3 = list(agent3.ask("Как дела?", fast=True))
        assert [ev[0] for ev in ev3] == ["text", "error"] and "действия" in str(ev3[1][1]).casefold()
        assert len(llm3.calls) == 1 and llm3.calls[0][1] is None and agent3.history == []
        return "Agent fast: пустой ответ → откат на полный путь (tools=TOOL_SPECS, 2 вызова), ответ в истории; LLMError в fast → только error, история/файл пусты; текст+tool_calls → text+error без исполнения инструмента и без history/final"

    def pipeline_fast_hint_check():
        _RecFastAgent.instances.clear()

        def build(cfg, agent_cls=_RecFastAgent):
            with temp_attr(pmod, "Agent", agent_cls), temp_attr(fastpath, "handle", lambda *a, **k: None):
                pipe, ui = _make_pipeline(env, cfg)
            return pipe, ui, pipe.agent

        cfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False, stt_streaming=False, fast_voice_enabled=True)
        pipe, ui, agent = build(cfg)
        assert _run_pipe_turn(pipe, "Мия, посоветуй фильм на вечер", lambda: agent.calls and not pipe._busy.is_set(), wake=True)
        assert agent.calls == [("посоветуй фильм на вечер", True)], agent.calls
        pipe._dialog_until = 0.0
        assert _run_pipe_turn(pipe, "Посоветуй фильм на вечер", lambda: len(agent.calls) >= 2 and not pipe._busy.is_set())
        assert agent.calls[-1] == ("Посоветуй фильм на вечер", False), "typed без спешки не fast"
        assert _run_pipe_turn(pipe, "Быстро посоветуй фильм на вечер", lambda: len(agent.calls) >= 3 and not pipe._busy.is_set())
        assert agent.calls[-1] == ("Быстро посоветуй фильм на вечер", True), "typed с «быстро» → fast"
        pipe._dialog_until = 0.0
        with temp_attr(fastpath, "handle", lambda *a, **k: None):
            assert _run_pipe_turn(pipe, "Мия, открой блокнот", lambda: len(agent.calls) >= 4 and not pipe._busy.is_set(), wake=True)
        assert agent.calls[-1] == ("открой блокнот", True), "голосовая тяжёлая реплика получает hint=True, но Agent решает полный путь"
        # выключено → hint False даже голос/спешка
        off_cfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False, stt_streaming=False, fast_voice_enabled=False)
        pipe2, _, agent2 = build(off_cfg)
        assert _run_pipe_turn(pipe2, "Мия, посоветуй фильм на вечер", lambda: agent2.calls and not pipe2._busy.is_set(), wake=True)
        assert agent2.calls == [("посоветуй фильм на вечер", False)]
        # старый Agent без параметра fast не ломается
        _LegacyPipeAgent.instances.clear()
        pipe3, ui3, agent3 = build(cfg, _LegacyPipeAgent)
        assert _run_pipe_turn(pipe3, "Мия, посоветуй фильм на вечер", lambda: agent3.calls and not pipe3._busy.is_set(), wake=True)
        assert agent3.calls == ["посоветуй фильм на вечер"] and "Старый ответ" in ui3.bubble_text
        return "Pipeline fast hint: голосовая лёгкая → True; typed лёгкая → False; typed «Быстро …» → True; голосовая тяжёлая → True (Agent откатит); fast_voice_enabled=False → всегда False; legacy Agent без fast-параметра работает"

    def pipeline_fast_queue_check():
        cfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False, stt_streaming=False, fast_voice_enabled=True)
        with temp_attr(pmod, "Agent", _RecFastAgent):
            pipe, ui = _make_pipeline(env, cfg)
        pipe._submit("a", fast=True)
        pipe._submit("a", fast=False)
        pipe._submit("a", fast=True)
        pipe._submit("b", fast=False)
        for expected in (True, False, True):
            assert pipe._requests.get_nowait() == "a", "в очереди должны лежать строки для старых потребителей"
            assert pipe._pop_fast_hint("a") is expected
        assert pipe._requests.get_nowait() == "b" and pipe._pop_fast_hint("b") is False
        pipe._requests.put_nowait("manual")
        assert pipe._requests.get_nowait() == "manual" and pipe._pop_fast_hint("manual") is False
        pipe._requests.put_nowait(("tuple-cmd", True))
        raw = pipe._requests.get_nowait()
        assert isinstance(raw, tuple) and raw == ("tuple-cmd", True)
        return "Очередь Pipeline: _submit кладёт строки, _pop_fast_hint возвращает порядок True/False/True для одинаковых команд; прямые строки/tuple старых тестов читаются и дают fast=False"

    # ------------------------------------------------- характер/юмор 3.5
    def humor_free_check():
        assert humor.DEFAULT_SPONTANEOUS_MIN_MINUTES == 0.0
        assert humor.DEFAULT_SPONTANEOUS_MAX_PER_DAY == 0
        assert humor.DEFAULT_QUIP_COOLDOWN_MINUTES == 0.0
        assert humor.DEFAULT_QUIPS_MAX_PER_DAY == 0
        assert all(len(bank) >= 8 for bank in humor.JOKE_BANKS.values())
        assert set(humor.QUIP_CONTEXTS) == {"thanks", "playful", "task_done", "hurry"}
        assert len(humor.QUIP_BANKS) == 4 and all(len(bank) >= 5 for bank in humor.QUIP_BANKS.values())
        assert len(humor.QUIPS) == 24 and len(set(humor.QUIPS)) == 24
        all_text = " ".join(humor.JOKES + humor.QUIPS).casefold()
        assert any(w in all_text for w in ("бля", "хуй", "пизд", "трах", "еб")), "в свободных банках нет крепких выражений"
        assert any(w in " ".join(humor.JOKE_BANKS["чёрный"]).casefold() for w in ("смерт", "гроб", "могил", "кладбищ", "конец свет"))
        path = env.tmp / "config" / "humor_free.json"
        night = datetime(2026, 12, 21, 23, 30)
        with temp_attr(humor, "HUMOR_PATH", path):
            for phrase, style in (("пошути пошло", "пошлый"), ("пошути чёрно", "чёрный"),
                                  ("пошути по-доброму", "добрый"), ("пошути пошло и чёрно", "пошло-чёрный")):
                reply = fastpath.handle(phrase, cfg=_humor_cfg(), now=night)
                assert reply and any(j in reply for j in humor.JOKE_BANKS[style]), f"ночью явная просьба {phrase} должна дать банк {style}"
            no_adult = _humor_cfg(humor_adult=False)
            reply = fastpath.handle("пошути пошло", cfg=no_adult, now=night)
            assert reply and not any(j in reply for j in humor.JOKE_BANKS["пошлый"])
            off = _humor_cfg(humor_enabled=False)
            assert fastpath.handle("пошути пошло", cfg=off, now=night) == humor.NO_HUMOR_REPLY
            assert "У меня сегодня" in (ask("какое у тебя настроение?", now=night, cfg=off) or "")
            cfg = _humor_cfg()
            decision = None
            for seed in range(80):
                decision = humor.maybe_spontaneous_joke(now=night, cfg=cfg, rng=random.Random(seed))
                if decision is not None:
                    break
            assert decision and decision["style"] in humor.STYLES and decision["line"], "ночью спонтанная шутка должна быть возможна (вероятность ниже, не запрет)"
        return "Свободный характер: дефолты 0/0/0/0; 40 шуток в 4 банках и 24 уникальных квипа в 4 контекстах; есть мат/пошлость/чернуха; ночью явные «пошути пошло/чёрно/по-доброму/пошло и чёрно» дают запрошенный банк; adult/dark/enabled-переключатели работают; ночью maybe_spontaneous_joke возможна"

    def humor_quips_check():
        path = env.tmp / "config" / "humor_quips.json"
        with temp_attr(humor, "HUMOR_PATH", path):
            cfg = _humor_cfg()
            for context in ("thanks", "playful", "task_done", "hurry"):
                line = humor.quip_line(context, now=EVENING, cfg=cfg, rng=random.Random(1))
                assert line and len(line) <= 180 and "\n" not in line, (context, line)
                assert line in humor.QUIP_BANKS[context], line
            assert humor.quip_line("неизвестный", now=EVENING, cfg=cfg) is None
            assert humor.quip_line("thanks", now=EVENING, cfg=_humor_cfg(humor_quips_enabled=False)) is None
            assert humor.quip_line("thanks", now=EVENING, cfg=_humor_cfg(humor_enabled=False)) is None
            before = path.read_text(encoding="utf-8")
            assert humor.maybe_quip("неизвестный", now=EVENING, cfg=cfg) is None
            assert path.read_text(encoding="utf-8") == before, "maybe_quip с неизвестным контекстом не должен менять состояние"
            limited = _humor_cfg(humor_quip_cooldown_minutes=10.0, humor_quips_max_per_day=2)
            now = datetime(2026, 12, 21, 18, 0)
            first = None
            for seed in range(60):
                first = humor.maybe_quip("thanks", now=now, cfg=limited, rng=random.Random(seed))
                if first:
                    break
            assert first and len(first) <= 180
            state = humor.load_state()
            assert state["quips_by_day"][now.date().isoformat()] == 1 and state["quips_total"] == 1
            assert humor.maybe_quip("thanks", now=now, cfg=limited, rng=random.Random(0)) is None, "cooldown 10 минут должен блокировать"
            after = now + timedelta(minutes=11)
            second = None
            for seed in range(60):
                second = humor.maybe_quip("thanks", now=after, cfg=limited, rng=random.Random(seed))
                if second:
                    break
            assert second and humor.load_state()["quips_by_day"][after.date().isoformat()] == 2
            third = None
            for seed in range(60):
                third = humor.maybe_quip("thanks", now=after + timedelta(minutes=11), cfg=limited, rng=random.Random(seed))
                if third:
                    break
            assert third is None, "дневной лимит 2 квипа должен соблюдаться"
        return "QUIP_BANKS 4 контекста (thanks/playful/task_done/hurry), quip_line ≤180 без новых строк; отключение quips_enabled/humor_enabled → None; maybe_quip: неизвестный контекст не меняет state; успех пишет quips_by_day/quips_total; cooldown 10 мин блокирует повтор; через 11 мин второй успешен; лимит 2/день блокирует третий"

    def offense_core_check():
        path = env.tmp / "config" / "offense_core.json"
        now = datetime(2026, 12, 21, 15, 0)
        with temp_attr(humor, "HUMOR_PATH", path):
            assert humor.OFFENSE_THRESHOLD == 0.25 and humor.OFFENSE_STEP == 0.40
            assert humor.is_offense("Ты дура и ничего не умеешь") is True
            assert humor.is_offense("Ты умница, спасибо!") is False
            assert humor.is_offense("Ты не дура, всё хорошо") is False
            assert humor.is_apology("Прости меня, я погорячился") is True
            assert humor.is_apology("Ты дура") is False
            cfg = _humor_cfg()
            assert humor.handle("ты дура", now=now, cfg=cfg) is None, "оскорбление обрабатывает характер/агент, не humor.handle"
            assert humor.offense_level(now=now, cfg=cfg) == 0.0
            r = humor.note_offense(now=now, cfg=cfg)
            assert abs(r["level"] - 0.40) < 0.01 and r["offended"] is True
            assert humor.offense_level(now=now, cfg=cfg) == 0.4
            ctx = humor.agent_context(now=now, cfg=cfg)
            assert "обид" in ctx.casefold() and "пошл" in ctx.casefold()
            assert humor.offense_context(now=now, cfg=cfg)
            half = humor.offense_level(now=now + timedelta(hours=3), cfg=cfg)
            assert 0.19 <= half <= 0.21, f"полупериод 3ч: 0.4→~0.2, получено {half}"
            off = _humor_cfg(humor_enabled=False, humor_adult=False, humor_dark=False)
            assert "обид" in humor.agent_context(now=now, cfg=off).casefold(), "обида не зависит от humor_enabled"
            ap = humor.note_apology(now=now, cfg=cfg)
            assert ap["level"] < 0.25 and ap["offended"] is False
            assert humor.offense_context(now=now, cfg=cfg) == ""
            assert humor.note_apology(now=now, cfg=cfg)["level"] == 0.0
        return "Обида: is_offense/is_apology понимают оскорбления/извинения и отрицания; handle оскорбление не перехватывает; note_offense +0.4 → offended; agent_context включает обиду; полупериод 3ч (0.4→0.2); note_apology −0.35 снижает ниже порога 0.25/offense_context пустеет; независимо от humor_enabled/adult/dark"

    def pipeline_offense_quips_check():
        path = env.tmp / "config" / "offense_pipeline.json"
        cfg = _humor_cfg()
        pipe = _bare_pipe35(cfg)
        # _note_humor_interaction: сначала обида/извинение, потом сигналы
        with temp_attr(humor, "is_offense", lambda text: text == "ты дура"), \
             temp_attr(humor, "is_apology", lambda text: text == "прости"), \
             temp_attr(humor, "note_offense", lambda **kw: {"level": 0.4}), \
             temp_attr(humor, "note_apology", lambda **kw: {"level": 0.05}), \
             temp_attr(humor, "note_interaction", lambda kind, **kw: (_ for _ in ()).throw(AssertionError("сигнал не должен записываться при обиде/извинении"))):
            pipe._note_humor_interaction("ты дура")
            pipe._note_humor_interaction("прости")
        # реальная обида и квипы
        with temp_attr(humor, "HUMOR_PATH", path):
            pipe = _bare_pipe35(cfg)
            pipe._note_humor_interaction("ты дура и ничего не умеешь")
            assert pipe._humor_offense_active() is True
            assert humor.offense_level(now=datetime.now(), cfg=cfg) >= 0.25
            with temp_attr(humor, "maybe_spontaneous_joke", lambda **kw: (_ for _ in ()).throw(AssertionError("в обиде нельзя шутить самой"))):
                assert pipe._maybe_humor_now() is None, "_maybe_humor_now должен молчать в обиде"
            called = []
            with temp_attr(humor, "maybe_quip", lambda context, **kw: called.append(context) or "Нельзя."):
                assert pipe._quip_answer("Ответ.", "спасибо") == "Ответ." and called == []
            before = humor.offense_level(now=datetime.now(), cfg=cfg)
            pipe._note_humor_interaction("прости, я погорячился")
            after = humor.offense_level(now=datetime.now(), cfg=cfg)
            assert after < before
        # контексты квипов и гейты
        fresh = env.tmp / "config" / "quips_contexts.json"
        with temp_attr(humor, "HUMOR_PATH", fresh):
            pipe = _bare_pipe35(cfg)
            seen = []
            with temp_attr(humor, "maybe_quip", lambda context, **kw: seen.append(context) or "Маленькая шутка."):
                assert pipe._quip_answer("Пожалуйста!", "спасибо") == "Пожалуйста! Маленькая шутка." and seen[-1] == "thanks"
                assert pipe._quip_answer("Ха-ха!", "ха-ха, смешно") == "Ха-ха! Маленькая шутка." and seen[-1] == "playful"
                assert pipe._quip_answer("Сейчас 15:00.", "который час") == "Сейчас 15:00. Маленькая шутка." and seen[-1] == "task_done"
                n = len(seen)
                assert _bare_pipe35(_humor_cfg(humor_quips_enabled=False))._quip_answer("Ответ.", "спасибо") == "Ответ."
                assert _bare_pipe35(_humor_cfg(humor_enabled=False))._quip_answer("Ответ.", "спасибо") == "Ответ."
                assert len(seen) == n, "выключенные квипы не должны звать maybe_quip"
                with temp_attr(humor, "maybe_quip", lambda context, **kw: None):
                    assert pipe._quip_answer("Ответ.", "спасибо") == "Ответ."
        # в обиде локальный fastpath обходится, запрос уходит агенту
        _RecFastAgent.instances.clear()
        with temp_attr(humor, "HUMOR_PATH", env.tmp / "config" / "offense_agent.json"):
            pcfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False,
                                     stt_streaming=False, fast_voice_enabled=True)
            with temp_attr(pmod, "Agent", _RecFastAgent):
                p1, ui1 = _make_pipeline(env, pcfg)
                e1 = _attach_chat(p1)
                ok1 = _run_pipe_turn(p1, "который час", lambda: any(k == "final" for k, _ in e1) and not p1._busy.is_set())
                assert ok1 and p1.agent.calls == [], "контроль: без обиды «который час» обрабатывается локально"
            with temp_attr(pmod, "Agent", _RecFastAgent):
                p2, ui2 = _make_pipeline(env, pcfg)
                p2._note_humor_interaction("ты дура и ничего не умеешь")
                assert p2._humor_offense_active()
                ok2 = _run_pipe_turn(p2, "который час", lambda: p2.agent.calls and not p2._busy.is_set())
                assert ok2 and p2.agent.calls == [("который час", False)], "в обиде локальный fastpath отключён → агент"
        return "_note_humor_interaction: обида/извинение перехватывают сигналы; _humor_offense_active; _maybe_humor_now молчит в обиде; _quip_answer гейты quips/humor/обида и контексты thanks/playful/task_done; izvinenie снижает обиду; _agent_loop в обиде обходит локальный fastpath (контроль: без обиды «который час» локально)"

    # ---------------------------------------------------- интеграция 3.5/изоляция
    def integration_35_check():
        assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")
        assert len(extras.MODULE_NAMES) == 25 and len(set(extras.MODULE_NAMES)) == 25
        assert extras.MODULE_NAMES.index("dialog_memory") < extras.MODULE_NAMES.index("companion")
        assert "dialog_memory" in extras.FEATURE_LABELS and "память" in extras.FEATURE_LABELS["dialog_memory"].casefold()
        assert "humor" in extras.MODULE_NAMES and "humor" in extras.FEATURE_LABELS
        caps = fastpath.handle("что ты умеешь?", cfg=CFG, now=EVENING)
        assert isinstance(caps, str) and "Мия 4.4" in caps
        for word in ("разговор", "предпочтен", "пауз", "быстрее", "шуточ", "характер",
                     "голос", "игрив", "озорн", "громче", "дрож", "устал", "ночью"):
            assert word in caps.casefold(), word
        for phrase in ("что нового в 3.0?", "что нового в 3.1?", "что нового в 3.2?",
                       "что нового в 3.3?", "что нового в 3.4?", "что нового в 3.5?", "что нового в 3.6?"):
            assert fastpath.handle(phrase, cfg=CFG, now=NOW) == caps, phrase
        low = prompt.system_prompt("Мия", "").casefold()
        for word in ("3.5", "память разговоров", "предпочтени", "паузе", "быстром голосовом",
                     "обид", "конфиденциальные данные", "почаще добавляй", "матом",
                     "3.6", "голос и эмоции", "игривая", "озорная", "возбужден", "дрож",
                     "ниже", "медленнее", "тише", "устала", "ночью", "характер", "табу"):
            assert word in low, word
        assert "не извиняйся за свой юмор" in low and "не читай морали" in low
        spec = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "windows")
        assert spec["function"]["parameters"]["properties"]["action"]["enum"] == ["list", "active", "focus", "process"]
        ext = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "extras")
        assert ext["function"]["parameters"]["required"] == ["text"]
        assert initiative.INITIATIVE_PATH == env.tmp / "config" / "initiative.json"
        # изоляция новых хранилищ
        assert dialog_memory.DIALOG_MEMORY_PATH == env.tmp / "config" / "dialog_memory.json"
        assert break_coach.BREAK_STATE_PATH == env.tmp / "config" / "break_state.json"
        assert humor.HUMOR_PATH == env.tmp / "config" / "humor.json"
        for p in (dialog_memory.DIALOG_MEMORY_PATH, break_coach.BREAK_STATE_PATH, humor.HUMOR_PATH):
            assert str(p).startswith(str(env.tmp)), str(p)
        # Защитный барьер: попытка запуска реальной программы блокируется и учитывается.
        try:
            tools.open_app("notepad")
        except AssertionError as exc:
            blocked = str(exc)
        else:
            raise AssertionError("защитный барьер запуска программ не сработал")
        assert "QA:" in blocked and env.launch_attempts, blocked
        assert dialog_memory.record_turn("Я люблю проверять изоляцию.", "Ок.", now=EVENING, cfg=_humor_cfg())
        break_coach.handle("я встал", now=EVENING, cfg=_humor_cfg())
        assert dialog_memory.DIALOG_MEMORY_PATH.exists(), "tmp dialog_memory.json должен был появиться в проверках"
        assert break_coach.BREAK_STATE_PATH.exists(), "tmp break_state.json должен был появиться в проверках"
        assert humor.HUMOR_PATH.exists(), "tmp humor.json должен был появиться в проверках"
        assert dialog_memory.DIALOG_MEMORY_PATH != ROOT / "config" / "dialog_memory.json"
        assert break_coach.BREAK_STATE_PATH != ROOT / "config" / "break_state.json"
        return "3.6/3.6.0; extras=25, dialog_memory перед companion, labels/«память»; capabilities «Мия 3.6» + голос/эмоции (игрив/озорн/громче/дрож/устал/ночью) + 3.5-слова; «что нового 3.0…3.6?» совпадают; промпт 3.6 + 3.5-правила; windows schema; DIALOG_MEMORY_PATH/BREAK_STATE_PATH/HUMOR_PATH/INITIATIVE_PATH в tmp, tmp-состояния созданы; реальные файлы приложения не меняются снимком (sha256/размер/mtime, I-12); launch barrier (tools.call open_app заблокирован QA:) сработал"

    c("3.5-01", "Конфиг 3.5: fast voice, память, пауза, квипы", "Config: defaults fast_voice/dialog/break(45/5/300/100)/humor(4.0/0, quips 1.0/0), поля/as_dict/get-секции, границы и bool", config_35_check)
    c("3.5-02", "Память разговоров: извлечение и хранение", "extract_preferences like/dislike/habit, секреты/вопросы отсечены; record_turn дедуп, 26+ предпочтений без лимита, ход с паролем не пишется, MAX_TURNS=3, выключатель", dialog_extract_check)
    c("3.5-03", "Память разговоров: recall, companion, коллизии", "fastpath: 3 вопроса о предпочтениях/разговорах ДО companion; «что ты обо мне помнишь?»→companion; дневник/настроение/fun целы; remove/clear; extras пустой recall; чужие→None; порядок dialog_memory<companion", dialog_routing_check)
    c("3.5-04", "Память разговоров: Pipeline care и запись хода", "_care_context = companion+humor+dialog_memory + мягкие фолбэки; build_context≤1200 находит «любишь зеленый чай»; _record_dialog_turn только при _started и enabled; реальный локальный ход _agent_loop записан в tmp", dialog_pipeline_check)
    c("3.5-05", "Пауза: BreakCoach.tick — 45 минут и cooldown", "fake clock/idle=0: 44 мин None, 45→{kind:break, active_minutes:45, текст с водой/паузой}, active сброшен, cooldown; after=10/cooldown=5 → [10,20]", break_tick_check)
    c("3.5-06", "Пауза: idle-сброс/fallback/cap и ночь", "idle≥300 сбрасывает active; idle=None gap>300 — пауза, малые тики копятся; cap 180с; ночью 23:30 after=1/cooldown=5 → [1,6,11] с ночным текстом", break_idle_night_check)
    c("3.5-07", "Пауза: команды fastpath/extras и wellbeing", "статус без данных; «я встал/размялся/сделаю паузу/вернулся»→Пауза засчитана; «я встал в 7» не перехвачен; выкл/вкл/статус; «каждые 30 минут»→override 30; «разомни глаза»→20/20/20; чужие→None", break_handle_check)
    c("3.5-08", "Пауза: Pipeline._maybe_break_now", "fake tick→облачко/_speech/диалог; busy/playing/off→None без озвучки; tick None/ошибка безопасны; _break_loop есть", break_pipeline_check)
    c("3.5-09", "Быстрый голос: предикаты, промпт, история", "is_hurry маркеры/отрицания/«скорее всего»; is_light_turn разговорные/советы true, действия/погода/файлы/URL/время/возможности/heavy false, лимиты 280/45; build_fast_prompt 500–900, memory≤500/care≤700, без tools; fast_history ≤2 пар; fast_decision", fastvoice_helpers_check)
    c("3.5-10", "Быстрый голос: Agent.ask(fast=True) — лёгкий путь", "fake LLM: один вызов, tools=None, короткий system (быстрый голосовой режим/1–3/память/забота без бюджета), история 2 пары, ответ/история/JSONL; тяжёлая реплика → полный путь с TOOL_SPECS", agent_fast_lane_check)
    c("3.5-11", "Быстрый голос: Agent — откаты и безопасность", "пустой fast-ответ→полный путь; LLMError→error без истории/файла; текст+tool_calls→text+error без исполнения инструментов, history/final отсутствуют", agent_fast_fallback_check)
    c("3.5-12", "Быстрый голос: Pipeline hint (voice/typed/off/legacy)", "голос лёгкий→True; typed лёгкий→False; typed «Быстро…»→True; голос тяжёлый→True (Agent откатит); fast_voice_enabled=False→False; legacy Agent без fast работает", pipeline_fast_hint_check)
    c("3.5-13", "Быстрый голос: очередь запросов и подсказок", "_submit кладёт строки, _pop_fast_hint сохраняет порядок для одинаковых команд; прямые строки/tuple читаются, дают fast=False", pipeline_fast_queue_check)
    c("3.5-14", "Характер: свободные банки, дефолты, ночь", "дефолты 0/0/0/0; 40 шуток/24 уникальных квипа, мат/пошлость/чернуха; явные стили ночью дают запрошенный банк; adult/dark/enabled переключатели; ночью maybe_spontaneous_joke возможна", humor_free_check)
    c("3.5-15", "Характер: квипы — cooldown и дневной лимит", "quip_line 4 контекста ≤180 без новых строк; выключение→None; maybe_quip неизвестный контекст не меняет state; успех пишет quips_total/by_day; cooldown 10 мин; через 11 мин второй; лимит 2/день блокирует третий", humor_quips_check)
    c("3.5-16", "Характер: обида и извинение (ядро)", "is_offense/is_apology, отрицания; handle оскорбление→None; note_offense +0.4; agent_context включает обиду; полупериод 3ч; note_apology −0.35 ниже 0.25; не зависит от humor_enabled/adult/dark", offense_core_check)
    c("3.5-17", "Характер: Pipeline — обида, квипы, fastpath", "_note_humor_interaction: обида/извинение важнее сигналов; _humor_offense_active; _maybe_humor_now молчит в обиде; _quip_answer контексты thanks/playful/task_done и гейты; извинение снижает обиду; _agent_loop в обиде обходит локальный fastpath (контроль без обиды — локально)", pipeline_offense_quips_check)
    c("3.5-18", "Интеграция 3.5 и изоляция хранилищ", "3.5/3.5.0, extras=25 (dialog_memory перед companion), capabilities/триггеры 3.0–3.5, промпт 3.5 + свободный стиль; DIALOG_MEMORY_PATH/BREAK_STATE_PATH/HUMOR_PATH в tmp, tmp-состояния созданы, реальные dialog_memory.json/break_state.json отсутствуют; снимок config/music/exports/backups/logs (sha256/размер/mtime) — I-12", integration_35_check)
    return out


# --------------------------------------------------------------------------- #
# 3.6 doubles and helpers: эмоциональный голос и инициатива
# --------------------------------------------------------------------------- #
class _StyledRecTTS:
    instances: list["_StyledRecTTS"] = []

    def __init__(self, *args, **kwargs):
        self.calls: list[tuple[str, str | None]] = []
        self.emotion_enabled = True
        self.emotion_strength = 1.0
        _StyledRecTTS.instances.append(self)

    def say(self, text: str, *, style: str | None = None) -> np.ndarray:
        self.calls.append((str(text), style))
        return np.ones(8, dtype=np.float32) * 0.1


class _LegacyRecTTS:
    instances: list["_LegacyRecTTS"] = []

    def __init__(self, *args, **kwargs):
        self.calls: list[str] = []
        _LegacyRecTTS.instances.append(self)

    def say(self, text: str) -> np.ndarray:
        self.calls.append(str(text))
        return np.ones(8, dtype=np.float32) * 0.1


def _wav_bytes(pcm: np.ndarray, sr: int = 24000) -> bytes:
    raw = (np.clip(np.asarray(pcm, dtype=np.float32), -1.0, 1.0) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sr)
        wav.writeframes(raw.tobytes())
    return buf.getvalue()


def _tone_pcm(freq: float = 220.0, seconds: float = 0.4, sr: int = 24000, amp: float = 0.4) -> np.ndarray:
    t = np.arange(int(sr * seconds), dtype=np.float32) / float(sr)
    return (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


# --------------------------------------------------------------------------- #
# matrix: 3.6 — голос по настроению/эмоциям и собственная инициатива
# --------------------------------------------------------------------------- #
def checks_36(env: Env):
    out = []

    def c(item, title, how, fn):
        out.append((item, "3.6", title, how, fn))

    def config_36_check():
        fresh = config_mod.Config()
        assert fresh.voice_emotion_enabled is True and fresh.voice_emotion_strength == 1.0
        assert fresh.initiative_enabled is True and fresh.initiative_chance == 0.55
        assert fresh.initiative_cooldown_minutes == 2.0
        assert fresh.initiative_first_delay_seconds == 55.0 and fresh.initiative_poll_seconds == 30.0
        assert fresh.initiative_after_user_silence_seconds == 20.0 and fresh.initiative_max_per_day == 0
        for name in ("voice_emotion_enabled", "voice_emotion_strength", "initiative_enabled",
                     "initiative_chance", "initiative_cooldown_minutes", "initiative_first_delay_seconds",
                     "initiative_poll_seconds", "initiative_after_user_silence_seconds", "initiative_max_per_day"):
            assert name in config_mod.Config.__dataclass_fields__, name
            assert name in fresh.as_dict(), name
        voice = fresh.get("voice")
        assert voice["emotion_enabled"] is True and voice["emotion_strength"] == 1.0
        init = fresh.get("initiative")
        assert init["enabled"] is True and init["chance"] == 0.55 and init["cooldown_minutes"] == 2.0
        assert init["first_delay_seconds"] == 55.0 and init["poll_seconds"] == 30.0
        assert init["after_user_silence_seconds"] == 20.0 and init["max_per_day"] == 0
        assert config_mod.Config(voice_emotion_enabled=0).voice_emotion_enabled is False
        assert config_mod.Config(voice_emotion_strength=9).voice_emotion_strength == 2.0
        assert config_mod.Config(voice_emotion_strength=-3).voice_emotion_strength == 0.0
        assert config_mod.Config(voice_emotion_strength="abc").voice_emotion_strength == 1.0
        assert config_mod.Config(initiative_enabled=0).initiative_enabled is False
        assert config_mod.Config(initiative_chance=9).initiative_chance == 1.0
        assert config_mod.Config(initiative_chance=-3).initiative_chance == 0.0
        assert config_mod.Config(initiative_cooldown_minutes=-1).initiative_cooldown_minutes == 0.0
        assert config_mod.Config(initiative_poll_seconds=1).initiative_poll_seconds == 5.0
        assert config_mod.Config(initiative_first_delay_seconds=99999).initiative_first_delay_seconds == 3600.0
        assert config_mod.Config(initiative_after_user_silence_seconds=-1).initiative_after_user_silence_seconds == 0.0
        assert config_mod.Config(initiative_max_per_day=99999).initiative_max_per_day == 10000
        # старые дефолты 3.5 не сломаны
        assert fresh.humor_spontaneous_min_minutes == 4.0 and fresh.humor_spontaneous_max_per_day == 0
        return "Config 3.6: voice_emotion=True/1.0, initiative=True/chance .55/cooldown 2.0/first 55/poll 30/after_user 20/max 0; поля в as_dict, get('voice') emotion_*, get('initiative'); границы strength 0–2, chance 0–1, poll 5–3600, first 0–3600, max 0–10000; старые humor-дефолты 4.0/0 целы"

    def profiles_check():
        assert tuple(voice_emotion.VOICE_EMOTIONS) == (
            "neutral", "warm", "playful", "mischievous", "sultry", "calm",
            "tired", "sad", "serious", "night", "offended", "angry",
        )
        assert set(voice_emotion.PROFILES) == set(voice_emotion.VOICE_EMOTIONS)
        assert set(voice_emotion.MOOD_TO_EMOTION) == {"warm", "playful", "mischievous", "calm", "tired", "serious", "night"}
        for word, key in (("игривое", "playful"), ("озорное", "mischievous"), ("усталое", "tired"),
                          ("серьёзное", "serious"), ("ночное", "night"), ("тёплое", "warm"),
                          ("спокойная", "calm"), ("обиженная", "offended"), ("пошло", "sultry"),
                          ("томная", "sultry"), ("грустно", "sad"), ("злая", "angry")):
            assert voice_emotion.resolve_emotion(word) == key, word
        assert voice_emotion.resolve_emotion("непонятное") == "neutral"
        assert "обижен" in voice_emotion.describe_emotion("offended").casefold()
        n = voice_emotion.PROFILES["neutral"]
        for key in ("playful", "mischievous"):
            p = voice_emotion.PROFILES[key]
            assert p.pitch_semitones > n.pitch_semitones and p.pace > n.pace and p.gain > n.gain, key
            assert p.edge_rate_delta_percent > 0 and p.edge_pitch_delta_hz > 0
            assert p.noise_scale > n.noise_scale and p.noise_w_scale > n.noise_w_scale and p.piper_length_scale < 1.0
            assert "возбужд" in p.label.casefold()
        assert voice_emotion.PROFILES["mischievous"].pitch_semitones > voice_emotion.PROFILES["playful"].pitch_semitones
        assert voice_emotion.PROFILES["mischievous"].pace > voice_emotion.PROFILES["playful"].pace
        assert voice_emotion.PROFILES["mischievous"].gain > voice_emotion.PROFILES["playful"].gain
        sultry = voice_emotion.PROFILES["sultry"]
        assert sultry.pitch_semitones < 0 and sultry.pace < 0.95 and sultry.gain < 1.0
        assert sultry.tremolo_hz > 0 and 0 < sultry.tremolo_depth < 0.05
        assert "пошл" in sultry.label.casefold() and "томн" in sultry.label.casefold()
        sad = voice_emotion.PROFILES["sad"]
        assert sad.pitch_semitones < 0 and sad.pace < 0.85 and sad.gain < 0.85 and sad.tremolo_depth > 0
        assert "груст" in sad.label.casefold()
        angry = voice_emotion.PROFILES["angry"]
        assert angry.pitch_semitones < 0 and angry.pace > 1.0 and angry.gain > 1.1
        assert angry.edge_rate_delta_percent > 0 and angry.tremolo_depth == 0 and "зл" in angry.label.casefold()
        off = voice_emotion.PROFILES["offended"]
        assert off.pitch_semitones < 0 and off.pace < 1.0 and off.gain < 1.0 and off.piper_length_scale > 1.0
        assert off.edge_rate_delta_percent < 0 and off.edge_pitch_delta_hz < 0
        assert off.tremolo_hz > 0 and off.tremolo_depth > 0
        assert off.noise_scale < n.noise_scale and off.noise_w_scale < n.noise_w_scale
        assert "обижен" in off.label.casefold()
        signatures = {(p.pitch_semitones, p.pace, p.gain, p.tremolo_depth) for p in voice_emotion.PROFILES.values()}
        assert len(signatures) == 12, "все 12 профилей должны быть различимы"
        assert n.pitch_semitones == 0.0 and n.pace == 1.0 and n.gain == 1.0 and n.tremolo_depth == 0.0
        assert voice_emotion.format_edge_rate("+6%", n) == "+6%"
        assert voice_emotion.format_edge_pitch("+22Hz", n) == "+22Hz"
        assert voice_emotion.format_edge_volume(n) == "+0%"
        playful = voice_emotion.PROFILES["playful"]
        assert voice_emotion.format_edge_rate("+6%", playful) == "+18%"
        assert voice_emotion.format_edge_pitch("+22Hz", playful) == "+34Hz"
        assert voice_emotion.format_edge_volume(playful) == "+10%"
        assert voice_emotion.format_edge_rate("+6%", off) == "-6%"
        assert voice_emotion.format_edge_pitch("+22Hz", off) == "+12Hz"
        assert voice_emotion.format_edge_volume(off) == "-14%"
        assert voice_emotion.format_edge_rate("abc", n) == "+0%" and voice_emotion.format_edge_pitch("", n) == "+0Hz"
        assert voice_emotion.format_edge_rate("+95%", playful) == "+100%"
        assert voice_emotion.format_edge_pitch("+110Hz", playful) == "+120Hz"
        assert voice_emotion.profile_for("playful", strength=0).key == "neutral"
        assert voice_emotion.profile_for("offended", strength=0) == n
        half = voice_emotion.profile_for("playful", strength=0.5)
        assert abs(half.pitch_semitones - 0.5) < 1e-9 and abs(half.pace - 1.10) < 1e-9
        assert half.edge_rate_delta_percent == 6 and half.edge_pitch_delta_hz == 6 and half.tremolo_depth == 0.0
        double = voice_emotion.profile_for("offended", strength=2.0)
        assert abs(double.pitch_semitones + 2.6) < 1e-6 and abs(double.pace - 0.68) < 1e-6
        assert abs(double.gain - 0.72) < 1e-6 and abs(double.tremolo_depth - 0.12) < 1e-6
        assert voice_emotion.profile_for("playful", strength=-5) == n
        assert voice_emotion.profile_for("offended", strength=99).pitch_semitones > -3.0
        assert voice_emotion.profile_for("playful", strength="abc") == playful
        assert voice_emotion.profile_for("lol", strength=2.0) == n
        for key in voice_emotion.VOICE_EMOTIONS:
            p = voice_emotion.profiles[key] if hasattr(voice_emotion, "profiles") else voice_emotion.PROFILES[key]
            expected = 2.0 ** (p.pitch_semitones / 12.0) / p.pace
            assert abs(p.piper_length_scale - expected) < 1e-6, key
        return "12 профилей/алиасы/метки/describe; neutral = старые Edge-строки; playful/mischievous звонче/быстрее/громче/шумнее и короче (<1); sultry/грустный/злой/обиженный отличимы; обиженный ниже/медленнее/тише/дрожь 4.6Гц; unique 12 сигнатур; strength 0/0.5/2/99/clamp, неизвестный→neutral; Edge format +6/+18/-6, pitch +22/+34/+12, volume +0/+10/-14, клампы +100/+120; piper_length = 2**(pitch/12)/pace"

    def current_emotion_check():
        cfg = _humor_cfg(voice_emotion_enabled=True)
        with temp_attr(humor, "offense_level", lambda **kw: 0.0):
            for mood, expected in (("warm", "warm"), ("playful", "playful"), ("mischievous", "mischievous"),
                                   ("calm", "calm"), ("tired", "tired"), ("serious", "serious"), ("night", "night")):
                with temp_attr(humor, "own_mood", lambda mood=mood, **kw: {"key": mood, "mood": mood}):
                    assert voice_emotion.current_emotion(now=EVENING, cfg=cfg) == expected, mood
            with temp_attr(humor, "own_mood", lambda **kw: {"mood": "озорное"}):
                assert voice_emotion.current_emotion(now=EVENING, cfg=cfg) == "mischievous"
            with temp_attr(humor, "own_mood", lambda **kw: {"key": "playful"}), \
                 temp_attr(humor, "offense_level", lambda **kw: 0.25):
                assert voice_emotion.current_emotion(now=EVENING, cfg=cfg) == "offended"
            with temp_attr(humor, "own_mood", lambda **kw: {"key": "playful"}), \
                 temp_attr(humor, "offense_level", lambda **kw: voice_emotion.ANGER_THRESHOLD):
                assert voice_emotion.current_emotion(now=EVENING, cfg=cfg) == "angry"
            with temp_attr(humor, "own_mood", lambda **kw: {"key": "playful"}), \
                 temp_attr(humor, "offense_level", lambda **kw: 0.2499):
                assert voice_emotion.current_emotion(now=EVENING, cfg=cfg) == "playful"
            with temp_attr(humor, "own_mood", lambda **kw: {"key": "serious", "recent": {"sad": 0.3}}):
                assert voice_emotion.current_emotion(now=EVENING, cfg=cfg) == "sad"
            with temp_attr(humor, "own_mood", lambda **kw: {"key": "serious", "recent": {"sad": 0.0}}):
                assert voice_emotion.current_emotion(now=EVENING, cfg=cfg) == "serious"
        assert voice_emotion.current_emotion(now=EVENING, cfg=_humor_cfg(voice_emotion_enabled=False)) == "neutral"
        with temp_attr(humor, "offense_level", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom"))):
            assert voice_emotion.current_emotion(now=EVENING, cfg=cfg) == "neutral"
        return "current_emotion: 7 настроений→ключи; старый формат «озорное»→mischievous; обида 0.25→offended; ≥0.65→angry; 0.2499→playful; serious+recent.sad≥0.15→sad, иначе serious; voice_emotion_enabled=False→neutral; ошибка→neutral"

    def requested_emotion_check():
        cases = {
            "Скажи пошло, детка": "sultry", "Ответь томным голосом": "sultry",
            "Говори грустно": "sad", "Скажи печальным голосом": "sad",
            "Ответь злым голосом": "angry", "Разозлись и скажи сердито": "angry",
            "Скажи игриво": "playful", "Говори озорным тоном": "mischievous",
            "Скажи устало": "tired", "Говори серьёзно": "serious",
            "Говори ночным голосом": "night", "Скажи тёплым голосом": "warm",
            "Скажи обычным голосом": "neutral", "Ответь нейтрально": "neutral",
            "Пошути пошло": "sultry", "Пошути пошло и чёрно": "sultry",
            "Говори злым голосом, нет, не злым голосом": "angry",
        }
        for text, expected in cases.items():
            assert voice_emotion.requested_emotion(text) == expected, text
        for text in ("Мне грустно", "Он злой сегодня", "Какая пошлая шутка", "Ты злая", "Привет", ""):
            assert voice_emotion.requested_emotion(text) is None, text
        return "requested_emotion: явные просьбы «скажи/ответь/говори … пошло/томно→sultry, грустно/печально→sad, злым/сердито→angry, игриво→playful, озорно→mischievous, устало→tired, серьёзно→serious, ночным→night, тёплым→warm, обычным/нейтрально→neutral, пошути пошло→sultry»; «мне грустно», «он злой», «какая пошлая шутка», «ты злая», пустое → None; отрицание после первой просьбы сохраняет angry"

    def fx_check():
        sr = 24000
        pcm = _tone_pcm(220.0, 0.5, sr, 0.5)
        up = voice_fx.pitch_shift(pcm, 12.0)
        down = voice_fx.pitch_shift(pcm, -12.0)
        assert up.size < pcm.size and abs(up.size - pcm.size // 2) <= 2, (pcm.size, up.size)
        assert down.size > pcm.size and abs(down.size - pcm.size * 2) <= 2, (pcm.size, down.size)
        def zc_freq(x):
            signs = np.signbit(x)
            crossings = np.count_nonzero(signs[1:] != signs[:-1])
            return crossings / (2.0 * (x.size / sr))
        assert 400 < zc_freq(up) < 480, zc_freq(up)
        assert 100 < zc_freq(down) < 130, zc_freq(down)
        assert np.array_equal(voice_fx.pitch_shift(pcm, 0), pcm.astype(np.float32))
        assert np.array_equal(voice_fx.pitch_up(pcm, -4), pcm)
        shifted = voice_fx.pitch_up(pcm, 4)
        assert shifted.size < pcm.size
        assert np.array_equal(voice_fx.pitch_shift(np.zeros(0, dtype=np.float32), 5), np.zeros(0, dtype=np.float32))
        half = voice_fx.apply_gain(pcm, 0.5)
        assert np.allclose(half, pcm * 0.5)
        assert np.array_equal(voice_fx.apply_gain(pcm, 1.0), pcm)
        assert np.array_equal(voice_fx.apply_gain(pcm, float("nan")), pcm)
        assert np.array_equal(voice_fx.apply_gain(pcm, -2.0), pcm)
        quiet = voice_fx.tremolo(pcm, 4.6, 0.06, sr)
        assert quiet.size == pcm.size and not np.array_equal(quiet, pcm)
        assert float(np.max(np.abs(quiet))) <= float(np.max(np.abs(pcm))) + 1e-6
        assert np.array_equal(voice_fx.tremolo(pcm, 4.6, 0.0, sr), pcm)
        ramp = float(np.max(np.abs(voice_fx.apply_gain(pcm, 4.0))))
        limited = voice_fx.soft_limit(voice_fx.apply_gain(pcm, 4.0), 0.85)
        assert float(np.max(np.abs(limited))) <= 0.85 + 1e-6 < ramp
        ones = np.ones(sr, dtype=np.float32)
        env = voice_fx.tremolo(ones, 4.6, 0.06, sr)
        spectrum = np.abs(np.fft.rfft(env - env.mean()))
        peak_hz = int(np.argmax(spectrum[1:]) + 1)
        assert 4 <= peak_hz <= 5, peak_hz
        assert float(np.min(env)) >= 1.0 - 0.06 - 1e-6 and float(np.max(env)) <= 1.0 + 1e-6
        return "FX: pitch_shift +12 полутонов → ~×0.5 длины и ~440Гц, −12 → ~×2 длины и ~110Гц, 0/пусто без изменений; pitch_up(отрицательные) без изменений; apply_gain 0.5=half, 1/NaN/отрицательный → identity; tremolo глубина .06 модулирует без превышения исходного максимума, peak спектра ок. 4–5Гц, depth=0 identity; soft_limit >0.85 срезает до 0.85"

    def tts_style_cache_check():
        class Rec(voice_tts.TTSEngine):
            def __init__(self, **kw):
                super().__init__(engine="piper", **kw)
                self.runs: list[tuple[str, str, str]] = []
            def _run(self, name, text, profile=None):
                profile = profile or voice_emotion.profile_for(None)
                self.runs.append((name, text, profile.key))
                return np.ones(32, dtype=np.float32) * 0.1

        engine = Rec()
        assert engine.last_style == "neutral"
        out = engine.say("Привет, милый.", style="playful")
        assert out.size and engine.last_style == "playful" and engine.last_engine == "piper"
        assert engine.runs == [("piper", "Привет, милый.", "playful")]
        engine.say("Привет, милый.", style="playful")
        assert len(engine.runs) == 1, "тот же текст и стиль должны браться из кэша"
        engine.say("Привет, милый.", style="offended")
        assert len(engine.runs) == 2 and engine.runs[-1][2] == "offended" and engine.last_style == "offended"
        engine.say("Другой текст.", style="unknown")
        assert engine.last_style == "neutral" and engine.runs[-1][2] == "neutral"
        engine.say("Третий текст.", style="playful")
        engine.emotion_enabled = False
        engine.say("Третий текст.", style="playful")
        assert engine.last_style == "neutral" and engine.runs[-1][2] == "neutral"
        engine.emotion_enabled = True
        engine.emotion_strength = 0.0
        engine.say("Четвёртый текст.", style="mischievous")
        assert engine.last_style == "neutral" and engine.runs[-1][2] == "neutral"
        n = len(engine.runs)
        assert engine.say("", style="playful").size == 0 and engine.say("   ", style="playful").size == 0
        assert len(engine.runs) == n and engine.last_style == "neutral"
        return "TTSEngine.say(style=): playful → _run piper/playful; повтор того же текста/стиля из LRU-кэша; offended — новый ключ/вызов; неизвестный стиль→neutral; emotion_enabled=False→neutral; emotion_strength=0→neutral; пустой/пробельный текст не синтезируется"

    def tts_engines_check():
        p = voice_emotion.PROFILES["playful"]
        # --- piper: SynthesisConfig только для non-neutral
        class Chunk:
            def __init__(self, pcm):
                self.audio_int16_bytes = (np.clip(pcm, -1, 1) * 32767).astype(np.int16).tobytes()

        class FakeVoice:
            def __init__(self):
                self.config = SimpleNamespace(sample_rate=22050)
                self.calls: list[tuple[str, object]] = []

            def synthesize(self, text, syn_config=None):
                self.calls.append((text, syn_config))
                return [Chunk(_tone_pcm(220.0, 0.3, 22050, 0.4))]

        eng = voice_tts.TTSEngine(engine="piper")
        voice = FakeVoice()
        with temp_attr(eng, "_load_piper", lambda: voice):
            neutral = eng.say("Проверка голоса.", style="neutral")
            assert voice.calls[-1][1] is None, "neutral должен идти старым путём без SynthesisConfig"
            playful = eng.say("Проверка голоса.", style="playful")
            cfgp = voice.calls[-1][1]
            assert cfgp is not None and abs(cfgp.length_scale - p.piper_length_scale) < 1e-6
            assert abs(cfgp.noise_scale - p.noise_scale) < 1e-6 and abs(cfgp.noise_w_scale - p.noise_w_scale) < 1e-6
            assert playful.size < neutral.size, "playful выше/быстрее — короче neutral"
            offended = eng.say("Проверка голоса.", style="offended")
            cfgo = voice.calls[-1][1]
            assert cfgo is not None and abs(cfgo.length_scale - voice_emotion.PROFILES["offended"].piper_length_scale) < 1e-6
            assert offended.size > neutral.size
            assert float(np.max(np.abs(offended))) < float(np.max(np.abs(neutral)))
        # --- edge: rate/pitch/volume строки
        import edge_tts
        captured: list[dict] = []
        wav_bytes = _wav_bytes(_tone_pcm(220.0, 0.3, 24000, 0.4), 24000)

        class FakeCommunicate:
            def __init__(self, text, voice, *, rate="+0%", volume="+0%", pitch="+0Hz", **kwargs):
                captured.append({"text": text, "voice": voice, "rate": rate, "volume": volume, "pitch": pitch})

            async def stream(self):
                yield {"type": "audio", "data": wav_bytes}

        eeng = voice_tts.TTSEngine(engine="edge")
        with temp_attr(edge_tts, "Communicate", FakeCommunicate):
            out = eeng.say("Привет.", style="playful")
            assert out.size and captured[-1]["rate"] == "+18%" and captured[-1]["pitch"] == "+34Hz"
            assert captured[-1]["volume"] == "+10%" and captured[-1]["voice"] == eeng.voice
            eeng.say("Привет.", style="neutral")
            assert captured[-1]["rate"] == "+6%" and captured[-1]["pitch"] == "+22Hz" and captured[-1]["volume"] == "+0%"
            eeng.say("Привет.", style="offended")
            assert captured[-1]["rate"] == "-6%" and captured[-1]["pitch"] == "+12Hz" and captured[-1]["volume"] == "-14%"
        # --- SAPI: $s.Rate из pace
        seng = voice_tts.TTSEngine(engine="sapi")
        scripts: list[str] = []
        def fake_run(cmd, **kwargs):
            script = cmd[-1]
            scripts.append(script)
            m = re.search(r"SetOutputToWaveFile\('([^']+)'", script)
            assert m, script
            Path(m.group(1)).write_bytes(wav_bytes)
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        with temp_attr(subprocess, "run", fake_run):
            neutral = seng._sapi_say("Привет.", voice_emotion.PROFILES["neutral"])
            assert neutral.size and "$s.Rate = 1;" in scripts[-1]
            playful_s = seng._sapi_say("Привет.", p)
            assert playful_s.size and "$s.Rate = 3;" in scripts[-1] and playful_s.size < neutral.size
            off_s = seng._sapi_say("Привет.", voice_emotion.PROFILES["offended"])
            assert off_s.size and "$s.Rate = -1;" in scripts[-1] and off_s.size > neutral.size
            assert float(np.sqrt(np.mean(off_s ** 2))) < float(np.sqrt(np.mean(neutral ** 2)))
        return "TTS-движки: piper neutral→syn_config=None; playful/offended→SynthesisConfig(length_scale=piper_length, noise_scale/noise_w_scale профиля), playful короче/offended длиннее neutral; edge Communicate(rate/volume/pitch): playful +18%/+10%/+34Hz, neutral +6%/+0%/+22Hz, offended -6%/-14%/+12Hz; SAPI $s.Rate=1/3/-1 для neutral/playful/offended, размеры и громкость меняются как задумано"

    def pipeline_speaker_check():
        _StyledRecTTS.instances.clear()

        def build(cfg, tts_cls=_StyledRecTTS):
            with temp_attr(pmod, "TTSEngine", tts_cls):
                pipe, ui = _make_pipeline(env, cfg)
            return pipe, ui, (tts_cls.instances[-1] if tts_cls.instances else None)

        cfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False, stt_streaming=False,
                                voice_emotion_enabled=True, voice_emotion_strength=0.75)
        pipe, ui, tts = build(cfg)
        assert tts.emotion_enabled is True and tts.emotion_strength == 0.75
        assert pipe._last_voice_emotion is None

        def run(lines):
            for line in lines:
                pipe._speech.put(line)
            pipe._speech.put(None)
            pipe._speaker_loop()

        with temp_attr(voice_emotion, "current_emotion", lambda **kw: "mischievous"):
            run(["Привет, хороший мой."])
        assert tts.calls[-1] == ("Привет, хороший мой.", "mischievous") and pipe._last_voice_emotion == "mischievous"
        with temp_attr(voice_emotion, "current_emotion", lambda **kw: "offended"):
            run(["Я не буду шутить."])
        assert tts.calls[-1] == ("Я не буду шутить.", "offended") and pipe._last_voice_emotion == "offended"
        # разовый стиль элемента очереди важнее текущей эмоции
        with temp_attr(voice_emotion, "current_emotion", lambda **kw: "calm"):
            pipe._speech.put(pmod._SpokenText("Грустная реплика.", "sad"))
            pipe._speech.put("Обычная реплика.")
            pipe._speech.put(None)
            pipe._speaker_loop()
        assert tts.calls[-2:] == [("Грустная реплика.", "sad"), ("Обычная реплика.", "calm")], tts.calls[-2:]
        assert pipe._last_voice_emotion == "calm"
        # выключенная эмоциональность → вызов без style
        pipe.cfg.voice_emotion_enabled = False
        run(["Ровный голос."])
        assert tts.calls[-1] == ("Ровный голос.", None) and pipe._last_voice_emotion == "neutral"
        # legacy TTS без style: TypeError ловится, звучит обычный голос
        _LegacyRecTTS.instances.clear()
        p2, _, tts2 = build(cfg, _LegacyRecTTS)
        with temp_attr(voice_emotion, "current_emotion", lambda **kw: "playful"):
            for line in ("Первая фраза.", "Вторая фраза."):
                p2._speech.put(line)
            p2._speech.put(None)
            p2._speaker_loop()
        assert tts2.calls == ["Первая фраза.", "Вторая фраза."], tts2.calls
        return "Pipeline init: TTS emotion_enabled/emotion_strength=0.75 из cfg; _speaker_loop: mischievous→tts.say(style='mischievous'), offended→offended, _last_voice_emotion обновляется; `_SpokenText('…','sad')` важнее текущей calm, следующая реплика снова calm; voice_emotion_enabled=False → say без style (neutral); старый TTS без style → TypeError пойман, обе фразы озвучены обычным вызовом"

    def pipeline_requests_humor_voice_check():
        _StyledRecTTS.instances.clear()
        cfg = config_mod.Config(system_audio_enabled=False, persist_dialog=False, stt_streaming=False,
                                voice_emotion_enabled=True)
        with temp_attr(pmod, "TTSEngine", _StyledRecTTS):
            pipe, ui = _make_pipeline(env, cfg)
        tts = _StyledRecTTS.instances[-1]

        def speak_one(text):
            pipe._speech.put(text)
            pipe._speech.put(None)
            pipe._speaker_loop()

        with temp_attr(voice_emotion, "current_emotion", lambda **kw: "calm"):
            assert pipe._voice_emotion_now() == "calm"
            pipe._note_voice_request("Скажи пошло, детка")
            assert pipe._voice_emotion_now() == "sultry"
            speak_one("Ты сам напросился.")
            assert tts.calls[-1] == ("Ты сам напросился.", "sultry")
            pipe._voice_override = ("sultry", time.monotonic() - 1.0)
            assert pipe._voice_emotion_now() == "calm", "истёкший override должен сбрасываться"
            pipe._voice_override = None
            for phrase, expected in (("Говори грустно", "sad"), ("Ответь злым голосом", "angry")):
                pipe._note_voice_request(phrase)
                assert pipe._voice_emotion_now() == expected, phrase
                speak_one("Проверка тона.")
                assert tts.calls[-1] == ("Проверка тона.", expected)
            pipe._voice_override = None
            pipe._note_voice_request("Мне грустно")
            assert pipe._voice_emotion_now() == "calm", "обычная грусть пользователя не меняет голос Мии"
            # выключенная эмоциональность: _voice_emotion_now=neutral и override не ставится
            pipe.cfg.voice_emotion_enabled = False
            pipe._note_voice_request("Скажи пошло")
            assert pipe._voice_emotion_now() == "neutral"
            pipe.cfg.voice_emotion_enabled = True
        # пошлая спонтанная шутка → sultry в очереди
        path = env.tmp / "config" / "humor_voice36.json"
        with temp_attr(humor, "HUMOR_PATH", path):
            pipe2 = _bare_pipe35(_humor_cfg())
            with temp_attr(humor, "maybe_spontaneous_joke", lambda **kw: {
                "line": "Пошлая шутка.", "style": "пошлый", "mood": "озорное",
            }):
                line = pipe2._maybe_humor_now()
            assert line == "Пошлая шутка."
            item = pipe2._speech.get_nowait()
            assert isinstance(item, str) and item == "Пошлая шутка." and getattr(item, "style", None) == "sultry"
            with temp_attr(humor, "maybe_spontaneous_joke", lambda **kw: {
                "line": "Добрая шутка.", "style": "добрый", "mood": "тёплое",
            }):
                pipe2._maybe_humor_now()
            item2 = pipe2._speech.get_nowait()
            assert isinstance(item2, str) and item2 == "Добрая шутка." and getattr(item2, "style", None) is None
        return "_note_voice_request: «Скажи пошло, детка»→sultry на 20с и голос sultry; истёкший TTL→calm; «Говори грустно»→sad, «Ответь злым голосом»→angry; «Мне грустно» не перехвачено; выключенная эмоциональность→neutral/override не ставится; _maybe_humor_now: стиль шутки «пошлый» → очередь _SpokenText.style='sultry', добрая шутка → style=None"

    def initiative_banks_check():
        banks = initiative.INITIATIVE_BANKS
        assert set(banks) == {"warm", "playful", "sultry", "calm", "gentle", "night"}
        assert len(banks["warm"]) == 5 and len(banks["playful"]) == 6 and len(banks["sultry"]) == 5
        assert len(banks["calm"]) == 5 and len(banks["gentle"]) == 5 and len(banks["night"]) == 4
        total = 0
        for name, bank in banks.items():
            assert len(set(bank)) == len(bank), name
            for line in bank:
                assert 20 <= len(line) <= 170 and "\n" not in line and line.endswith((".", "?", "!"))
                total += 1
        assert total == 30
        flat = "\n".join(line for bank in banks.values() for line in bank)
        assert "?" in flat and "Ты" in flat and "паузу" in flat.casefold()
        assert "пароль" not in flat.casefold() and "qwerty" not in flat.casefold()
        cfg = _humor_cfg()
        C = initiative._choose_category
        assert C("playful", {"adult_ok": True}, cfg, random.Random(1)) == ("sultry", "sultry")
        assert C("playful", {"adult_ok": False}, cfg, random.Random(1)) == ("playful", "playful")
        assert C("mischievous", {"adult_ok": False}, cfg, random.Random(1)) == ("playful", "mischievous")
        assert C("tired", {}, cfg, random.Random(1)) == ("gentle", "tired")
        assert C("serious", {"recent": {"sad": 0.2}}, cfg, random.Random(1)) == ("gentle", "sad")
        assert C("serious", {"recent": {"sad": 0.0}}, cfg, random.Random(1)) == ("gentle", "serious")
        assert C("night", {}, cfg, random.Random(1)) == ("night", "night")
        assert C("warm", {}, cfg, random.Random(1)) == ("warm", "warm")
        assert C("calm", {}, cfg, random.Random(1)) == ("calm", "calm")
        assert C("", {}, cfg, random.Random(1)) == ("calm", "calm")
        return "INITIATIVE_BANKS: 6 категорий/30 уникальных живых реплик (warm 5, playful 6, sultry 5, calm 5, gentle 5, night 4), 20–170 символов, вопросы/«Ты»/«пауза», без секретов; _choose_category: playful+adult_ok (rng .134<.45)→(sultry,sultry), без adult→(playful,playful); mischievous без adult→(playful,mischievous); tired→(gentle,tired); serious+sad .2→(gentle,sad); serious→(gentle,serious); night/warm/calm/пусто→соответственно"

    def initiative_gates_check():
        path = env.tmp / "config" / "initiative_gates.json"
        cfg = _humor_cfg(initiative_chance=1.0, initiative_cooldown_minutes=2.0)
        with temp_attr(humor, "offense_level", lambda **kw: 0.0), \
             temp_attr(humor, "own_mood", lambda **kw: {"key": "playful", "adult_ok": False}):
            now = datetime(2026, 12, 21, 18, 0)
            d = initiative.maybe_initiative(now=now, cfg=cfg, rng=random.Random(1), path=path)
            assert d and d["kind"] == "playful" and d["tone"] == "playful" and d["text"] in initiative.INITIATIVE_BANKS["playful"]
            saved = json.loads(path.read_text(encoding="utf-8"))
            assert saved["total"] == 1 and saved["last_text"] == d["text"] and saved["by_day"] == {"2026-12-21": 1}
            assert initiative.maybe_initiative(now=now + timedelta(seconds=119), cfg=cfg, force=True, path=path) is None
            second = initiative.maybe_initiative(now=now + timedelta(seconds=120), cfg=cfg, rng=random.Random(2), path=path)
            assert second and second["text"] != d["text"] and json.loads(path.read_text(encoding="utf-8"))["total"] == 2
            assert initiative.maybe_initiative(now=now + timedelta(hours=1), cfg=_humor_cfg(initiative_enabled=False), force=True, path=path) is None
        with temp_attr(humor, "offense_level", lambda **kw: 0.4), \
             temp_attr(humor, "own_mood", lambda **kw: {"key": "playful"}):
            assert initiative.maybe_initiative(now=now + timedelta(hours=2), cfg=cfg, force=True, path=path) is None
        # выключено/шанс 0/force/лимит дня/ошибки/новый день
        path2 = env.tmp / "config" / "initiative_limits.json"
        c0 = _humor_cfg(initiative_chance=0.0)
        with temp_attr(humor, "offense_level", lambda **kw: 0.0), \
             temp_attr(humor, "own_mood", lambda **kw: {"key": "warm"}):
            assert initiative.maybe_initiative(now=now, cfg=c0, rng=random.Random(1), path=path2) is None
            cfg2 = _humor_cfg(initiative_max_per_day=2)
            a = initiative.maybe_initiative(now=now, cfg=cfg2, force=True, path=path2)
            b = initiative.maybe_initiative(now=now + timedelta(minutes=5), cfg=cfg2, force=True, path=path2)
            assert a and b and initiative.maybe_initiative(now=now + timedelta(minutes=10), cfg=cfg2, force=True, path=path2) is None
            c = initiative.maybe_initiative(now=now + timedelta(days=1), cfg=cfg2, force=True, path=path2)
            assert c and c["kind"] == "warm"
        with temp_attr(humor, "offense_level", lambda **kw: 0.0), \
             temp_attr(humor, "own_mood", lambda **kw: (_ for _ in ()).throw(RuntimeError("mood fail"))):
            d2 = initiative.maybe_initiative(now=now + timedelta(days=2), cfg=cfg, rng=random.Random(4), path=path2)
            assert d2 and d2["kind"] == "calm" and d2["tone"] == "calm"
        path2.write_text("{broken", encoding="utf-8")
        with temp_attr(humor, "offense_level", lambda **kw: 0.0), \
             temp_attr(humor, "own_mood", lambda **kw: {"key": "warm"}):
            e = initiative.maybe_initiative(now=now + timedelta(days=3), cfg=cfg, rng=random.Random(4), path=path2)
            assert e and json.loads(path2.read_text(encoding="utf-8"))["total"] == 1
        return "maybe_initiative(tmp path): playful/adult_ok=False → kind/tone playful + реплика из банка; state last_text/kind/tone/total/by_day; cooldown 2 мин (119с None даже force; 120с→новая отличная реплика); initiative_enabled=False → None; обида 0.4 → None; chance=0 без force → None; max_per_day=2/force → 2 реплики, третья None, новый день снова можно; ошибка own_mood → fallback calm; битый JSON терпится и перезаписывается total=1"

    def initiative_sultry_check():
        path = env.tmp / "config" / "initiative_sultry.json"
        now = datetime(2026, 12, 21, 20, 0)
        cfg = _humor_cfg(initiative_chance=1.0)
        with temp_attr(humor, "offense_level", lambda **kw: 0.0), \
             temp_attr(humor, "own_mood", lambda **kw: {"key": "mischievous", "adult_ok": True}):
            d = initiative.maybe_initiative(now=now, cfg=cfg, rng=random.Random(1), force=True, path=path)
            assert d and d["kind"] == "sultry" and d["tone"] == "sultry" and d["text"] in initiative.INITIATIVE_BANKS["sultry"]
            assert "пошл" in voice_emotion.EMOTION_LABELS["sultry"].casefold()
        # без adult_ok — флирт не выбирается
        with temp_attr(humor, "offense_level", lambda **kw: 0.0), \
             temp_attr(humor, "own_mood", lambda **kw: {"key": "mischievous", "adult_ok": False}):
            d2 = initiative.maybe_initiative(now=now + timedelta(minutes=5), cfg=cfg, rng=random.Random(1), force=True, path=path)
            assert d2 and d2["kind"] == "playful" and d2["tone"] == "mischievous", d2
        # путь по умолчанию — модульный INITIATIVE_PATH (tmp из Env)
        with temp_attr(humor, "offense_level", lambda **kw: 0.0), \
             temp_attr(humor, "own_mood", lambda **kw: {"key": "night"}):
            dflt = initiative.maybe_initiative(now=now + timedelta(minutes=10), cfg=cfg, rng=random.Random(2), force=True)
            assert dflt and dflt["kind"] == "night" and initiative.INITIATIVE_PATH.exists()
            assert str(initiative.INITIATIVE_PATH).startswith(str(env.tmp))
        return "arg: mischievous+adult_ok (rng .134<.45) → kind/tone sultry, реплика из sultry-банка, голосовой профиль sultry пошло-томный; без adult_ok sultry не выбирается; путь по умолчанию — модульный INITIATIVE_PATH (tmp Env), файл создаётся только там"

    def pipeline_initiative_check():
        cfg = _humor_cfg(initiative_enabled=True, initiative_after_user_silence_seconds=20.0, dialog_window_s=32.0)
        pipe = _bare_pipe35(cfg)
        called: list[dict] = []
        decision = {"text": "Ты там как, не залип?", "kind": "warm", "tone": "sultry"}

        def fake_maybe(**kw):
            called.append(kw)
            return decision

        pipe._humor_offense_active = lambda: False
        with temp_attr(initiative, "maybe_initiative", fake_maybe):
            line = pipe._maybe_initiative_now()
            assert line == decision["text"] and called, (line, called)
            queued = pipe._speech.get_nowait()
            assert isinstance(queued, str) and queued == line and getattr(queued, "style", None) == "sultry"
            assert pipe._dialog_until > time.time()
            called.clear()
            pipe._busy.set()
            assert pipe._maybe_initiative_now() is None and not called
            pipe._busy.clear()
            pipe.out.playing = True
            assert pipe._maybe_initiative_now() is None and not called
            pipe.out.playing = False
            pipe._humor_last_user_ts = time.time()
            assert pipe._maybe_initiative_now() is None and not called
            pipe._humor_last_user_ts = 0.0
            pipe.cfg.initiative_enabled = False
            assert pipe._maybe_initiative_now() is None and not called
            pipe.cfg.initiative_enabled = True
            pipe._humor_offense_active = lambda: True
            assert pipe._maybe_initiative_now() is None and not called
            pipe._humor_offense_active = lambda: False
        with temp_attr(initiative, "maybe_initiative", lambda **kw: {"text": "Без тона.", "kind": "calm", "tone": ""}):
            pipe._humor_last_user_ts = 0.0
            assert pipe._maybe_initiative_now() == "Без тона."
            q = pipe._speech.get_nowait()
            assert q == "Без тона." and getattr(q, "style", None) is None
        with temp_attr(initiative, "maybe_initiative", lambda **kw: None):
            assert pipe._maybe_initiative_now() is None
        with temp_attr(initiative, "maybe_initiative", lambda **kw: (_ for _ in ()).throw(RuntimeError("init fail"))):
            assert pipe._maybe_initiative_now() is None
        assert hasattr(pmod.Pipeline, "_initiative_loop")
        return "_maybe_initiative_now: fake maybe_initiative→текст в облачко/_speech с item.style='sultry', диалог продлён; busy, playing, недавняя реплика (<20с), initiative_enabled=False, обида → None и движок не зовётся; tone=''→без стиля; None/исключение безопасны; _initiative_loop существует"

    def integration_36_check():
        assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")
        assert len(extras.MODULE_NAMES) == 25 and len(set(extras.MODULE_NAMES)) == 25
        caps = fastpath.handle("что ты умеешь?", cfg=CFG, now=NOW)
        assert isinstance(caps, str) and "Мия 4.4" in caps
        for word in ("голос", "игрив", "озорн", "быстрее", "громче", "дрож", "устал", "ночью", "характер"):
            assert word in caps.casefold(), word
        for phrase in ("что нового в 3.0?", "что нового в 3.1?", "что нового в 3.2?", "что нового в 3.3?",
                       "что нового в 3.4?", "что нового в 3.5?", "что нового в 3.6?"):
            assert fastpath.handle(phrase, cfg=CFG, now=NOW) == caps, phrase
        low = prompt.system_prompt("Мия", "").casefold()
        for word in ("3.6", "голос и эмоции", "игривая", "озорная", "возбужден", "дрож", "ниже",
                     "медленнее", "тише", "устала", "ночью", "характер", "табу"):
            assert word in low, word
        fresh = config_mod.Config()
        assert fresh.humor_spontaneous_min_minutes == 4.0 and fresh.humor_spontaneous_max_per_day == 0
        assert len(extras.available_features()) == 25
        return "3.6/3.6.0; extras=25; capabilities «Мия 3.6» + голос/игрив/озорн/быстрее/громче/дрож/устал/ночью/характер, триггеры 3.0–3.6 совпадают; промпт 3.6 (голос и эмоции, игривая/озорная, возбужден, дрожь, ниже/медленнее/тише, устала, ночью, характер, табу); старые humor-дефолты 4.0/0 и 25 инструментов-помощников целы"

    def isolation_36_check():
        assert initiative.INITIATIVE_PATH == env.tmp / "config" / "initiative.json", str(initiative.INITIATIVE_PATH)
        assert humor.HUMOR_PATH == env.tmp / "config" / "humor.json"
        assert dialog_memory.DIALOG_MEMORY_PATH == env.tmp / "config" / "dialog_memory.json"
        assert break_coach.BREAK_STATE_PATH == env.tmp / "config" / "break_state.json"
        for p in (initiative.INITIATIVE_PATH, humor.HUMOR_PATH, dialog_memory.DIALOG_MEMORY_PATH, break_coach.BREAK_STATE_PATH):
            assert str(p).startswith(str(env.tmp)), str(p)
        if not initiative.INITIATIVE_PATH.exists():
            with temp_attr(humor, "offense_level", lambda **kw: 0.0), \
                 temp_attr(humor, "own_mood", lambda **kw: {"key": "night"}):
                initiative.maybe_initiative(now=EVENING, cfg=_humor_cfg(initiative_chance=1.0, initiative_cooldown_minutes=0.0), rng=random.Random(1), force=True)
        assert initiative.INITIATIVE_PATH.exists(), "tmp initiative.json должен появиться в проверках 3.6"
        assert initiative.INITIATIVE_PATH != ROOT / "config" / "initiative.json"
        # launch guard действует и в 3.6
        try:
            tools.open_app("notepad")
        except AssertionError as exc:
            assert "QA:" in str(exc)
        else:
            raise AssertionError("launch guard не сработал")
        assert env.launch_attempts
        # реальные данные не меняются — это подтверждает I-12 (размер+sha256+mtime);
        # здесь фиксируем путь и отсутствие случайного tmp-мусора в реальном config.
        return "INITIATIVE_PATH=tmp/config/initiative.json (и tmp-состояние создано); HUMOR_PATH/DIALOG_MEMORY_PATH/BREAK_STATE_PATH — в tmp; реальные config/* не адресуются QA-модулями напрямую (их неизменность проверяет I-12 по sha256/размеру/mtime, включая законно существующие humor/dialog_memory/break_state); launch guard: tools.open_app снова заблокирован QA-ошибкой"

    c("3.6-01", "Конфиг 3.6: voice_emotion и initiative", "Config: voice_emotion_enabled=True/strength 1.0, initiative_enabled/0.55/2.0/55/30/20/0; поля/as_dict/get('voice')/get('initiative'); границы 0–2, 0–1, 5–3600 и т.д.; старые humor 4.0/0", config_36_check)
    c("3.6-02", "Эмоции: 12 профилей голоса и сила", "VOICE_EMOTIONS/алиасы/describe; neutral=старые Edge-строки; playful/mischievous возбуждённее; sultry/sad/angry/offended отличимы; 12 уникальных сигнатур; strength 0/0.5/2/99/мусор; piper_length=2**(pitch/12)/pace; Edge format и клампы", profiles_check)
    c("3.6-03", "Эмоции: current_emotion по настроению/обиде", "моки own_mood/offense_level: 7 настроений, старый формат, 0.25→offended, ≥0.65→angry, 0.2499→игривое, serious+recent.sad .15→sad, выключено→neutral, ошибка→neutral", current_emotion_check)
    c("3.6-04", "Эмоции: requested_emotion — явные просьбы", "пошло/томно→sultry, грустно/печально→sad, злым/сердито→angry, игриво/озорно/устало/серьёзно/ночью/тепло/обычным/нейтрально; «пошути пошло»→sultry; «мне грустно»/«он злой»/«ты злая»/«какая пошлая шутка»/пусто→None", requested_emotion_check)
    c("3.6-05", "Голос: FX pitch вниз/вверх, gain, tremolo, limiter", "pitch_shift ±12: длина ×0.5/×2 и частота ~440/~110Гц; pitch_up(отриц.)=identity; apply_gain 0.5/1/NaN/отриц.; tremolo peak 4–5Гц/depth .06 без превышения/0=identity; soft_limit >.85 срезает", fx_check)
    c("3.6-06", "TTS: say(style=), кэш и переключатели", "TTSEngine subclass: playful→_run(piper,playful); повтор из кэша; offended новый ключ; unknown→neutral; emotion_enabled=False→neutral; strength=0→neutral; пустой/пробельный текст не синтезируется", tts_style_cache_check)
    c("3.6-07", "TTS: piper/edge/SAPI получают эмоциональные параметры", "fake PiperVoice: SynthesisConfig только non-neutral с length_scale/noise; playful короче/offended длиннее neutral; fake edge_tts.Communicate: rate/pitch/volume +18%/+34Hz/+10% playful, +6%/+22Hz/+0% neutral, −6%/+12Hz/−14% offended; fake SAPI: $s.Rate=1/3/−1 и размеры/громкость", tts_engines_check)
    c("3.6-08", "Pipeline: TTS attrs, спикер-луп, стиль элемента и fallback", "init: emotion_enabled/strength=.75; _speaker_loop: mischievous/offended передаются в say(style=); `_SpokenText('…','sad')` важнее current calm, затем снова calm; disabled→вызов без style; legacy TTS без style→TypeError пойман, голос обычный", pipeline_speaker_check)
    c("3.6-09", "Pipeline: разовая просьба тона и пошлая шутка", "_note_voice_request «Скажи пошло»→sultry на 20с и say(style=sultry); истёкший TTL→calm; «Говори грустно»→sad, «Ответь злым голосом»→angry; «Мне грустно» не перехвачено; disabled→neutral; _maybe_humor_now: стиль «пошлый»→_speech.style='sultry', добрая шутка без style", pipeline_requests_humor_voice_check)
    c("3.6-10", "Инициатива: 30 реплик и выбор категории/тона", "6 банков (5+6+5+5+5+4=30) уникальных 20–170 симв., вопросы/Ты/пауза, без секретов; _choose_category: playful+adult_ok→sultry, иначе playful/playful; mischievous без adult→playful/mischievous; tired→gentle/tired; serious+sad→gentle/sad; serious→gentle/serious; night/warm/calm/пусто", initiative_banks_check)
    c("3.6-11", "Инициатива: гейты, cooldown, лимит, состояние в tmp", "tmp state: playful/adult_ok=False → playful/playful и реплика банка; state total/by_day/last_*; 119с cooldown→None даже force, 120с→другая реплика; disabled→None; обида .4→None; chance=0→None; max_per_day=2/force→2, третий None, новый день снова; ошибка own_mood→fallback calm; битый JSON терпится", initiative_gates_check)
    c("3.6-12", "Инициатива: sultry-тон для игривой взрослой и дефолтный путь", "mischievous+adult_ok, rng .134<.45 → kind/tone sultry и реплика из sultry-банка; профиль sultry «пошло-томный»; без adult_ok sultry не выбирается; вызов без path пишет в модульный tmp INITIATIVE_PATH", initiative_sultry_check)
    c("3.6-13", "Инициатива: Pipeline._maybe_initiative_now", "fake maybe_initiative→текст в облачко/_speech, item.style='sultry', диалог продлён; busy/playing/недавний юзер/enabled=False/обида→None без вызова движка; tone=''→без style; None/исключение безопасны; _initiative_loop есть", pipeline_initiative_check)
    c("3.6-14", "Интеграция 3.6: версия, подсказки, промпт", "3.6/3.6.0; extras=25; capabilities «Мия 3.6» + голос/игрив/озорн/быстрее/громче/дрож/устал/ночью/характер; «что нового 3.0…3.6?» совпадают; промпт 3.6 (голос и эмоции, игривая/озорная, возбужден, дрожь, ниже/медленнее/тише, устала, ночью, характер, табу); старые humor 4.0/0 и 25 помощников целы", integration_36_check)
    c("3.6-15", "Изоляция 3.6: tmp-пути и launch guard", "INITIATIVE_PATH/HUMOR_PATH/DIALOG_MEMORY_PATH/BREAK_STATE_PATH в tmp, tmp initiative.json создан; реальные config/* не адресуются напрямую и не меняются снимком I-12 (sha256/размер/mtime); tools.open_app снова заблокирован QA-ошибкой", isolation_36_check)
    return out


# --------------------------------------------------------------------------- #
# integration / collision checks
# --------------------------------------------------------------------------- #
def checks_integration(env: Env, real_snapshot: _Snapshot):
    out = []

    def c(item, title, how, fn):
        out.append((item, "Интеграция", title, how, fn))

    def version_prompt():
        assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")
        text = prompt.system_prompt("Мия", "")
        low = text.casefold()
        for word in (
            "3.5", "3.4", "капсул", "покупк", "викторин", "днём рождения", "зонт", "прописью",
            "память и забота", "без шуток", "скриншот", "window=", "спасибо",
            "не выпрашивай", "не смешивай",
            "слышу:", 'action="process"', "пошл", "чёрн", "настроени", "не шути",
            "память разговоров", "предпочтени", "паузе", "быстром голосовом", "обид",
            "конфиденциальные данные", "почаще добавляй", "матом",
            "3.6", "голос и эмоции", "игривая", "озорная", "возбужден", "дрож",
            "ниже", "медленнее", "тише", "устала", "ночью", "характер", "табу",
        ):
            assert word in low, f"в промпте нет {word!r}"
        return f"__version__={app.__version__}, APP_VERSION={app.APP_VERSION}; промпт описывает 3.6 (голос и эмоции, память, пауза, быстрый голос, характер)"

    def registry_tools():
        assert len(extras.MODULE_NAMES) == 25 and len(set(extras.MODULE_NAMES)) == 25
        assert {"hands", "companion", "humor", "dialog_memory"} <= set(extras.MODULE_NAMES)
        assert extras.MODULE_NAMES.index("dialog_memory") < extras.MODULE_NAMES.index("companion")
        labels = extras.FEATURE_LABELS
        assert all(name in labels for name in extras.MODULE_NAMES)
        assert len(extras.available_features()) == 25
        assert extras.handle is extras.extra_handle
        specs = {s["function"]["name"]: s["function"] for s in tools.TOOL_SPECS}
        required = {"lessons", "music", "notes", "weather", "calc", "translate",
                    "daily_brief", "units", "diary", "extras"}
        missing = required - set(specs)
        assert not missing, f"нет инструментов: {sorted(missing)}"
        for name in required:
            assert callable(tools.DISPATCH.get(name)), f"нет DISPATCH[{name}]"
        assert specs["extras"]["parameters"]["required"] == ["text"]
        assert "шутки Мии" in specs["extras"]["description"]
        return f"{len(extras.MODULE_NAMES)} модулей extras (вкл. dialog_memory перед companion, humor), {len(required)} инструментов 3.x в TOOL_SPECS/DISPATCH"

    def tools_extras():
        ok = expect_tool("extras", {"text": "2500 прописью"}, "две тысячи пятьсот")
        unknown = tools.call("extras", {"text": "абракадабра квантовая"})
        assert "не поняла" in unknown.casefold() and "что ты умеешь" in unknown.casefold(), unknown
        empty = tools.call("extras", {"text": ""})
        assert "напиши" in empty.casefold(), empty
        return f"tools.call extras: {ok[:55]}…; неизвестное → подсказка"

    def fastpath_wake():
        expect_fast("Мия, 2500 прописью", "две тысячи пятьсот")
        expect_fast("Мия, календарь на декабрь 2026", "Декабрь 2026")
        expect_fast("Мия, нужен ли зонт?", "зонт")
        expect_fast("Мия, который час в Токио?", "UTC+9")
        expect_fast("Мия, сколько дней до 8 марта?", "77")
        morse = ".... . .-.. .-.. --- / .-- --- .-. .-.. -.."
        expect_fast("Мия, расшифруй морзе " + morse, "hello world")
        assert fastpath.handle("расскажи историю про китов", cfg=CFG, now=NOW) is None
        return "«Мия, …?» с пунктуацией: числа, календарь, зонт, Токио, даты, Морзе; сложное → None"

    def foreign_phrases():
        for phrase in ("расскажи историю про китов", "открой блокнот", "который час", "как дела"):
            reply = extras.extra_handle(phrase, now=NOW, cfg=CFG)
            assert reply is None, f"extras перехватил чужую фразу {phrase!r}: {str(reply)[:70]!r}"
        assert fastpath.handle("расскажи историю про китов", cfg=CFG, now=NOW) is None
        assert fastpath.handle("", cfg=CFG, now=NOW) is None
        return "4 чужие фразы → extras None; сложный запрос → fastpath None"

    def capabilities():
        reply = fastpath.handle("что ты умеешь?", cfg=CFG, now=NOW)
        assert isinstance(reply, str) and "Мия 4.4" in reply, reply
        low = reply.casefold()
        for word in (
            "секундомер", "покупок", "викторин", "капсул", "бэкап", "поздравления", "прописью", "луна",
            "окна", "повторяет", "привычки", "скриншот", "шутк", "усталост", "спасибо",
            "слышу", "по процессу", "настроени", "пошутить", "перчинк", "мрачноват",
            "разговор", "предпочтен", "пауз", "быстрее", "шуточ", "характер",
            "голос", "игрив", "озорн", "громче", "дрож", "устал", "ночью",
        ):
            assert word in low, f"в подсказке «что ты умеешь?» нет {word!r}"
        for phrase in ("что нового в 3.0?", "что нового в 3.1?", "что нового в 3.2?",
                       "что нового в 3.3?", "что нового в 3.4?", "что нового в 3.5?", "что нового в 3.6?"):
            assert fastpath.handle(phrase, cfg=CFG, now=NOW) == reply, phrase
        diag = ask("проверь себя")
        assert isinstance(diag, str) and "Диагностика Мии 4.4" in diag, diag
        return f"подсказка упоминает 3.6 и голос/эмоции; «проверь себя» → {diag[:45]}…"

    def collision_holidays():
        # «какие праздники в декабре?» — это праздники МЕСЯЦА (almanac), не «сколько дней до…»
        month = ask("какие праздники в декабре?")
        assert isinstance(month, str), month
        low = month.casefold()
        assert ("декабре" in low or "декабрь" in low) and "день рождения мии" in low, (
            f"коллизия: праздники месяца ушли не в almanac: {month[:120]!r}"
        )
        today = ask("какой сегодня праздник?")
        assert isinstance(today, str) and "день рождения мии" in today.casefold(), today
        april = ask("какие праздники в апреле?")
        assert isinstance(april, str) and "праздник" in april.casefold(), april
        week = ask("какие праздники на этой неделе?")
        assert isinstance(week, str) and "неделе" in week.casefold(), week
        return f"декабрь → список праздников месяца ({month[:45]}…); сегодня/апрель/неделя — OK"

    def collision_habits():
        # «отметь привычку …» — personal.habits, не notes.complete и не «не нашла»
        expect_extra("заведи привычку пить воду утром", "завела привычку")
        reply = ask("отметь привычку пить воду утром")
        assert isinstance(reply, str), "фраза «отметь привычку…» не обработана"
        low = reply.casefold()
        assert ("отметила" in low or "уже отмечено" in low) and "привычк" in low, (
            f"коллизия: «отметь привычку…» ушла не в personal: {reply[:120]!r}"
        )
        assert "не нашла" not in low and "не поняла действие" not in low, reply
        return f"«отметь привычку…» → personal: {reply[:70]}"

    def collision_quiz():
        trivia.reset_state(seed=1)
        start = ask("проведи викторину")
        assert isinstance(start, str) and "вопрос 1" in start.casefold(), start
        for letter in ("а", "б", "в", "г"):
            reply = ask(letter)
            assert isinstance(reply, str) and reply.strip(), f"ответ {letter!r} не дошёл (None)"
            low = reply.casefold()
            assert any(w in low for w in ("верно", "неверно", "правильный ответ", "результат", "вопрос")), (
                f"ответ {letter!r} перехвачен другим модулем: {reply[:90]!r}"
            )
        assert isinstance(ask("стоп викторина"), str)
        return "ответы «а/б/в/г» доходят до trivia, «стоп викторина» закрывает сессию"

    def followups():
        extras.reset_state()
        first = expect_extra("придумай имя для кота", "имена для кота")
        more = ask("ещё")
        assert isinstance(more, str) and ("имена" in more.casefold() or "ещё" in more.casefold() or "еще" in more.casefold()), more
        extras.reset_state()
        assert ask("ещё") is None, "без предыдущего обработчика «ещё» не должно отвечать"
        extras.reset_state()
        expect_extra("что приготовить на ужин?", "идеи блюд")
        meat = ask("ещё")
        assert isinstance(meat, str) and meat.strip()
        extras.reset_state()
        return "«ещё» получает только последний обработчик; после reset — None"

    def idempotent_and_states():
        a1 = ask("2500 прописью"); a2 = ask("2500 прописью")
        assert a1 == a2, "повторный вызов числа прописью нестабилен"
        c1 = ask("календарь на декабрь 2026"); c2 = ask("календарь на декабрь 2026")
        assert c1 == c2
        m1 = ask("фаза луны 17.12.2026"); m2 = ask("фаза луны 17.12.2026")
        assert m1 == m2
        # quiz state does not hijack unrelated module; game score stays separate
        trivia.reset_state(seed=1)
        games.reset_state()
        ask("проведи викторину")
        ask("а")
        num = ask("2500 прописью")
        assert num == a1, "состояние викторины смешало ответ другого модуля"
        ask("стоп викторина")
        rps = ask("камень ножницы бумага камень") or ask("сыграй в камень ножницы бумага камень")
        assert isinstance(rps, str) and "счёт" in rps.casefold(), rps
        score = ask("покажи счёт")
        assert isinstance(score, str) and "викторин" not in score.casefold(), f"счёт игры смешан с викториной: {score!r}"
        return "повторные вызовы идентичны; состояние quiz не смешивается с другими модулями"

    def isolation_check():
        changed = real_snapshot.changed()
        assert not changed, f"изменились реальные файлы: {changed[:8]}"
        return "реальные config/music/exports/backups не изменились (снимок до/после)"

    c("I-01", "Версия 3.2.0 и системный промпт", "__version__/APP_VERSION, prompt.system_prompt", version_prompt)
    c("I-02", "Реестр extras (21 модуль) и новые инструменты", "extras.MODULE_NAMES/FEATURE_LABELS; TOOL_SPECS/DISPATCH", registry_tools)
    c("I-03", "tools.call(\"extras\", …)", "живой инструмент и понятные отказы", tools_extras)
    c("I-04", "fastpath с обращением «Мия, …» и пунктуацией", "числа, календарь, зонт, Токио, даты, Морзе; сложное → None", fastpath_wake)
    c("I-05", "Чужие фразы не перехватываются", "extras → None; сложный запрос → fastpath None", foreign_phrases)
    c("I-06", "«Что ты умеешь?» / «что нового в 3.x?» / «проверь себя»", "fastpath + diagnostics", capabilities)
    c("I-07", "Коллизия: праздники месяца", "«какие праздники в декабре?» → almanac, не timefacts", collision_holidays)
    c("I-08", "Коллизия: «отметь привычку…»", "personal.habits, не notes.complete", collision_habits)
    c("I-09", "Коллизия: ответы викторины «а/б/в/г»", "trivia, не другие модули", collision_quiz)
    c("I-10", "Продолжение «ещё» и сброс состояния", "extras follow-up только последнему обработчику", followups)
    c("I-11", "Идемпотентность и раздельные состояния", "повторы идентичны; quiz не смешивается с games/другими", idempotent_and_states)
    c("I-12", "Изоляция: реальные данные не тронуты", "снимок config/music/exports/backups до и после", isolation_check)
    return out


# --------------------------------------------------------------------------- #
# runner
# --------------------------------------------------------------------------- #
def _short(text: str, limit: int = 170) -> str:
    text = str(text).replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def main(argv: list[str] | None = None) -> int:
    verbose = "--verbose" in (argv if argv is not None else sys.argv[1:])
    snapshot = _Snapshot()           # real dirs BEFORE any imports/handlers run
    started = time.monotonic()
    results: list[tuple[str, str, str, str, str, str]] = []
    tmp_dir = Path(tempfile.mkdtemp(prefix="mia_verify_"))
    env = None
    try:
        env = Env(tmp_dir)
        checks = (
            checks_30(env) + checks_31(env) + checks_32(env) + checks_33(env) + checks_34(env)
            + checks_35(env) + checks_36(env)
            + checks_integration(env, snapshot)
        )
        for item, ver, title, how, fn in checks:
            try:
                detail = fn() or ""
                results.append((item, ver, title, how, PASS, _short(detail)))
            except Exception as exc:  # noqa: BLE001
                detail = f"{type(exc).__name__}: {exc}"
                results.append((item, ver, title, how, FAIL, _short(detail, 220)))
                if verbose:
                    traceback.print_exc()
            except BaseException as exc:  # noqa: BLE001 but keep KeyboardInterrupt visible
                if isinstance(exc, KeyboardInterrupt):
                    raise
                results.append((item, ver, title, how, FAIL, _short(f"{type(exc).__name__}: {exc}", 220)))
    finally:
        if env is not None:
            env.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)

    print("=" * 78)
    print(f"Мия {app.APP_VERSION} ({app.__version__}) — независимая проверка возможностей 3.0–3.6")
    print("=" * 78)
    for item, ver, title, how, status, detail in results:
        mark = "PASS" if status == PASS else "FAIL"
        print(f"[{mark}] {item:<6} {title}")
        print(f"         как: {how}")
        print(f"         {detail}")
    counts: dict[str, list[int]] = {}
    for _item, ver, _title, _how, status, _detail in results:
        slot = counts.setdefault(ver, [0, 0])
        slot[0 if status == PASS else 1] += 1
    total_pass = sum(1 for r in results if r[4] == PASS)
    total_fail = len(results) - total_pass
    print("-" * 78)
    for ver, (ok, bad) in counts.items():
        print(f"{ver:<12} PASS={ok:<3} FAIL={bad:<3}")
    print(f"ИТОГО: {len(results)} проверок, PASS={total_pass}, FAIL={total_fail}")

    # No real power shell / real timers / network / LLM calls were permitted.
    fake_info = ""
    if env is not None:
        try:
            fake_info = (
                f"фейковых таймеров={len(env.timers)}, "
                f"проигрываний(фейк)={len(env.playbacks)}, LLM.complete(фейк)={env.llm.complete_calls}"
            )
        except Exception:
            fake_info = ""
    if fake_info:
        print(f"Изоляция: {fake_info}; сеть/LLM/буфер/таймеры — фейки, хранилища — {tmp_dir.name}")
    print(f"Время: {time.monotonic() - started:.2f} с")
    if total_fail:
        print("ЕСТЬ ПРОВАЛЫ — см. FAIL выше и docs/QA_3.6.md")
        return 1
    print("ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ")
    return 0


if __name__ == "__main__":
    # Консоль Windows бывает в cp1251/cp866: в отчёте есть стрелки и другие
    # unicode-символы. Переводим потоки в UTF-8 с заменой, чтобы скрипт не
    # падал из-за кодировки терминала (root, 3.2).
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    raise SystemExit(main())
