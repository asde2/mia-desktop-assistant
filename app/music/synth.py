"""Лёгкий синтезатор Мии: превращает нотную партитуру в тёплый стерео-WAV.

Используются только numpy + soundfile (уже есть в окружении).  Никаких
сэмплов и внешних библиотек: каждый звук синтезируется математически, поэтому
музыка полностью оригинальная и офлайн.
"""
from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any, Iterable

import numpy as np

log = logging.getLogger("music.synth")

SAMPLE_RATE = 44100


def midi_to_hz(pitch: float) -> float:
    return 440.0 * (2.0 ** ((float(pitch) - 69.0) / 12.0))


def _fade_in_out(signal: np.ndarray, sr: int, fade_in: float = 0.006, fade_out: float = 0.02) -> np.ndarray:
    n = int(signal.size)
    if n <= 1:
        return signal
    fi = min(n // 2, max(1, int(fade_in * sr)))
    fo = min(n // 2, max(1, int(fade_out * sr)))
    if fi > 0:
        signal[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)
    if fo > 0:
        signal[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)
    return signal


def _sine(phase: np.ndarray) -> np.ndarray:
    return np.sin(phase).astype(np.float32)


def _pad_wave(freq: float, t: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    # Мягкий «струнный» пад: две слегка расстроенные гармонические волны.
    out = np.zeros(t.size, dtype=np.float32)
    for detune, weight in ((0.997, 0.46), (1.003, 0.46), (2.001, 0.08)):
        phase = 2.0 * np.pi * freq * detune * t
        for harmonic, gain in ((1, 1.0), (2, 0.22), (3, 0.10), (4, 0.045)):
            out += (weight * gain) * _sine(phase * harmonic)
    return out * 0.55


def _tone(part: str, freq: float, duration_s: float, sr: int, rng: np.random.Generator) -> np.ndarray:
    duration_s = max(0.04, float(duration_s))
    if part == "pad":
        release = 0.55
        n = max(1, int((duration_s + release) * sr))
        t = np.arange(n, dtype=np.float32) / sr
        wave = _pad_wave(freq, t, rng)
        attack = min(0.32, max(0.08, duration_s * 0.22))
        env = np.minimum(1.0, t / attack)
        held = env.copy()
        tail_start = duration_s
        tail = t >= tail_start
        if tail.any():
            frac = np.clip((t[tail] - tail_start) / release, 0.0, 1.0)
            held[tail] = (1.0 - frac) ** 1.5
        return _fade_in_out(wave * held, sr, 0.02, 0.03)
    if part == "bass":
        release = 0.12
        n = max(1, int((duration_s + release) * sr))
        t = np.arange(n, dtype=np.float32) / sr
        phase = 2.0 * np.pi * freq * t
        wave = _sine(phase) + 0.28 * _sine(phase * 2) + 0.12 * _sine(phase * 3)
        env = (1.0 - np.exp(-t / 0.012)) * (0.62 + 0.38 * np.exp(-t * 1.6))
        tail = t >= duration_s
        if tail.any():
            frac = np.clip((t[tail] - duration_s) / release, 0.0, 1.0)
            env[tail] *= (1.0 - frac) ** 1.4
        return _fade_in_out(wave * env, sr, 0.004, 0.02).astype(np.float32)
    if part == "arp":
        release = 0.22
        n = max(1, int((duration_s + release) * sr))
        t = np.arange(n, dtype=np.float32) / sr
        phase = 2.0 * np.pi * freq * t
        wave = _sine(phase) + 0.30 * _sine(phase * 2) + 0.10 * _sine(phase * 3)
        env = (1.0 - np.exp(-t / 0.004)) * np.exp(-t * 4.2)
        return _fade_in_out(wave * env * 0.8, sr, 0.003, 0.03).astype(np.float32)
    # melody / lead: колокольчик с лёгким вибрато
    release = 0.20
    n = max(1, int((duration_s + release) * sr))
    t = np.arange(n, dtype=np.float32) / sr
    vibrato = 0.0035 * np.sin(2.0 * np.pi * 5.0 * t)
    phase = 2.0 * np.pi * freq * t + vibrato
    wave = _sine(phase) + 0.26 * _sine(2.0 * phase) + 0.10 * _sine(3.0 * phase)
    env = (1.0 - np.exp(-t / 0.008)) * np.exp(-t * 1.55)
    tail = t >= duration_s
    if tail.any():
        frac = np.clip((t[tail] - duration_s) / release, 0.0, 1.0)
        env[tail] *= (1.0 - frac) ** 1.3
    return _fade_in_out(wave * env, sr, 0.004, 0.03).astype(np.float32)


def _drum(kind: str, sr: int, rng: np.random.Generator) -> np.ndarray:
    if kind == "kick":
        dur = 0.28
        n = int(dur * sr)
        t = np.arange(n, dtype=np.float32) / sr
        f0, f1 = 130.0, 43.0
        phase = 2.0 * np.pi * (f0 * t + (f1 - f0) * t * t / (2.0 * dur))
        body = _sine(phase) * np.exp(-t * 14.0)
        click = rng.standard_normal(n).astype(np.float32) * np.exp(-t * 120.0) * 0.12
        return _fade_in_out((body + click).astype(np.float32), sr, 0.001, 0.02)
    if kind == "snare":
        dur = 0.22
        n = int(dur * sr)
        t = np.arange(n, dtype=np.float32) / sr
        noise = rng.standard_normal(n).astype(np.float32)
        noise = np.diff(noise, prepend=0.0)  # простой high-pass
        noise *= np.exp(-t * 24.0) * 0.24
        tone = _sine(2.0 * np.pi * 185.0 * t) * np.exp(-t * 28.0) * 0.22
        return _fade_in_out((noise + tone).astype(np.float32), sr, 0.001, 0.02)
    # hihat
    dur = 0.09
    n = int(dur * sr)
    t = np.arange(n, dtype=np.float32) / sr
    noise = rng.standard_normal(n).astype(np.float32)
    noise = np.diff(noise, prepend=0.0)
    noise = np.diff(noise, prepend=0.0)
    return _fade_in_out((noise * np.exp(-t * 62.0) * 0.16).astype(np.float32), sr, 0.0005, 0.015)


_PAN = {"melody": 0.12, "pad": 0.0, "bass": 0.0, "arp": -0.22, "drums": 0.0}
_GAIN = {"melody": 0.72, "pad": 0.46, "bass": 0.62, "arp": 0.40, "drums": 0.92}


def render_wav(
    path: str | Path,
    notes: Iterable[dict[str, Any]],
    *,
    bpm: float,
    total_beats: float,
    sample_rate: int = SAMPLE_RATE,
    seed: int = 0,
    tail_beats: float = 2.0,
) -> Path:
    """Render notes to a stereo 16-bit WAV file and return its path."""
    sr = int(sample_rate)
    beat_s = 60.0 / max(30.0, float(bpm))
    total_s = (max(1.0, float(total_beats)) + max(0.0, float(tail_beats))) * beat_s + 0.8
    buffer = np.zeros((max(1, int(math.ceil(total_s * sr))), 2), dtype=np.float32)
    rng = np.random.default_rng(int(seed) & 0xFFFFFFFF)

    for note in notes:
        part = str(note.get("part") or "melody")
        start_s = max(0.0, float(note.get("start", 0.0)) * beat_s)
        dur_s = max(0.03, float(note.get("duration", 0.25)) * beat_s)
        velocity = max(0.05, min(1.0, float(note.get("velocity", 80)) / 127.0))
        if part == "drums":
            pitch = int(note.get("pitch", 36))
            kind = "kick" if pitch <= 36 else ("snare" if pitch <= 40 else "hihat")
            wave = _drum(kind, sr, rng) * velocity * _GAIN["drums"]
        else:
            freq = midi_to_hz(float(note.get("pitch", 60)))
            wave = _tone(part, freq, dur_s, sr, rng) * velocity * _GAIN.get(part, 0.6)
        start_idx = int(round(start_s * sr))
        if start_idx >= buffer.shape[0]:
            continue
        wave = wave[: max(1, buffer.shape[0] - start_idx)]
        pan = _PAN.get(part, 0.0)
        left_gain = math.cos((pan + 1.0) * math.pi / 4.0)
        right_gain = math.sin((pan + 1.0) * math.pi / 4.0)
        chunk = buffer[start_idx : start_idx + wave.size]
        chunk[:, 0] += wave * left_gain
        chunk[:, 1] += wave * right_gain

    # Очень короткое стерео-эхо для ощущения пространства.
    delay = int(0.33 * sr)
    if delay < buffer.shape[0]:
        echo = buffer[:-delay].copy() * 0.11
        buffer[delay:, 0] += echo[:, 1]
        buffer[delay:, 1] += echo[:, 0]

    peak = float(np.max(np.abs(buffer))) if buffer.size else 0.0
    if peak > 1e-8:
        buffer = buffer * (0.86 / max(peak, 0.86))
    # Мягкое ограничение и общие fade-in/out.
    buffer = np.tanh(buffer * 1.15) / np.tanh(1.15)
    fade_in = min(buffer.shape[0] // 2, int(0.025 * sr))
    fade_out = min(buffer.shape[0] // 2, int(0.22 * sr))
    if fade_in > 0:
        buffer[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)[:, None]
    if fade_out > 0:
        buffer[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)[:, None]

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        import soundfile as sf

        sf.write(str(target), buffer, sr, subtype="PCM_16")
    except Exception:
        # Аварийный запасной вариант без soundfile: обычный wave + int16.
        import wave

        pcm = np.clip(buffer * 32767.0, -32768, 32767).astype("<i2")
        with wave.open(str(target), "wb") as handle:
            handle.setnchannels(2)
            handle.setsampwidth(2)
            handle.setframerate(sr)
            handle.writeframes(pcm.tobytes())
    return target


__all__ = ["SAMPLE_RATE", "midi_to_hz", "render_wav"]
