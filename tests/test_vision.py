"""Screen vision: capture, payload shape and agent-tool registration (offline).

These tests never touch the network and never send a screenshot anywhere: they
only exercise the local capture path, the request builder and the tool registry.
The live vision request is covered by the manual agent check instead.
"""
from __future__ import annotations

import base64

import pytest

from app import config as cfgmod
from app.brain import tools
from app.vision import capture
from app.vision.capture import Shot
from app.vision.look import VisionError, _extract_text, build_payload


# --------------------------------------------------------------------------- #
# capture
# --------------------------------------------------------------------------- #
def test_grab_returns_jpeg() -> None:
    try:
        shot = capture.grab(scope="full", max_width=480, quality=70)
    except OSError as exc:
        pytest.skip(f"рабочий стол сейчас недоступен для захвата: {exc}")
    assert shot.jpeg[:2] == b"\xff\xd8", "not a JPEG stream"
    assert shot.scope == "full"
    assert 0 < shot.width <= 480
    assert shot.height > 0
    assert shot.source_width >= shot.width


def test_grab_active_window_scope() -> None:
    try:
        shot = capture.grab(scope="window", max_width=480, quality=70)
    except OSError as exc:
        pytest.skip(f"рабочий стол сейчас недоступен для захвата: {exc}")
    assert shot.scope == "window"
    assert shot.jpeg[:2] == b"\xff\xd8"


def test_save_debug_keeps_limited_history(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(capture, "SHOT_DIR", tmp_path)
    for _ in range(4):
        try:
            shot = capture.grab(max_width=200, quality=60)
        except OSError as exc:
            pytest.skip(f"рабочий стол сейчас недоступен для захвата: {exc}")
        path = capture.save_debug(shot, keep=2)
        assert path.exists()
    assert len(list(tmp_path.glob("*.jpg"))) <= 2


# --------------------------------------------------------------------------- #
# request payload
# --------------------------------------------------------------------------- #
def _fake_shot() -> Shot:
    return Shot(
        jpeg=b"\xff\xd8fake-jpeg",
        width=800,
        height=450,
        scope="full",
        title="Блокнот — несохранённый документ",
        source_width=1600,
        source_height=900,
    )


def test_build_payload_has_image_and_question() -> None:
    payload = build_payload(_fake_shot(), "Что написано в блокноте?", model="deepseek-flash")
    assert payload["model"] == "deepseek-flash"
    assert payload["stream"] is False
    system = payload["messages"][0]
    user = payload["messages"][1]
    assert system["role"] == "system"
    parts = user["content"]
    assert parts[0]["type"] == "text"
    assert "Что написано в блокноте?" in parts[0]["text"]
    assert "Блокнот" in parts[0]["text"]  # active-window context is passed along

    image = parts[1]
    assert image["type"] == "image_url"
    url = image["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == b"\xff\xd8fake-jpeg"


def test_build_payload_has_default_question() -> None:
    payload = build_payload(_fake_shot())
    text = payload["messages"][1]["content"][0]["text"]
    assert "экран" in text.lower()


def test_build_payload_can_disable_thinking_for_structured_chat_reading() -> None:
    payload = build_payload(_fake_shot(), disable_thinking=True, max_tokens=2000)
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["max_tokens"] == 2000
    # Обычное описание экрана не меняет поведение по умолчанию.
    assert "thinking" not in build_payload(_fake_shot())
    assert build_payload(_fake_shot())["max_tokens"] == 1200


def test_extract_text() -> None:
    data = {"choices": [{"message": {"content": "Вижу окно блокнота с текстом."}}]}
    assert _extract_text(data) == "Вижу окно блокнота с текстом."


def test_extract_text_reasoning_only_raises() -> None:
    data = {"choices": [{"message": {"content": "", "reasoning_content": " думаю "}}]}
    with pytest.raises(VisionError):
        _extract_text(data)


# --------------------------------------------------------------------------- #
# agent tool wiring
# --------------------------------------------------------------------------- #
def test_screen_tool_registered() -> None:
    names = [spec["function"]["name"] for spec in tools.TOOL_SPECS]
    assert "screen" in names
    assert "screen" in tools.DISPATCH


def test_screen_tool_schema() -> None:
    spec = next(s for s in tools.TOOL_SPECS if s["function"]["name"] == "screen")
    props = spec["function"]["parameters"]["properties"]
    assert "question" in props
    assert props["scope"]["enum"] == ["full", "window"]


def test_screen_tool_error_is_soft(monkeypatch) -> None:
    import app.vision as vision

    def boom(*_args, **_kwargs):
        raise RuntimeError("сеть недоступна")

    monkeypatch.setattr(vision, "look_at_screen", boom)
    out = tools.call("screen", {})
    assert "не удалось посмотреть на экран" in out


# --------------------------------------------------------------------------- #
# config surface
# --------------------------------------------------------------------------- #
def test_config_exposes_vision_settings() -> None:
    cfg = cfgmod.Config.load()
    assert isinstance(cfg.vision_enabled, bool)
    assert cfg.vision_model
    section = cfg.get("vision")
    assert isinstance(section, dict)
    assert section["model"] == cfg.vision_model
    assert section["jpeg_quality"] == cfg.vision_jpeg_quality
