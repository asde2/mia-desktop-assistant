"""Offline tests for the anime voice effect and system-audio glue."""
from __future__ import annotations

import numpy as np
import pytest

from app.audio.system import SILENCE_RMS, SystemAudioHub
from app.voice.fx import pitch_up, soft_limit


def _sine(freq: float = 200.0, seconds: float = 0.5, sr: int = 24000) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / sr
    return (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _f0(pcm: np.ndarray, sr: int = 24000) -> float:
    chunk = pcm[sr // 4: sr // 2]
    chunk = chunk - chunk.mean()
    corr = np.correlate(chunk, chunk, "full")[chunk.size - 1:]
    corr /= corr[0] + 1e-9
    lo, hi = int(sr / 600), int(sr / 80)
    peak = int(np.argmax(corr[lo:hi])) + lo
    return sr / peak


@pytest.mark.parametrize("semitones", [0.0, 1.8, 2.0])
def test_pitch_up_raises_frequency(semitones: float) -> None:
    pcm = _sine(200.0)
    shifted = pitch_up(pcm, semitones)
    expected = 200.0 * 2 ** (semitones / 12.0)
    assert _f0(shifted) == pytest.approx(expected, rel=0.05)
    assert shifted.dtype == np.float32


def test_pitch_up_is_shorter_and_keeps_zero_shift() -> None:
    pcm = _sine(200.0)
    assert np.array_equal(pitch_up(pcm, 0.0), pcm)
    assert pitch_up(pcm, 1.8).size < pcm.size


def test_soft_limit_clamps_peak() -> None:
    loud = np.ones(1000, dtype=np.float32) * 1.5
    limited = soft_limit(loud, peak=0.85)
    assert float(np.max(np.abs(limited))) <= 0.851
    quiet = np.ones(1000, dtype=np.float32) * 0.2
    assert np.array_equal(soft_limit(quiet), quiet)


# --------------------------------------------------------------------------- #
# SystemAudioHub glue (no real device)
# --------------------------------------------------------------------------- #
class _FakeRecorder:
    def __init__(self, pcm: np.ndarray) -> None:
        self.pcm = pcm
        self.available = True
        self.last_error = ""

    def recent(self, seconds: float | None = None) -> np.ndarray:
        return self.pcm


def test_hub_listen_uses_transcriber() -> None:
    pcm = _sine(220.0, seconds=2.0) * 0.5
    SystemAudioHub.instance = _FakeRecorder(pcm)  # type: ignore[assignment]
    SystemAudioHub.transcriber = lambda audio: "привет из системного звука"
    try:
        assert SystemAudioHub.listen(5) == "привет из системного звука"
    finally:
        SystemAudioHub.instance = None
        SystemAudioHub.transcriber = None


def test_hub_reports_silence_and_missing_recorder() -> None:
    SystemAudioHub.instance = _FakeRecorder(np.zeros(32000, dtype=np.float32))  # type: ignore[assignment]
    SystemAudioHub.transcriber = lambda audio: "не должно вызваться"
    try:
        message = SystemAudioHub.listen(2)
        assert "тихо" in message
    finally:
        SystemAudioHub.instance = None
        SystemAudioHub.transcriber = None

    SystemAudioHub.instance = None
    assert "не записываю" in SystemAudioHub.listen(2)


def test_silence_threshold_is_sane() -> None:
    assert 0 < SILENCE_RMS < 0.01
