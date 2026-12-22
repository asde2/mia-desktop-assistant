"""Persona tests: the system prompt and spoken lines must stay speakable."""
from __future__ import annotations

import random

import pytest

from co import persona


def test_system_prompt_is_russian_and_voice_friendly() -> None:
    prompt = persona.SYSTEM_PROMPT
    assert len(prompt) > 300
    assert "Китя" in prompt
    assert "по-русски" in prompt
    assert "markdown" in prompt  # explicit ban is part of the requirement
    assert "списк" in prompt


@pytest.mark.parametrize("kind", sorted(persona.LINES))
def test_every_line_is_short_and_single_sentence(kind: str) -> None:
    for line in persona.LINES[kind]:
        assert line, f"empty line in {kind}"
        assert "\n" not in line, f"multiline line in {kind}: {line!r}"
        assert len(line) <= 90, f"too long ({len(line)} chars) in {kind}: {line!r}"


def test_pick_returns_line_from_bucket() -> None:
    rng = random.Random(0)
    for kind in persona.LINES:
        line = persona.pick(kind, rng)
        assert line in persona.LINES[kind]


def test_pick_unknown_kind_is_empty() -> None:
    assert persona.pick("does-not-exist") == ""
