"""Contract tests on the seam with the core (`app/`).

Only the interfaces that already exist are exercised: the core agent adapts its
code to these tests, so keep them honest but stable.
"""
from __future__ import annotations

import pytest

from app import config as cfgmod
from app.llm import ChatBrain, LLMError, Reply
from app.ui_state import UiState


@pytest.fixture()
def cfg() -> cfgmod.Config:
    return cfgmod.Config.load()


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #
def test_config_exposes_core_fields(cfg: cfgmod.Config) -> None:
    assert isinstance(cfg.wake_words, list) and cfg.wake_words
    assert cfg.voice and cfg.model
    assert isinstance(cfg.get("llm"), dict)
    assert cfg["llm"]["base_url"].startswith("http")


def test_api_key_signature_accepts_optional_config(cfg: cfgmod.Config) -> None:
    key_no_arg = cfgmod.api_key()
    key_with_cfg = cfgmod.api_key(cfg)
    assert isinstance(key_no_arg, str)
    assert key_no_arg == key_with_cfg


# --------------------------------------------------------------------------- #
# DeepSeek client
# --------------------------------------------------------------------------- #
def test_brain_uses_core_config(cfg: cfgmod.Config) -> None:
    brain = ChatBrain(cfg)
    assert brain.model == cfg.model
    assert isinstance(brain.demo, bool)
    assert brain.status_text()


def test_brain_demo_mode_returns_reply(monkeypatch: pytest.MonkeyPatch, cfg: cfgmod.Config) -> None:
    monkeypatch.setattr(cfgmod, "api_key", lambda cfg=None: "")
    brain = ChatBrain(cfg)
    assert brain.demo is True
    reply = brain.chat([], "привет")
    assert isinstance(reply, Reply)
    assert reply.demo is True
    assert reply.text


def test_brain_rejects_empty_text(cfg: cfgmod.Config) -> None:
    brain = ChatBrain(cfg)
    with pytest.raises(LLMError):
        brain.chat([], "   ")


# --------------------------------------------------------------------------- #
# UI state bus
# --------------------------------------------------------------------------- #
def test_ui_state_say_and_changes() -> None:
    ui = UiState()
    ui.take_changes()  # clear initial defaults
    ui.say("Проверка")
    changed = ui.take_changes()
    assert {"bubble_text", "bubble_visible", "bubble_typing"} & changed
    assert ui.bubble_text == "Проверка"
    assert ui.bubble_visible is True
    assert ui.bubble_typing is False


def test_ui_state_typing_and_hide() -> None:
    ui = UiState()
    ui.typing(True)
    assert ui.bubble_visible is True and ui.bubble_typing is True
    ui.hide_bubble()
    assert ui.bubble_visible is False and ui.bubble_typing is False
