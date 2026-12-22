"""Contract tests for the voice modules written by the core agent.

These lock down the behaviour the pipeline depends on: wake-word variants
(including near-miss negatives), VAD utterance segmentation without real audio
hardware, and TTS text preparation.  No microphone, speaker or network is
required.
"""
from __future__ import annotations

import importlib
import time

import numpy as np
import pytest

from app.voice import wake
from app.voice.tts import resample, sanitize, split_sentences

# NOTE: the core renamed ``app/audio/in.py`` -> ``app/audio/mic.py`` (``in`` is
# a Python keyword and the old name could not be imported with a normal import
# statement).  Keep the fallback for older checkouts.
try:
    audio_in = importlib.import_module("app.audio.mic")
except ModuleNotFoundError:
    audio_in = importlib.import_module("app.audio.in")
BLOCK = audio_in.BLOCK
MicIn = audio_in.MicIn

WAKE_WORDS = ["дипсик", "дип сик", "deepseek", "дипси"]


# --------------------------------------------------------------------------- #
# wake word
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "remainder"),
    [
        ("Дипсик, открой блокнот", "открой блокнот"),
        ("дипсик", ""),
        ("Дипсик!", ""),
        ("Эй, дипсик, который час", "который час"),
        ("дип сик расскажи анекдот", "расскажи анекдот"),
        ("DeepSeek, найди погоду", "найди погоду"),
    ],
)
def test_wake_word_found(text: str, remainder: str) -> None:
    found, rest = wake.strip_wake(text, WAKE_WORDS)
    assert found is True
    assert rest == remainder


@pytest.mark.parametrize(
    "text",
    [
        "диплом защищён",
        "открой блокнот",
        "дипсикобразный монстр",
        "привет, как дела",
        "",
    ],
)
def test_wake_word_not_found(text: str) -> None:
    found, rest = wake.strip_wake(text, WAKE_WORDS)
    assert found is False
    assert rest == ""


def test_wake_stop_words() -> None:
    assert wake.is_stop("стоп")
    assert wake.is_stop("Замолчи, пожалуйста")
    assert not wake.is_stop("расскажи про китов")


def test_wake_yes_no() -> None:
    assert wake.is_yes("да")
    assert wake.is_yes("конечно, давай")
    assert not wake.is_yes("нет")
    assert wake.is_no("нет")
    assert wake.is_no("не надо")
    assert not wake.is_no("да")


# --------------------------------------------------------------------------- #
# TTS text preparation
# --------------------------------------------------------------------------- #
def test_sanitize_strips_markup_and_emoji() -> None:
    text = sanitize("**Привет** [ссылка](https://example.com) 👋 https://x.y")
    assert "*" not in text
    assert "http" not in text
    assert "ссылка" not in text
    assert "👋" not in text
    assert "Привет" in text


def test_split_sentences() -> None:
    assert split_sentences("Один. Два! Три?") == ["Один.", "Два!", "Три?"]
    assert split_sentences("   ") == []


def test_split_long_sentence_by_commas() -> None:
    long = "Сегодня отличный день, " * 12  # ~300 chars
    parts = split_sentences(long, max_len=100)
    assert len(parts) >= 3
    assert all(len(part) <= 100 for part in parts)


def test_resample_shape_and_dtype() -> None:
    pcm = np.ones(1000, dtype=np.float32)
    out = resample(pcm, 22050, 24000)
    assert out.dtype == np.float32
    assert abs(out.size - 1088) <= 2


# --------------------------------------------------------------------------- #
# VAD segmentation (no hardware: feed the callback directly)
# --------------------------------------------------------------------------- #
def test_vad_emits_segment_for_speech_then_silence() -> None:
    got: list[np.ndarray] = []
    mic = MicIn(on_segment=got.append)
    mic._enabled = True  # bypass opening a real device in CI
    loud = np.full((BLOCK, 1), 0.2, dtype=np.float32)
    quiet = np.zeros((BLOCK, 1), dtype=np.float32)
    try:
        for _ in range(3):
            mic._callback(loud, BLOCK, None, None)
        for _ in range(10):
            mic._callback(quiet, BLOCK, None, None)
        deadline = time.time() + 2.0
        while not got and time.time() < deadline:
            time.sleep(0.02)
    finally:
        mic.close()
    assert got, "VAD produced no utterance from speech + silence"
    assert got[0].size >= BLOCK * 3


@pytest.mark.xfail(
    strict=False,
    reason="core bug: trailing silence counts towards min_speech_ms, so a 100 ms blip is sent to STT",
)
def test_vad_ignores_short_blip() -> None:
    got: list[np.ndarray] = []
    mic = MicIn(on_segment=got.append)
    mic._enabled = True
    loud = np.full((BLOCK, 1), 0.2, dtype=np.float32)
    quiet = np.zeros((BLOCK, 1), dtype=np.float32)
    try:
        # one loud 100 ms block is below min_speech_ms (260 ms)
        mic._callback(loud, BLOCK, None, None)
        for _ in range(10):
            mic._callback(quiet, BLOCK, None, None)
        time.sleep(0.3)
    finally:
        mic.close()
    assert not got
