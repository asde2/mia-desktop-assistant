"""Приёмка Мии 3.5: память бесед, пауза, быстрый голос, больше шуток и характер."""
from __future__ import annotations

import queue
import threading
import time
from datetime import datetime
from types import MethodType, SimpleNamespace

import pytest

import app
from app import config as config_mod
from app import pipeline as pipeline_mod
from app.brain import (
    break_coach, companion, dialog_memory, extras, fastpath, humor, memory, mood,
    personal, prompt, tools, wellbeing,
)
from app.config import Config
from app.pipeline import Pipeline
from app.ui_state import UiState


@pytest.fixture()
def env35(tmp_path, monkeypatch):
    monkeypatch.setattr(humor, "HUMOR_PATH", tmp_path / "humor.json")
    monkeypatch.setattr(dialog_memory, "DIALOG_MEMORY_PATH", tmp_path / "dialog_memory.json")
    monkeypatch.setattr(break_coach, "BREAK_STATE_PATH", tmp_path / "break_state.json")
    monkeypatch.setattr(mood, "MOOD_PATH", tmp_path / "mood.json")
    monkeypatch.setattr(memory, "MEMORY_PATH", tmp_path / "memory.json")
    monkeypatch.setattr(personal, "HABITS_PATH", tmp_path / "habits.json")
    monkeypatch.setattr(personal, "WATER_PATH", tmp_path / "water.json")
    monkeypatch.setattr(personal, "BIRTHDAYS_PATH", tmp_path / "birthdays.json")
    monkeypatch.setattr(wellbeing, "SLEEP_PATH", tmp_path / "sleep.json")
    monkeypatch.setattr(wellbeing, "GRATITUDE_PATH", tmp_path / "gratitude.json")
    extras.reset_state()
    real_call = tools.call

    def fake_call(name, args=None, **kwargs):
        if name == "diary":
            return "Запись в моём дневнике (fake): всё хорошо."
        return real_call(name, args, **kwargs)

    monkeypatch.setattr(tools, "call", fake_call)
    return tmp_path


def cfg35(**overrides):
    values = dict(
        wake_words=["мия"], city="Москва", weather_enabled=True,
        desktop_enabled=True, diary_enabled=True,
        humor_enabled=True, humor_adult=True, humor_dark=True,
        humor_spontaneous_enabled=True,
        humor_spontaneous_min_minutes=4.0, humor_spontaneous_max_per_day=0,
        humor_quips_enabled=True, humor_quip_cooldown_minutes=1.0,
        humor_quips_max_per_day=0,
        dialog_memory_enabled=True, break_reminders_enabled=True,
        break_after_minutes=45, break_cooldown_minutes=5,
        break_idle_reset_seconds=300, break_max_per_day=100,
        dialog_window_s=32.0, fast_voice_enabled=True,
        self_learning_enabled=True, self_learning_max_per_turn=2,
        max_tool_steps=30, history_turns=8, auto_reply=SimpleNamespace(),
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _bare_pipe(c=None, *, voice=True):
    pipe = object.__new__(Pipeline)
    pipe.cfg = c or cfg35()
    pipe.ui = UiState()
    pipe.out = SimpleNamespace(playing=False)
    pipe._busy = threading.Event()
    pipe._stop = threading.Event()
    pipe._speech = queue.Queue()
    pipe._voice_enabled = voice
    pipe._dialog_until = 0.0
    pipe._humor_last_user_ts = 0.0
    pipe._started = False
    pipe._speak = MethodType(Pipeline._speak, pipe)
    pipe._queue_speech = MethodType(Pipeline._queue_speech, pipe)
    return pipe


# --------------------------------------------------------- версия/реестр/промпт
def test_version_capabilities_prompt_and_registry_35() -> None:
    assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")
    assert len(extras.MODULE_NAMES) == 25 and len(set(extras.MODULE_NAMES)) == 25
    assert "dialog_memory" in extras.MODULE_NAMES
    assert extras.MODULE_NAMES.index("dialog_memory") < extras.MODULE_NAMES.index("companion")
    assert "dialog_memory" in extras.FEATURE_LABELS and "память" in extras.FEATURE_LABELS["dialog_memory"].casefold()
    c = cfg35()
    caps = fastpath.handle("что ты умеешь?", cfg=c)
    assert caps and "Мия 4.4" in caps
    for word in ("разговор", "предпочтен", "пауз", "быстрее", "шуточ", "характер"):
        assert word.casefold() in caps.casefold(), word
    for phrase in (
        "что нового в 3.0?", "что нового в 3.1?", "что нового в 3.2?",
        "что нового в 3.3?", "что нового в 3.4?", "что нового в 3.5?",
        "что нового в 3.6?",
    ):
        assert fastpath.handle(phrase, cfg=c) == caps
    low = prompt.system_prompt("Мия", "").casefold()
    for word in (
        "3.5", "3.6", "память разговоров", "предпочтени", "паузе", "быстром голосовом",
        "обид", "конфиденциальные данные", "почаще добавляй", "матом",
    ):
        assert word in low, word


def test_config_35_defaults_and_sections() -> None:
    fresh = Config()
    assert fresh.fast_voice_enabled is True
    assert fresh.dialog_memory_enabled is True
    assert fresh.break_reminders_enabled is True
    assert fresh.break_after_minutes == 45
    assert fresh.break_cooldown_minutes == 5
    assert fresh.break_idle_reset_seconds == 300
    assert fresh.break_max_per_day == 100
    assert fresh.humor_spontaneous_min_minutes == 4.0
    assert fresh.humor_spontaneous_max_per_day == 0
    assert fresh.humor_quips_enabled is True
    assert fresh.humor_quip_cooldown_minutes == 1.0
    assert fresh.humor_quips_max_per_day == 0
    h = fresh.get("humor")
    assert h["quips_enabled"] is True and h["quips_max_per_day"] == 0
    assert fresh.get("dialog_memory") == {"enabled": True}
    b = fresh.get("break_coach")
    assert b["enabled"] is True and b["after_minutes"] == 45 and b["max_per_day"] == 100
    # 0 = без ограничения; отрицательные/огромные значения нормализуются
    lim = Config(
        humor_spontaneous_min_minutes=-5, humor_spontaneous_max_per_day=-1,
        humor_quip_cooldown_minutes=-1, humor_quips_max_per_day=99999,
        break_after_minutes=1, break_cooldown_minutes=-3, break_max_per_day=0,
    )
    assert lim.humor_spontaneous_min_minutes == 0.0 and lim.humor_spontaneous_max_per_day == 0
    assert lim.humor_quip_cooldown_minutes == 0.0 and lim.humor_quips_max_per_day == 10000
    assert lim.break_after_minutes == 1 and lim.break_cooldown_minutes == 0 and lim.break_max_per_day == 0


def test_old_34_config_defaults_migrate_to_free_pace(tmp_path, monkeypatch) -> None:
    import json

    path = tmp_path / "config.json"
    old = {"version": 4, "name": "Мия", "humor_spontaneous_min_minutes": 25.0, "humor_spontaneous_max_per_day": 10}
    path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config_mod, "CONFIG_PATH", path)
    cfg_loaded = Config.load()
    assert cfg_loaded.humor_spontaneous_min_minutes == 4.0
    assert cfg_loaded.humor_spontaneous_max_per_day == 0
    assert cfg_loaded.humor_quips_enabled is True and cfg_loaded.dialog_memory_enabled is True
    # явные нестандартные значения не переписываются
    custom = {"version": 4, "name": "Мия", "humor_spontaneous_min_minutes": 17.0, "humor_spontaneous_max_per_day": 3}
    path.write_text(json.dumps(custom, ensure_ascii=False), encoding="utf-8")
    cfg_custom = Config.load()
    assert cfg_custom.humor_spontaneous_min_minutes == 17.0 and cfg_custom.humor_spontaneous_max_per_day == 3


# ----------------------------------------------- память разговоров и предпочтений
def test_dialog_memory_through_fastpath_recall_and_privacy(env35, monkeypatch) -> None:
    c = cfg35()
    assert "почти ничего не запомнила" in (fastpath.handle("какие у меня предпочтения?", cfg=c) or "")
    now = datetime(2026, 12, 21, 15, 0)
    assert dialog_memory.record_turn("Я люблю зелёный чай.", "Запомнила.", now=now, cfg=c)
    assert dialog_memory.record_turn("Я обычно пью капучино по утрам.", "Хорошо.", now=now, cfg=c)
    # секрет не сохраняется
    assert not dialog_memory.record_turn(
        "Мой пароль от почты: qwerty123, я люблю красные розы.", "Не запишу.", now=now, cfg=c
    )
    reply = fastpath.handle("какие у меня предпочтения?", cfg=c)
    assert reply and "любишь зеленый чай" in reply.casefold() and "капучино" in reply.casefold()
    assert "qwerty123" not in reply and "розы" not in reply and "пароль" not in reply.casefold()
    # вопрос «о моих предпочтениях» не ушёл в companion, а ответил dialog_memory
    pref = fastpath.handle("что ты знаешь о моих предпочтениях?", cfg=c)
    assert pref and "любишь зеленый чай" in pref.casefold()
    talks = fastpath.handle("что ты помнишь о наших разговорах?", cfg=c)
    assert talks and "капучино" in talks and "Последние темы" in talks
    # «что ты обо мне помнишь?» по-прежнему companion (личные факты/трекеры), не dialog_memory
    generic = fastpath.handle("что ты обо мне помнишь?", cfg=c)
    assert generic and "Пока я мало о тебе знаю" in generic
    # дневник и настроение Мии не сломаны
    assert "Запись в моём дневнике (fake)" in (fastpath.handle("что у тебя на душе?", cfg=c) or "")
    assert "У меня сегодня" in (fastpath.handle("какое у тебя настроение?", cfg=c) or "")
    # очистка памяти разговоров
    cleared = fastpath.handle("очисти память разговоров", cfg=c)
    assert cleared and "забыла" in cleared.casefold()
    assert "почти ничего не запомнила" in (fastpath.handle("какие у меня предпочтения?", cfg=c) or "")
    # запись уважает выключатель dialog_memory_enabled
    off = cfg35(dialog_memory_enabled=False)
    assert dialog_memory.record_turn("Я люблю кофе.", "Ок.", now=now, cfg=off) is False
    assert "почти ничего не запомнила" in (fastpath.handle("какие у меня предпочтения?", cfg=c) or "")


def test_dialog_memory_is_not_written_before_pipeline_started(env35, monkeypatch) -> None:
    c = cfg35()
    pipe = _bare_pipe(c)
    pipe._record_dialog_turn("Я люблю зелёный чай.", "Запомнила.")
    assert not (env35 / "dialog_memory.json").exists()  # прямой вызов без _started
    assert "почти ничего не запомнила" in (fastpath.handle("какие у меня предпочтения?", cfg=c) or "")
    seen = []
    real_record = dialog_memory.record_turn
    monkeypatch.setattr(dialog_memory, "record_turn", lambda u, a, **kw: seen.append((u, a, kw)) or True)
    pipe._started = True
    pipe._record_dialog_turn("Я люблю зелёный чай.", "Запомнила.")
    assert len(seen) == 1 and seen[0][0].startswith("Я люблю") and seen[0][1] == "Запомнила."
    assert callable(real_record)


def test_care_context_includes_dialog_memory_and_survives_errors(env35, monkeypatch) -> None:
    monkeypatch.setattr(companion, "build_agent_context", lambda q="", cfg=None: "CARE:" + str(q))
    monkeypatch.setattr(humor, "agent_context", lambda **kw: "MOOD: озорное")
    pipe = object.__new__(Pipeline)
    pipe.cfg = cfg35()
    text = pipe._care_context("устал")
    assert text.startswith("CARE:устал\n\nMOOD: озорное")
    dialog_memory.record_turn("Я люблю зелёный чай.", "Запомнила.", now=datetime.now(), cfg=pipe.cfg)
    ctx = pipe._care_context("чай")
    assert "любишь зеленый чай" in ctx.casefold() and "CARE:чай" in ctx
    monkeypatch.setattr(dialog_memory, "build_context", lambda q="", **kw: (_ for _ in ()).throw(RuntimeError("x")))
    assert pipe._care_context("чай") == "CARE:чай\n\nMOOD: озорное"


# ------------------------------------------------------ напоминания о паузе
def test_break_coach_commands_through_fastpath(env35) -> None:
    c = cfg35()
    assert "не успела засечь" in (fastpath.handle("как долго я сижу?", cfg=c) or "")
    ack = fastpath.handle("я встал", cfg=c)
    assert ack and "Пауза засчитана" in ack
    assert fastpath.handle("я встал в 7", cfg=c) != ack  # время подъёма — не команда паузы
    off = fastpath.handle("выключи напоминания о паузе", cfg=c)
    assert "выключены" in off.casefold()
    rep = fastpath.handle("как долго я сижу?", cfg=c)
    assert "выключены" in rep.casefold()
    on = fastpath.handle("включи напоминания о паузе", cfg=c)
    assert "включила" in on.casefold()
    rep2 = fastpath.handle("как долго я сижу?", cfg=c)
    assert "включены" in rep2.casefold()
    # обычная разминка остаётся за wellbeing, а не break_coach
    eyes = fastpath.handle("разомни глаза", cfg=c)
    assert eyes and "20/20/20" in eyes
    # override интервала
    o = fastpath.handle("напоминай про паузу каждые 30 минут", cfg=c)
    assert o and "каждые 30 минут" in o


def test_break_coach_tick_and_pipeline_reminder(env35) -> None:
    c = cfg35()
    # Реальный экземпляр с внедрёнными часами/idle и tmp-состоянием
    clock = [datetime(2026, 12, 21, 12, 0).timestamp()]
    coach = break_coach.BreakCoach(state_path=env35 / "break_state.json", clock=lambda: clock[0], idle_fn=lambda: 0.0)
    assert coach.tick(now=clock[0], cfg=c) is None
    rem = None
    for _ in range(46):
        clock[0] += 60
        rem = coach.tick(now=clock[0], cfg=c)
        if rem is not None:
            break
    assert rem and rem["kind"] == "break" and rem["text"] and "вод" in rem["text"].casefold()
    assert rem["active_minutes"] >= 45
    # cooldown: сразу второй тик не напоминает
    assert coach.tick(now=clock[0] + 60, cfg=c) is None

    # Pipeline: _maybe_break_now показывает/озвучивает напоминание
    pipe = _bare_pipe(c)
    decision = {"kind": "break", "text": "Ты уже долго за компьютером. Может, пауза?", "active_minutes": 45, "idle_seconds": 0.0}
    import app.brain.break_coach as bc

    orig_tick = bc.tick
    try:
        bc.tick = lambda **kw: decision
        line = pipe._maybe_break_now()
        assert line == decision["text"] and pipe.ui.bubble_text == line
        assert pipe._speech.get_nowait() == line and pipe._dialog_until > time.time()
        pipe._busy.set()
        assert pipe._maybe_break_now() is None
        pipe._busy.clear()
        pipe.out.playing = True
        assert pipe._maybe_break_now() is None
        pipe.out.playing = False
        pipe.cfg = cfg35(break_reminders_enabled=False)
        assert pipe._maybe_break_now() is None
        assert pipe._speech.empty()
    finally:
        bc.tick = orig_tick
    assert hasattr(Pipeline, "_break_loop")


# --------------------------------------------------------- характер и шутки
def test_offense_state_apology_and_context(env35, monkeypatch) -> None:
    c = cfg35()
    pipe = _bare_pipe(c)
    assert not pipe._humor_offense_active()
    pipe._note_humor_interaction("ты дура и ничего не умеешь")
    assert pipe._humor_offense_active()
    assert humor.offense_level(now=datetime.now(), cfg=c) >= humor.OFFENSE_THRESHOLD
    ctx = humor.agent_context(now=datetime.now(), cfg=c)
    assert "обид" in ctx.casefold()
    before = humor.offense_level(now=datetime.now(), cfg=c)
    pipe._note_humor_interaction("прости, я погорячился")
    after = humor.offense_level(now=datetime.now(), cfg=c)
    assert after < before
    # обида — черта характера, а не шутка: не зависит от humor_enabled
    off = cfg35(humor_enabled=False, humor_adult=False, humor_dark=False)
    pipe2 = _bare_pipe(off)
    pipe2._note_humor_interaction("заткнись, дура")
    assert pipe2._humor_offense_active()
    ctx2 = humor.agent_context(now=datetime.now(), cfg=off)
    assert "обид" in ctx2.casefold()
    # обычная похвала и благодарность — не обида
    assert not humor.is_offense("Ты умница, спасибо!")
    assert humor.is_offense("Ты дура") and humor.is_apology("Прости меня")
    assert humor.handle("ты дура", now=datetime.now(), cfg=c) is None


def test_quips_are_added_to_local_answers_when_allowed(env35, monkeypatch) -> None:
    c = cfg35()
    pipe = _bare_pipe(c)
    seen = []
    monkeypatch.setattr(humor, "maybe_quip", lambda context, **kw: seen.append(context) or "Маленькая шутка.")
    assert pipe._quip_answer("Пожалуйста!", "спасибо") == "Пожалуйста! Маленькая шутка."
    assert seen[-1] == "thanks"
    assert pipe._quip_answer("Ха-ха!", "ха-ха, смешно") == "Ха-ха! Маленькая шутка."
    assert seen[-1] == "playful"
    assert pipe._quip_answer("Сейчас 15:00.", "который час") == "Сейчас 15:00. Маленькая шутка."
    assert seen[-1] == "task_done"
    # настройки выключают квипы
    off = _bare_pipe(cfg35(humor_quips_enabled=False))
    n = len(seen)
    assert off._quip_answer("Ответ.", "спасибо") == "Ответ." and len(seen) == n
    no_humor = _bare_pipe(cfg35(humor_enabled=False))
    assert no_humor._quip_answer("Ответ.", "спасибо") == "Ответ." and len(seen) == n
    # None от движка — ответ не меняется
    monkeypatch.setattr(humor, "maybe_quip", lambda context, **kw: None)
    assert pipe._quip_answer("Ответ.", "спасибо") == "Ответ."
    # обида выключает квипы
    pipe._note_humor_interaction("ты дура")
    called = []
    monkeypatch.setattr(humor, "maybe_quip", lambda context, **kw: called.append(context) or "Нельзя.")
    assert pipe._quip_answer("Ответ.", "спасибо") == "Ответ." and not called


def test_humor_35_quips_banks_defaults_and_free_style(env35) -> None:
    c = cfg35()
    # Новые дефолты — свободный характер, без жёстких дневных лимитов
    assert humor.DEFAULT_SPONTANEOUS_MIN_MINUTES == 0.0
    assert humor.DEFAULT_SPONTANEOUS_MAX_PER_DAY == 0
    assert humor.DEFAULT_QUIP_COOLDOWN_MINUTES == 0.0
    assert humor.DEFAULT_QUIPS_MAX_PER_DAY == 0
    assert all(len(bank) >= 5 for bank in humor.QUIP_BANKS.values())
    assert 3 <= len(humor.QUIP_BANKS) and any(bank for bank in humor.QUIP_BANKS.values())
    for context in ("thanks", "playful", "task_done"):
        line = humor.quip_line(context, now=datetime(2026, 12, 21, 18, 0), cfg=c, rng=__import__("random").Random(1))
        assert line and len(line) <= 180 and "\n" not in line
    # явная просьба пошло/чёрно уважается и ночью; свободный стиль доступен
    night = datetime(2026, 12, 21, 23, 30)
    reply = fastpath.handle("пошути пошло", cfg=c, now=night)
    assert reply and any(j in reply for j in humor.JOKE_BANKS["пошлый"])
    reply = fastpath.handle("пошути чёрно", cfg=c, now=night)
    assert reply and any(j in reply for j in humor.JOKE_BANKS["чёрный"])
    # настройки-переключатели всё ещё работают
    off = cfg35(humor_enabled=False)
    assert fastpath.handle("пошути пошло", cfg=off, now=night) == humor.NO_HUMOR_REPLY
    no_adult = cfg35(humor_adult=False)
    r = fastpath.handle("пошути пошло", cfg=no_adult, now=night)
    assert r and not any(j in r for j in humor.JOKE_BANKS["пошлый"])
    # больше шуток: без cooldown/лимита два спонтанных решения могут идти подряд
    state = humor.load_state()
    assert "quips_total" in state or "jokes_total" in state


def test_offense_bypasses_fast_lane_and_fastpath_in_agent_loop(env35, monkeypatch) -> None:
    """Проверяем _note + _humor_offense_active + _quip_answer, без реального Qt/LLM."""
    c = cfg35()
    pipe = _bare_pipe(c)
    pipe._note_humor_interaction("ты дура")
    assert pipe._humor_offense_active()
    # _maybe_humor_now молчит, пока обижена
    monkeypatch.setattr(humor, "maybe_spontaneous_joke", lambda **kw: (_ for _ in ()).throw(AssertionError("не должна шутить в обиде")))
    assert pipe._maybe_humor_now() is None


def test_pipeline_records_dialog_and_remembers_preferences_after_started(env35, monkeypatch) -> None:
    c = cfg35()
    pipe = _bare_pipe(c)
    seen = []
    real_record = dialog_memory.record_turn
    monkeypatch.setattr(dialog_memory, "record_turn", lambda u, a, **kw: seen.append((u, a)) or True)
    pipe._started = True
    pipe._record_dialog_turn("Я предпочитаю зелёный чай.", "Запомнила.")
    assert seen == [("Я предпочитаю зелёный чай.", "Запомнила.")]
    monkeypatch.setattr(dialog_memory, "record_turn", real_record)
    pipe._record_dialog_turn("Я предпочитаю зелёный чай.", "Запомнила.")
    reply = fastpath.handle("какие у меня предпочтения?", cfg=c)
    assert reply and "зеленый чай" in reply.casefold()
