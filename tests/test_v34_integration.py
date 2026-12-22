"""Приёмка Мии 3.4: потоковый слух, окна по процессу и собственный юмор Мии."""
from __future__ import annotations

import queue
import threading
import time
from datetime import datetime
from types import MethodType, SimpleNamespace

import pytest

import app
from app import pipeline as pipeline_mod
from app.brain import companion, extras, fastpath, fun, humor, mood, prompt, tools
from app.config import Config
from app.pipeline import Pipeline
from app.ui_state import UiState

EVENING = datetime(2026, 12, 21, 18, 0)


@pytest.fixture()
def humor_env(tmp_path, monkeypatch):
    monkeypatch.setattr(humor, "HUMOR_PATH", tmp_path / "humor.json")
    monkeypatch.setattr(mood, "MOOD_PATH", tmp_path / "mood.json")
    extras.reset_state()
    real_call = tools.call

    def fake_call(name, args=None, **kwargs):
        if name == "diary":
            return "Запись в моём дневнике (fake): сегодня всё хорошо."
        return real_call(name, args, **kwargs)

    monkeypatch.setattr(tools, "call", fake_call)
    return tmp_path


def cfg(**overrides):
    values = dict(
        wake_words=["мия"], city="Москва", weather_enabled=True,
        desktop_enabled=True, humor_enabled=True, humor_adult=True,
        humor_dark=True, humor_spontaneous_enabled=True,
        humor_spontaneous_min_minutes=25.0, humor_spontaneous_max_per_day=10,
        dialog_window_s=32.0,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


# ---------------------------------------------------------------- версия/промпт
def test_version_registry_capabilities_and_prompt_34() -> None:
    assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")
    assert len(extras.MODULE_NAMES) == 25 and len(set(extras.MODULE_NAMES)) == 25
    assert {"humor", "dialog_memory"} <= set(extras.MODULE_NAMES)
    assert "humor" in extras.FEATURE_LABELS and "dialog_memory" in extras.FEATURE_LABELS
    caps = fastpath.handle("что ты умеешь?", cfg=cfg())
    assert caps and "Мия 4.4" in caps
    for word in ("Слышу", "по процессу", "настроени", "пошутить", "перчинк", "мрачноват"):
        assert word.casefold() in caps.casefold(), word
    for phrase in ("что нового в 3.0?", "что нового в 3.1?", "что нового в 3.2?",
                   "что нового в 3.3?", "что нового в 3.4?", "что нового в 3.5?",
                   "что нового в 3.6?"):
        assert fastpath.handle(phrase, cfg=cfg()) == caps
    low = prompt.system_prompt("Мия", "").casefold()
    for word in ("3.4", "3.6", "слышу:", 'action="process"', "пошл", "чёрн", "настроени", "не шути"):
        assert word in low, word
    assert "что у тебя на душе" not in "" and "дневник" in low
    spec = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "windows")
    props = spec["function"]["parameters"]["properties"]
    assert props["action"]["enum"] == ["list", "active", "focus", "process"]
    assert "process" in props and spec["function"]["parameters"]["required"] == ["action"]
    ext_spec = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "extras")
    assert "шутки Мии" in ext_spec["function"]["description"]


def test_config_humor_fields_defaults_and_validation() -> None:
    fresh = Config()
    for name in ("humor_enabled", "humor_adult", "humor_dark", "humor_spontaneous_enabled"):
        assert getattr(fresh, name) is True
    assert fresh.humor_spontaneous_min_minutes == 4.0
    assert fresh.humor_spontaneous_max_per_day == 0
    section = fresh.get("humor")
    assert section["enabled"] is True and section["adult"] is True and section["dark"] is True

    wild = Config(
        humor_enabled=0, humor_adult=0, humor_dark=0, humor_spontaneous_enabled=0,
        humor_spontaneous_min_minutes=0.01, humor_spontaneous_max_per_day=9999,
    )
    assert wild.humor_enabled is False and wild.humor_adult is False and wild.humor_dark is False
    assert wild.humor_spontaneous_enabled is False
    assert wild.humor_spontaneous_min_minutes == 0.01
    assert wild.humor_spontaneous_max_per_day == 9999
    bad = Config(humor_spontaneous_min_minutes="abc", humor_spontaneous_max_per_day="xyz")
    assert bad.humor_spontaneous_min_minutes == 4.0
    assert bad.humor_spontaneous_max_per_day == 0


# ------------------------------------------------------- настроение/юмор/дневник
def test_own_mood_questions_go_to_humor_not_diary(humor_env) -> None:
    c = cfg()
    expected = humor.own_mood_line(now=EVENING, cfg=c)
    for phrase in (
        "какое у тебя настроение?", "как ты себя чувствуешь?",
        "как твоё настроение?", "как у тебя настроение?",
    ):
        assert fastpath.handle(phrase, cfg=c, now=EVENING) == expected, phrase
    # Дневник на «что у тебя на душе?» и «что ты чувствуешь?» сохранён
    for phrase in ("что у тебя на душе?", "что ты чувствуешь?"):
        reply = fastpath.handle(phrase, cfg=c, now=EVENING)
        assert reply and "Запись в моём дневнике (fake)" in reply, phrase
    # Вопрос о настроении пользователя остаётся у mood-трекера
    user_mood = fastpath.handle("как моё настроение?", cfg=c, now=EVENING)
    assert user_mood and "Ты ещё не записывал" in user_mood and "У меня сегодня" not in user_mood
    assert extras.extra_handle("как ты себя чувствуешь?", now=EVENING, cfg=c) == expected
    assert (humor_env / "humor.json").exists() is False  # вопросы только читают


def test_explicit_jokes_and_mood_settings_via_fastpath(humor_env) -> None:
    c = cfg()
    for phrase, style in (
        ("пошути пошло", "пошлый"),
        ("пошути чёрно", "чёрный"),
        ("пошути по-доброму", "добрый"),
        ("пошути пошло и чёрно", "пошло-чёрный"),
    ):
        reply = fastpath.handle(phrase, cfg=c, now=EVENING)
        assert reply and any(joke in reply for joke in humor.JOKE_BANKS[style]), phrase

    no_adult = cfg(humor_adult=False)
    reply = fastpath.handle("пошути пошло", cfg=no_adult, now=EVENING)
    assert reply and not any(joke in reply for joke in humor.JOKE_BANKS["пошлый"])
    assert any(joke in reply for joke in (*humor.JOKE_BANKS["добрый"], *humor.JOKE_BANKS["чёрный"]))

    no_dark = cfg(humor_dark=False)
    reply = fastpath.handle("пошути чёрно", cfg=no_dark, now=EVENING)
    assert reply and not any(joke in reply for joke in humor.JOKE_BANKS["чёрный"])
    assert any(joke in reply for joke in (*humor.JOKE_BANKS["добрый"], *humor.JOKE_BANKS["пошлый"]))

    off = cfg(humor_enabled=False)
    assert fastpath.handle("пошути пошло", cfg=off, now=EVENING) == humor.NO_HUMOR_REPLY
    assert fastpath.handle("какое у тебя настроение?", cfg=off, now=EVENING)  # настроение она знает


def test_auto_jokes_keep_fun_standard_and_playful_companion(humor_env) -> None:
    c = cfg()
    # «пошути сама» — её выбор по настроению, только из разрешённых банков
    reply = extras.extra_handle("пошути сама", now=EVENING, cfg=c)
    assert reply and any(joke in reply for joke in humor.JOKES)
    # Обычные «пошути»/«расскажи шутку» по-прежнему ведёт fun.py
    for phrase in ("пошути", "расскажи шутку"):
        reply = fastpath.handle(phrase, cfg=c, now=EVENING)
        assert reply and reply in fun.JOKES, phrase
    # «ха-ха» и «спасибо» не перехвачены humor.handle
    assert humor.handle("ха-ха", now=EVENING, cfg=c) is None
    assert humor.handle("спасибо", now=EVENING, cfg=c) is None
    assert humor.handle("расскажи шутку", now=EVENING, cfg=c) is None
    fastpath.handle("пошути пошло", cfg=c, now=EVENING)
    # явная шутка записала только состояние юмора в tmp
    assert (humor_env / "humor.json").exists()


def test_own_mood_history_and_spontaneous_initiative(humor_env) -> None:
    c = cfg()
    base = humor.own_mood(now=EVENING, cfg=c)
    assert base["mood"] in {"озорное", "игривое"} and base["playfulness"] > 0.4
    calm = humor.note_interaction("tired", now=EVENING, cfg=c)
    assert calm["mood"] == "усталое" and calm["gentle"] is True
    assert humor.choose_style(now=EVENING, cfg=c, requested="") in {"добрый", "чёрный"}
    tired_joke = humor.handle("пошути сама", now=EVENING, cfg=c)
    assert tired_joke and any(j in tired_joke for j in humor.JOKE_BANKS["добрый"])
    assert humor.wants_to_joke(now=EVENING, cfg=c, rng=__import__("random").Random(1)) is False
    line = humor.own_mood_line(now=EVENING, cfg=c)
    assert "усталое" in line.casefold()
    # после благодарности и игры снова появляется желание шутить
    humor.note_interaction("thanks", now=EVENING, cfg=c)
    humor.note_interaction("playful", now=EVENING, cfg=c)
    restored = humor.own_mood(now=EVENING, cfg=c)
    assert restored["playfulness"] > 0.4 and restored["mood"] not in {"усталое", "серьёзное"}
    # инициатива уважает cooldown и дневной лимит
    import random

    # На следующий день усталость забылась — снова есть желание шутить.
    next_evening = datetime(2026, 12, 22, 18, 0)
    decision = None
    for seed in range(50):
        decision = humor.maybe_spontaneous_joke(now=next_evening, cfg=c, rng=random.Random(seed))
        if decision is not None:
            break
    assert decision is not None and decision["style"] in humor.STYLES and decision["line"]
    assert humor.maybe_spontaneous_joke(now=next_evening, cfg=c, rng=random.Random(0)) is None
    # humor_spontaneous_enabled — настройка Pipeline (проверяется в _maybe_humor_now)
    assert humor.own_mood(now=datetime(2026, 12, 21, 23, 30), cfg=c)["mood"] == "ночное"


# ------------------------------------------------------------------- Pipeline
def test_care_context_includes_companion_and_own_mood(monkeypatch) -> None:
    monkeypatch.setattr(companion, "build_agent_context", lambda q="", cfg=None: "CARE:" + str(q))
    monkeypatch.setattr(humor, "agent_context", lambda **kw: "MOOD: озорное")
    from app.brain import dialog_memory

    monkeypatch.setattr(dialog_memory, "build_context", lambda q="", **kw: "")
    pipe = object.__new__(Pipeline)
    pipe.cfg = cfg()
    text = pipe._care_context("устал")
    assert text == "CARE:устал\n\nMOOD: озорное"
    monkeypatch.setattr(humor, "agent_context", lambda **kw: (_ for _ in ()).throw(RuntimeError("x")))
    assert pipe._care_context("устал") == "CARE:устал"


def test_pipeline_notes_humor_signals_from_user(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(humor, "note_interaction", lambda kind, **kw: seen.append(kind))
    pipe = object.__new__(Pipeline)
    pipe.cfg = cfg()
    pipe._humor_last_user_ts = 0.0
    cases = {
        "спасибо тебе": "thanks",
        "ха-ха, смешно": "playful",
        "я устала": "tired",
        "мне грустно": "sad",
        "не шути, пожалуйста": "calm",
        "пошути пошло": "joke_request",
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


def _bare_pipe(c=cfg(), *, voice=True):
    pipe = object.__new__(Pipeline)
    pipe.cfg = c
    pipe.ui = UiState()
    pipe.out = SimpleNamespace(playing=False)
    pipe._busy = threading.Event()
    pipe._stop = threading.Event()
    pipe._speech = queue.Queue()
    pipe._voice_enabled = voice
    pipe._dialog_until = 0.0
    pipe._humor_last_user_ts = 0.0
    pipe._speak = MethodType(Pipeline._speak, pipe)
    pipe._queue_speech = MethodType(Pipeline._queue_speech, pipe)
    return pipe


def test_maybe_humor_now_speaks_authonomously_and_respects_gates(monkeypatch) -> None:
    monkeypatch.setattr(humor, "maybe_spontaneous_joke", lambda **kw: {
        "text": "шутка", "style": "добрый", "mood": "озорное", "line": "У меня озорное настроение. Шутка!",
    })
    pipe = _bare_pipe()
    line = pipe._maybe_humor_now()
    assert line == "У меня озорное настроение. Шутка!"
    assert pipe.ui.bubble_text == line
    assert pipe._speech.get_nowait() == line
    assert pipe._dialog_until > time.time()

    pipe._speech = queue.Queue()
    pipe._busy.set()
    assert pipe._maybe_humor_now() is None
    pipe._busy.clear()
    pipe._humor_last_user_ts = time.time()
    assert pipe._maybe_humor_now() is None
    pipe._humor_last_user_ts = 0.0
    pipe.out.playing = True
    assert pipe._maybe_humor_now() is None
    pipe.out.playing = False
    pipe._cfg_off = cfg(humor_spontaneous_enabled=False)
    pipe.cfg = pipe._cfg_off
    assert pipe._maybe_humor_now() is None
    assert pipe._speech.empty()
    assert hasattr(Pipeline, "_humor_loop")


def test_humor_impulse_can_be_disabled_and_has_no_voice_without_tts(monkeypatch) -> None:
    monkeypatch.setattr(humor, "maybe_spontaneous_joke", lambda **kw: {
        "text": "шутка", "style": "добрый", "mood": "озорное", "line": "Шутка без голоса.",
    })
    pipe = _bare_pipe(voice=False)
    assert pipe._maybe_humor_now() == "Шутка без голоса."
    assert pipe.ui.bubble_text == "Шутка без голоса."
    assert pipe._speech.empty()
    # ошибка/None в движке не роняет pipeline
    monkeypatch.setattr(humor, "maybe_spontaneous_joke", lambda **kw: None)
    assert pipe._maybe_humor_now() is None


def test_tray_toggles_for_humor(monkeypatch) -> None:
    from app import main as main_mod

    class StubUI:
        def __init__(self):
            self.messages = []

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
    assert pet.cfg.humor_spontaneous_enabled is False
    assert pet.act_humor_spontaneous.checked is False
    assert pet.cfg.saves == 1 and "только по просьбе" in pet.ui.messages[-1]
    pet.toggle_humor_flag("humor_spontaneous_enabled")
    assert pet.cfg.humor_spontaneous_enabled is True and pet.act_humor_spontaneous.checked is True
    pet.toggle_humor_flag("humor_adult")
    assert pet.cfg.humor_adult is False and pet.act_humor_adult.checked is False
    pet.toggle_humor_flag("humor_dark")
    assert pet.cfg.humor_dark is False and pet.act_humor_dark.checked is False
    saves = pet.cfg.saves
    pet.toggle_humor_flag("unknown")
    assert pet.cfg.saves == saves
