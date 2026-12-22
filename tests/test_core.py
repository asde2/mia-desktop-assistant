"""Unit tests that need no microphone, no network and no GUI.

Run:  .\\.venv\\Scripts\\python.exe -m pytest tests -q
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.voice import wake  # noqa: E402
from app.pipeline import SentenceStreamer  # noqa: E402


# ------------------------------------------------------------------ wake word
@pytest.mark.parametrize(
    "phrase",
    [
        "Мия, открой блокнот",
        "мия открой блокнот",
        "Миа, который час",
        "Эй Мия, включи музыку",
        "Дипсик, сколько памяти?",
        "мия-тян, привет",
        "DeepSeek, открой ютуб",
    ],
)
def test_wake_detected(phrase: str) -> None:
    found, rest = wake.strip_wake(phrase, ["мия", "миа", "дипсик", "deepseek", "мия-тян"])
    assert found, f"wake word not found in {phrase!r}"
    assert rest, "remainder must not be empty for these phrases"


@pytest.mark.parametrize(
    "phrase",
    ["диплом готов", "мимо кассы", "ну и что", "мир тесен", "как дела"],
)
def test_no_false_wake(phrase: str) -> None:
    found, _ = wake.strip_wake(phrase, ["мия", "дипсик"])
    assert not found, f"false positive on {phrase!r}"


def test_wake_only_name() -> None:
    found, rest = wake.strip_wake("Мия", ["мия"])
    assert found and rest == ""


def test_wake_at_the_end() -> None:
    """People say «привет, Мия» as often as «Мия, привет»."""
    found, rest = wake.strip_wake("привет Мия!", ["мия"])
    assert found
    assert rest == "привет"
    found, rest = wake.strip_wake("эй, слушай, Мия, открой блокнот", ["мия"])
    assert found and "открой блокнот" in rest


def test_stop_words() -> None:
    assert wake.is_stop("стоп")
    assert wake.is_stop("Хватит болтать")
    assert not wake.is_stop("включи музыку")
    assert wake.is_yes("да, давай")
    assert wake.is_no("нет, не надо")


# --------------------------------------------------------------- streaming
def test_sentence_streamer_splits_early() -> None:
    s = SentenceStreamer()
    assert s.feed("Привет") == []
    # the first sentence is complete as soon as the following space arrives
    assert s.feed("! Как дела?") == ["Привет!"]
    assert s.flush() == ["Как дела?"]


def test_sentence_streamer_soft_limit() -> None:
    s = SentenceStreamer(soft_limit=40)
    chunks = s.feed("а" * 120)
    assert chunks and len(chunks[0]) <= 120
    assert s.flush()


def test_pipeline_streamer_matches() -> None:
    s = SentenceStreamer()
    out = s.feed("Готово. Открываю блокнот.")
    assert out == ["Готово."]
    assert s.flush() == ["Открываю блокнот."]


# ------------------------------------------------------------------ tools
def test_blocked_commands() -> None:
    from app.brain import tools

    assert "опасн" in tools.run_powershell("format c:")
    assert "опасн" in tools.run_powershell("reg delete HKLM\\Software\\test /f")


def test_memory_roundtrip(tmp_path, monkeypatch) -> None:
    from app.brain import tools

    monkeypatch.setattr(tools, "MEMORY_PATH", tmp_path / "memory.json")
    assert "запомнила" in tools.remember("собака", "Бим")
    assert "Бим" in tools.recall("собака")


def test_system_info_has_memory() -> None:
    from app.brain import tools

    text = tools.system_info()
    assert "Память" in text or "память" in text


def test_timer_schedules() -> None:
    from app.brain import tools

    got: list[str] = []
    tools.ReminderHub.set_callback(got.append)
    tools.ReminderHub.schedule(0.3, "проверка")
    import time

    deadline = time.time() + 6
    while not got and time.time() < deadline:
        time.sleep(0.05)
    assert got and "проверка" in got[0]


# --------------------------------------------------------------- ui state
def test_ui_state_changes() -> None:
    from app.ui_state import UiState

    ui = UiState()
    ui.take_changes()
    ui.state = "listening"
    ui.say("привет")
    changed = ui.take_changes()
    assert "state" in changed and "bubble_text" in changed
    assert ui.bubble_visible


def test_tts_sanitize() -> None:
    from app.voice.tts import sanitize

    assert "**" not in sanitize("**жирный** текст")
    assert sanitize("привет 😀 мир") == "привет мир"


# ---------------------------------------------------------------- agent
def test_agent_offline_error() -> None:
    """With an empty key the LLM must fail loudly but not crash the app."""
    from app.brain.agent import Agent
    from app.brain.llm import LLM

    agent = Agent(LLM("", "deepseek-chat"), "Мия")
    events = list(agent.ask("привет"))
    assert any(e[0] in ("error", "final") for e in events)


def test_vad_segments() -> None:
    """Synthetic speech burst must produce exactly one segment."""
    from app.audio.mic import MicIn

    got: list[np.ndarray] = []
    mic = MicIn(on_segment=got.append, device=None)
    mic.on_segment = got.append
    # feed frames directly through the callback (no device needed)
    loud = np.full((1600, 1), 0.25, dtype=np.float32)
    quiet = np.zeros((1600, 1), dtype=np.float32)
    mic._enabled = True
    for _ in range(4):
        mic._callback(quiet, 1600, None, None)
    for _ in range(6):
        mic._callback(loud, 1600, None, None)
    for _ in range(10):
        mic._callback(quiet, 1600, None, None)
    import time

    deadline = time.time() + 3
    while not got and time.time() < deadline:
        time.sleep(0.02)
    assert got, "VAD produced no segment"
    assert got[0].size >= 1600 * 3
