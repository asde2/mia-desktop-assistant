"""Приёмка Мии 3.3: шесть просьб Мии, интеграция через extras/fastpath/Agent/prompt."""
from __future__ import annotations

import inspect
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import app
from app import pipeline as pipeline_mod
from app.brain import agent as agent_mod
from app.brain import companion, extras, fastpath, hands, memory, mood, personal
from app.brain import prompt, tools, wellbeing
from app.desktop import chores
from app.pipeline import Pipeline
from app.vision import look as vision_look

NOW = datetime(2026, 12, 21, 12, 0)
NIGHT = datetime(2026, 12, 21, 23, 30)
CFG = SimpleNamespace(
    city="Москва", weather_enabled=True, translate_enabled=True,
    self_learning_enabled=True, diary_enabled=True, wake_words=["мия"],
    desktop_enabled=True,
)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mood, "MOOD_PATH", tmp_path / "mood.json")
    monkeypatch.setattr(personal, "BIRTHDAYS_PATH", tmp_path / "birthdays.json")
    monkeypatch.setattr(personal, "WATER_PATH", tmp_path / "water.json")
    monkeypatch.setattr(personal, "HABITS_PATH", tmp_path / "habits.json")
    monkeypatch.setattr(wellbeing, "SLEEP_PATH", tmp_path / "sleep.json")
    monkeypatch.setattr(wellbeing, "GRATITUDE_PATH", tmp_path / "gratitude.json")
    mem_path = tmp_path / "memory.json"
    monkeypatch.setattr(memory, "MEMORY_PATH", mem_path)
    state = {"clipboard": [], "window_calls": [], "screenshots": []}

    # Заполняем хранилища реальными вызовами 3.0–3.2 (в tmp_path).
    mood.MoodStore(now_fn=lambda: NOW).record(4, "плохое")
    assert personal.handle("заведи привычку делать зарядку", now=NOW)
    assert "Отметила" in (personal.handle("я сделал зарядку", now=NOW) or "")
    assert personal.handle("выпил стакан воды", now=NOW)
    assert wellbeing.handle("я лёг в 23:30, встал в 7:15", now=NOW)
    memory.remember_fact("любимый цвет", "синий", path=mem_path)
    memory.remember_fact("пароль от почты", "super-secret-123", path=mem_path)

    # --- руки: никаких реальных окон/скриншотов/буфера ---
    def win(title: str):
        return SimpleNamespace(title=title, hwnd=101, process_name="notepad.exe", process_id=999, rect=(0, 0, 500, 400))

    monkeypatch.setattr(chores, "minimize_active", lambda *a, **k: win("Блокнот"))
    monkeypatch.setattr(chores, "maximize_active", lambda *a, **k: win("Блокнот"))
    monkeypatch.setattr(chores, "restore_active", lambda *a, **k: win("Блокнот"))
    monkeypatch.setattr(chores, "minimize_all_windows", lambda *a, **k: [win("Блокнот"), win("Калькулятор")])
    monkeypatch.setattr(chores, "restore_all_windows", lambda *a, **k: [win("Блокнот"), win("Калькулятор")])

    def fake_screenshot(directory=None, *, now=None):
        path = tmp_path / "exports" / "screenshots" / "screenshot-20261221-120000.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff\xd8fake\xff\xd9")
        state["screenshots"].append(str(path))
        return path

    monkeypatch.setattr(chores, "save_screenshot", fake_screenshot)
    real_call = tools.call

    def fake_call(name, args=None, **kwargs):
        if name == "clipboard" and isinstance(args, dict) and args.get("action") == "set":
            state["clipboard"].append(str(args.get("text") or ""))
            return "скопировано в буфер"
        return real_call(name, args, **kwargs)

    monkeypatch.setattr(tools, "call", fake_call)
    hands.chores = chores
    extras.reset_state()
    return SimpleNamespace(tmp_path=tmp_path, state=state, mem_path=mem_path)


def ask(phrase: str, now: datetime = NOW, cfg=CFG):
    return extras.extra_handle(phrase, now=now, cfg=cfg)


# ---------------------------------------------------------------------------
# 3. Память, 5. Чувство времени, 6. Спасибо
# ---------------------------------------------------------------------------
def test_memory_summary_remembers_mood_habits_and_filters_secrets(env) -> None:
    summary = ask("что ты обо мне помнишь?")
    assert summary and "Вот что я помню" in summary
    assert "любимый цвет" in summary and "синий" in summary
    assert "Привычки сегодня" in summary and "зарядку" in summary and "✓" in summary
    assert "Настроение" in summary and "4 из 10" in summary
    assert "Вода" in summary and "Сон" in summary and "7 ч 45" in summary
    assert "super-secret-123" not in summary and "пароль" not in summary.casefold()

    also = ask("как я сегодня?")
    assert also and ("зарядку" in also or "Настроение" in also)
    # вопросы о памяти не перехватывают обычные «как дела?» / «как ты?»
    assert ask("как дела?") is None
    assert ask("как ты?") is None
    assert ask("спасибо") is None  # спасибо — не в companion.handle, а в fastpath smalltalk


def test_agent_context_contains_care_memory_and_tone(env) -> None:
    ctx = companion.build_agent_context("я устал", now=NOW, cfg=CFG)
    assert "Настроение" in ctx and "Привычки" in ctx
    assert "не шути" in ctx.casefold() and "коротко" in ctx.casefold()
    assert companion.tone_guidance("я устал", now=NOW) and "не шути" in companion.tone_guidance("я устал", now=NOW).casefold()
    night = companion.tone_guidance("доброй ночи", now=NIGHT)
    assert "поздно" in night.casefold() and "спокойно" in night.casefold()
    playful = companion.assess_tone("ха-ха, это шутка", now=NIGHT)
    assert playful["tone"] == "playful"
    assert companion.assess_tone("я не устал", now=NOW)["tone"] == "neutral"
    assert companion.assess_tone("я не выспался", now=NOW)["tone"] == "tired"
    assert "не шути" not in companion.tone_guidance("привет", now=NOW).casefold()


def test_agent_gets_care_provider_block_in_system_prompt() -> None:
    class FakeLLM:
        enabled = True

        def __init__(self):
            self.calls = []

        def stream(self, messages, tools=None):
            self.calls.append([dict(m) for m in messages])
            yield {"type": "text", "text": "Я рядом."}
            yield {"type": "done", "text": "Я рядом."}

    llm = FakeLLM()
    agent = agent_mod.Agent(llm, "Мия", max_steps=1, care_provider=lambda q: "ПАМЯТЬ: настроение 4. ТОН: не шути.")
    events = list(agent.ask("я устал"))
    assert any(ev[0] in ("text", "final") for ev in events)
    system = llm.calls[0][0]["content"]
    assert "Память и забота" in system
    assert "ПАМЯТЬ: настроение 4" in system and "не шути" in system
    assert "care_provider" in inspect.signature(agent_mod.Agent).parameters

    # без провайдера блок не добавляется
    llm2 = FakeLLM()
    list(agent_mod.Agent(llm2, "Мия", max_steps=1).ask("привет"))
    assert "Память и забота (Мия 3.3). Используй это бережно" not in llm2.calls[0][0]["content"]
    assert "ПАМЯТЬ: настроение 4" not in llm2.calls[0][0]["content"]

    # Pipeline подключает companion.build_agent_context как care_provider
    pipe = object.__new__(Pipeline)
    pipe.cfg = CFG
    import app.brain.companion as comp_mod

    old = comp_mod.build_agent_context
    try:
        comp_mod.build_agent_context = lambda q="", cfg=None: "CARE:" + str(q)
        assert pipe._care_context("устал").startswith("CARE:устал")
    finally:
        comp_mod.build_agent_context = old


def test_fatigue_playful_and_task_phrases(env) -> None:
    tired = ask("я устала")
    assert tired and any(word in tired.casefold() for word in ("пауз", "помолч", "подыш", "отдых", "отдохн"))
    sleep_tired = ask("я не выспался")
    assert sleep_tired and ("отдых" in sleep_tired.casefold() or "спать" in sleep_tired.casefold() or "высп" in sleep_tired.casefold())
    assert ask("я не устал") is None
    assert ask("мне грустно") is None  # агент с бережной подсказкой
    assert ask("ха-ха") and ask("ха-ха") == companion.PLAYFUL_REPLY
    assert ask("мне не смешно") is None
    # задача с усталостью не перехватывается локальным ответом
    assert ask("я устал, помоги с отчётом") is None
    assert ask("я устал, что делать?") is None
    assert ask("расскажи шутку") is not None  # это fun.py, не companion

    # fastpath тоже доходит до companion через extras
    fp_msg = fastpath.handle("Мия, я устала", cfg=CFG, now=NOW)
    assert fp_msg and fp_msg == tired
    assert fastpath.handle("Мия, я устал, помоги с отчётом", cfg=CFG, now=NOW) is None
    night_msg = ask("я устал", now=NIGHT)
    assert night_msg and "поздно" in night_msg.casefold()


def test_thanks_reply_is_warm_and_varied() -> None:
    replies = set()
    for _ in range(15):
        reply = fastpath.handle("спасибо", cfg=CFG)
        assert reply and len(reply) <= 120 and reply != "Пожалуйста! Обращайся."
        assert any(word in reply.casefold() for word in ("пожалуйста", "не за что", "обращайся", "спасибо", "тепло", "рад"))
        replies.add(reply)
    assert len(replies) >= 2
    assert len(companion.THANKS_REPLIES) >= 5
    assert fastpath.handle("благодарю", cfg=CFG) in companion.THANKS_REPLIES
    # границы: extras по-прежнему не трогает «спасибо»
    assert extras.extra_handle("спасибо", now=NOW) is None


# ---------------------------------------------------------------------------
# 4. Руки
# ---------------------------------------------------------------------------
def test_hands_through_extras_and_fastpath(env) -> None:
    assert ask("сверни активное окно") == "Свернула окно «Блокнот»."
    assert ask("сверни это окно, пожалуйста") == "Свернула окно «Блокнот»."
    assert ask("разверни окно на весь экран") == "Развернула окно «Блокнот» на весь экран."
    assert ask("восстанови окно") == "Восстановила окно «Блокнот»."
    assert "2" in ask("сверни все окна")
    assert "2" in ask("восстанови все окна")
    assert ask("покажи рабочий стол") and "Свернула все окна" in ask("покажи рабочий стол")

    shot = ask("сделай скриншот")
    assert shot and "Скриншот сохранён" in shot and str(env.tmp_path) in shot
    assert (env.tmp_path / "exports" / "screenshots").exists()
    assert fastpath.handle("сделай скриншот", cfg=CFG, now=NOW) == shot

    copied = ask("скопируй в буфер: Привет, мир!")
    assert copied and "Скопировала в буфер обмена" in copied and "Привет, мир!" in copied
    assert env.state["clipboard"] == ["Привет, мир!"]

    # Опасные/чужие фразы и выключенное управление — не наши действия
    assert ask("закрой окно") is None
    assert ask("выключи компьютер") is None
    assert ask("сверни задачу") is None
    assert ask("сделай скриншот и отправь в телеграм") is None
    off = SimpleNamespace(desktop_enabled=False)
    assert "выключено" in (ask("сверни активное окно", cfg=off) or "").casefold()
    assert ask("привет", cfg=off) is None


# ---------------------------------------------------------------------------
# 1. Зрение: tools.screen(window=…)
# ---------------------------------------------------------------------------
def test_screen_tool_forwards_window_and_schema(monkeypatch) -> None:
    seen = {}

    def fake_look(question="", scope="full", **kwargs):
        seen.update(question=question, scope=scope, **kwargs)
        return "Вижу окно Telegram."

    monkeypatch.setattr(vision_look, "look_at_screen", fake_look)
    monkeypatch.setattr("app.vision.look_at_screen", fake_look)
    out = tools.call("screen", {"question": "что в окне?", "scope": "window", "window": "Telegram"})
    assert out == "Вижу окно Telegram."
    assert seen["window"] == "Telegram" and seen["scope"] == "window" and seen["disable_thinking"] is True
    spec = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "screen")
    props = spec["function"]["parameters"]["properties"]
    assert "window" in props and props["scope"]["enum"] == ["full", "window"]

    # без window — прежний вызов с пустой строкой
    seen.clear()
    assert tools.call("screen", {"question": "что на экране?"}) == "Вижу окно Telegram."
    assert seen["window"] == "" and seen["scope"] == "full"


def test_vision_payload_window_context_is_used() -> None:
    shot = vision_look.Shot(
        jpeg=b"\xff\xd8fake", width=400, height=300, scope="full",
        title="Блокнот", source_width=800, source_height=600,
    )
    payload = vision_look.build_payload(
        shot, "что в окне?",
        windows_context="В фокусе сейчас служебное окно Мии; не путай его с рабочей программой.\\n1. «Блокнот» — notepad.exe",
    )
    text = payload["messages"][1]["content"][0]["text"]
    assert "не путай его с рабочей программой" in text and "Блокнот" in text


# ---------------------------------------------------------------------------
# 2. Голос: конфиг и публичные методы Pipeline
# ---------------------------------------------------------------------------
def test_voice_full_answers_config_and_public_api() -> None:
    from app.config import Config

    cfg = Config()
    assert cfg.voice_full_answers is False
    assert cfg.get("voice")["full_answers"] is False
    cfg2 = Config(voice_full_answers=True)
    assert cfg2.get("voice")["full_answers"] is True
    assert hasattr(Pipeline, "voice_full_answers") and hasattr(Pipeline, "set_voice_full_answers")
    assert hasattr(Pipeline, "_handle_repeat_command") and hasattr(Pipeline, "_remember_answer")
    assert pipeline_mod.VOICE_FULL_MAX_CHARS == 1200


def test_version_capabilities_and_prompt_describe_3_3() -> None:
    assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")
    assert len(extras.MODULE_NAMES) == 25
    assert {"companion", "hands", "humor", "dialog_memory"} <= set(extras.MODULE_NAMES)
    caps = fastpath.handle("что ты умеешь?", cfg=CFG)
    assert caps and "Мия 4.4" in caps
    for word in ("окна", "повторяет", "привычки", "скриншот", "шутк", "усталост", "спасибо"):
        assert word in caps.casefold(), word
    for phrase in ("что нового в 3.0?", "что нового в 3.1?", "что нового в 3.2?", "что нового в 3.3?", "что нового в 3.4?", "что нового в 3.5?", "что нового в 3.6?"):
        assert fastpath.handle(phrase, cfg=CFG) == caps
    ptext = prompt.system_prompt("Мия", "").casefold()
    for word in ("3.3", "память и забота", "без шуток", "скриншот", "window=", "спасибо", "не выпрашивай"):
        assert word in ptext, word
    assert "не смешивай" in ptext
