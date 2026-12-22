"""Мия 3.6: голос по настроению и обиде — профили, DSP, TTS, Pipeline."""
from __future__ import annotations

import asyncio
import io
import logging
import math
import queue
import re
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from app import pipeline as pipeline_mod
from app.config import Config
from app.voice import emotion as emotion_mod
from app.voice import fx
from app.voice import tts as tts_mod
from app.voice.emotion import (
    PROFILES,
    VOICE_EMOTIONS,
    current_emotion,
    describe_emotion,
    format_edge_pitch,
    format_edge_rate,
    format_edge_volume,
    profile_for,
    resolve_emotion,
)
from app.voice.fx import apply_gain, pitch_shift, pitch_up, soft_limit, tremolo
from app.voice.tts import TTSEngine


def _sine(freq: float = 200.0, seconds: float = 0.5, sr: int = 24000, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _f0(pcm: np.ndarray, sr: int = 24000) -> float:
    chunk = pcm[sr // 4: sr // 2].astype(np.float64)
    chunk = chunk - chunk.mean()
    corr = np.correlate(chunk, chunk, "full")[chunk.size - 1:]
    corr = corr / (corr[0] + 1e-9)
    lo, hi = int(sr / 600), int(sr / 80)
    peak = int(np.argmax(corr[lo:hi])) + lo
    return sr / peak


# ---------------------------------------------------------------- профили
def test_emotion_registry_labels_and_aliases() -> None:
    assert VOICE_EMOTIONS == (
        "neutral", "warm", "playful", "mischievous", "sultry", "calm",
        "tired", "sad", "serious", "night", "offended", "angry",
    )
    assert set(PROFILES) == set(VOICE_EMOTIONS)
    assert all(p.label and p.key == key for key, p in PROFILES.items())
    assert set(emotion_mod.MOOD_TO_EMOTION) == {
        "warm", "playful", "mischievous", "calm", "tired", "serious", "night",
    }
    # русские названия настроений и эмоций тоже принимаются
    for word, key in (
        ("игривое", "playful"), ("озорное", "mischievous"), ("усталое", "tired"),
        ("серьёзное", "serious"), ("ночное", "night"), ("тёплое", "warm"),
        ("спокойная", "calm"), ("обиженная", "offended"), ("обида", "offended"),
        ("пошло", "sultry"), ("томная", "sultry"), ("грустно", "sad"),
        ("злая", "angry"), ("злым", "angry"),
    ):
        assert resolve_emotion(word) == key, word
    assert resolve_emotion("непонятное") == "neutral"
    assert resolve_emotion(None) == "neutral" and resolve_emotion("") == "neutral"
    assert "обижен" in describe_emotion("offended").casefold()
    assert "4.6" in describe_emotion("offended")


def test_playful_and_mischievous_are_more_excited() -> None:
    neutral = PROFILES["neutral"]
    for key in ("playful", "mischievous"):
        p = PROFILES[key]
        assert p.pitch_semitones > neutral.pitch_semitones
        assert p.pace > neutral.pace and p.gain > neutral.gain
        assert p.edge_rate_delta_percent > 0 and p.edge_pitch_delta_hz > 0
        assert p.noise_scale > neutral.noise_scale and p.noise_w_scale > neutral.noise_w_scale
        assert p.piper_length_scale < 1.0  # быстрее и выше — возбуждённее
    # озорной — самый звонкий и быстрый из «возбуждённых»
    assert PROFILES["mischievous"].pitch_semitones > PROFILES["playful"].pitch_semitones
    assert PROFILES["mischievous"].pace > PROFILES["playful"].pace
    assert PROFILES["mischievous"].gain > PROFILES["playful"].gain
    assert "возбужд" in PROFILES["playful"].label.casefold()
    assert "возбужд" in PROFILES["mischievous"].label.casefold()


def test_sultry_sad_and_angry_profiles() -> None:
    sultry = PROFILES["sultry"]
    assert sultry.pitch_semitones < 0 and sultry.pace < 0.95 and sultry.gain < 1.0
    assert sultry.tremolo_hz > 0 and 0 < sultry.tremolo_depth < 0.05
    assert sultry.noise_scale > PROFILES["neutral"].noise_scale
    assert "пошл" in sultry.label.casefold() and "томн" in sultry.label.casefold()
    sad = PROFILES["sad"]
    assert sad.pitch_semitones < 0 and sad.pace < 0.85 and sad.gain < 0.85
    assert sad.tremolo_hz > 0 and sad.tremolo_depth > 0
    assert "груст" in sad.label.casefold()
    angry = PROFILES["angry"]
    assert angry.pitch_semitones < 0 and angry.pace > 1.0 and angry.gain > 1.1
    assert angry.edge_rate_delta_percent > 0 and angry.tremolo_depth == 0
    assert "зл" in angry.label.casefold()
    for key in ("sultry", "sad", "angry"):
        for strength in (0.5, 1.0, 1.5, 2.0):
            p = profile_for(key, strength=strength)
            assert p.key == key and p.pace > 0 and p.gain > 0 and p.piper_length_scale > 0


def test_offended_is_lower_slower_quieter_with_tremolo() -> None:
    p = PROFILES["offended"]
    n = PROFILES["neutral"]
    assert p.pitch_semitones < n.pitch_semitones and p.pitch_semitones < 0
    assert p.pace < 1.0 and p.gain < 1.0
    assert p.piper_length_scale > 1.0
    assert p.edge_rate_delta_percent < 0 and p.edge_pitch_delta_hz < 0
    assert p.tremolo_hz > 0 and p.tremolo_depth > 0
    assert p.noise_scale < n.noise_scale and p.noise_w_scale < n.noise_w_scale
    assert "обижен" in p.label.casefold()


def test_other_moods_have_distinct_prosody() -> None:
    n = PROFILES["neutral"]
    # усталость: ниже, медленнее, тише
    t = PROFILES["tired"]
    assert t.pitch_semitones < n.pitch_semitones and t.pace < 1 and t.gain < 1
    # ночь: притихшая, но не такая медленная, как усталая; тише и ниже
    night = PROFILES["night"]
    assert night.pitch_semitones < 0 and night.pace < 1 and night.gain < 0.9
    # серьёзная: ниже/медленнее/тише, без дрожи
    s = PROFILES["serious"]
    assert s.pitch_semitones < 0 and s.pace < 1 and s.gain < 1 and s.tremolo_depth == 0
    # спокойная: медленнее и мягче
    c = PROFILES["calm"]
    assert c.pitch_semitones < 0 and c.pace < 1 and c.gain < 1
    # тёплая: мягкий чуть более низкий тон, без ускорения
    w = PROFILES["warm"]
    assert w.pitch_semitones < 0 and w.pace < 1 and w.gain == 1.0
    # все профили различимы
    signatures = {(p.pitch_semitones, p.pace, p.gain, p.tremolo_depth) for p in PROFILES.values()}
    assert len(signatures) == len(VOICE_EMOTIONS)


def test_neutral_matches_previous_voice_settings() -> None:
    p = PROFILES["neutral"]
    assert p.pitch_semitones == 0.0 and p.pace == 1.0 and p.gain == 1.0
    assert p.piper_length_scale == 1.0 and p.tremolo_depth == 0.0
    assert format_edge_rate("+6%", p) == "+6%"
    assert format_edge_pitch("+22Hz", p) == "+22Hz"
    assert format_edge_volume(p) == "+0%"


def test_emotion_strength_scales_and_bounds() -> None:
    assert profile_for("playful", strength=0).key == "neutral"
    assert profile_for("offended", strength=0) == PROFILES["neutral"]
    half = profile_for("playful", strength=0.5)
    assert half.pitch_semitones == pytest.approx(0.5)
    assert half.pace == pytest.approx(1.10)
    assert half.edge_rate_delta_percent == 6
    assert half.edge_pitch_delta_hz == 6
    assert half.tremolo_depth == 0.0
    double = profile_for("offended", strength=2.0)
    assert double.pitch_semitones == pytest.approx(-2.6)
    assert double.pace == pytest.approx(0.68)
    assert double.gain == pytest.approx(0.72)
    assert double.tremolo_depth == pytest.approx(0.12)
    assert profile_for("playful", strength=-5) == PROFILES["neutral"]
    big = profile_for("offended", strength=99.0)
    assert big.pitch_semitones == pytest.approx(-2.6)
    assert 0.55 <= big.pace <= 1.6 and 0.55 <= big.gain <= 1.4
    assert profile_for("playful", strength="abc") == PROFILES["playful"]
    assert profile_for("playful", strength=float("nan")) == PROFILES["playful"]
    assert profile_for("playful", strength=float("inf")) == PROFILES["playful"]
    # неизвестный стиль — нейтральный даже при силе
    assert profile_for("lol", strength=2.0) == PROFILES["neutral"]


def test_edge_formatters_and_piper_length_math() -> None:
    playful = PROFILES["playful"]
    assert format_edge_rate("+6%", playful) == "+18%"
    assert format_edge_pitch("+22Hz", playful) == "+34Hz"
    assert format_edge_volume(playful) == "+10%"
    offended = PROFILES["offended"]
    assert format_edge_rate("+6%", offended) == "-6%"
    assert format_edge_pitch("+22Hz", offended) == "+12Hz"
    assert format_edge_volume(offended) == "-14%"
    # терпимость к иным форматам/мусору
    assert format_edge_rate("-10%", PROFILES["neutral"]) == "-10%"
    assert format_edge_pitch("22Hz", PROFILES["neutral"]) == "+22Hz"
    assert format_edge_rate("abc", PROFILES["neutral"]) == "+0%"
    assert format_edge_pitch("", PROFILES["neutral"]) == "+0Hz"
    assert format_edge_rate("+95%", playful) == "+100%"
    assert format_edge_pitch("+110Hz", playful) == "+120Hz"
    for key in VOICE_EMOTIONS:
        p = PROFILES[key]
        expected = 2.0 ** (p.pitch_semitones / 12.0) / p.pace
        assert p.piper_length_scale == pytest.approx(expected, rel=1e-6)
        assert p.as_dict()["key"] == key


# -------------------------------------------------------------------- DSP
def test_pitch_shift_up_and_down() -> None:
    pcm = _sine(200.0)
    up = pitch_shift(pcm, 1.8)
    assert _f0(up) == pytest.approx(200.0 * 2 ** (1.8 / 12.0), rel=0.05)
    assert up.size < pcm.size and up.dtype == np.float32
    down = pitch_shift(pcm, -1.3)
    assert _f0(down) == pytest.approx(200.0 * 2 ** (-1.3 / 12.0), rel=0.05)
    assert down.size > pcm.size and down.dtype == np.float32
    assert np.array_equal(pitch_shift(pcm, 0.0), pcm)
    assert pitch_shift(np.zeros(0, dtype=np.float32), 3.0).size == 0
    # старая pitch_up не опускает тон (обратная совместимость)
    assert np.array_equal(pitch_up(pcm, -2.0), pcm)
    assert pitch_up(pcm, 1.8).size == pitch_shift(pcm, 1.8).size


def test_apply_gain_scales_and_leaves_identity() -> None:
    pcm = _sine(200.0, 0.2, amp=0.3)
    doubled = apply_gain(pcm, 2.0)
    assert np.allclose(doubled, pcm * 2.0)
    assert np.allclose(apply_gain(pcm, 0.5), pcm * 0.5)
    assert np.array_equal(apply_gain(pcm, 1.0), pcm)
    assert np.array_equal(apply_gain(pcm, 0.0), pcm)  # защита от заглушения
    assert np.array_equal(apply_gain(pcm, -1.0), pcm)
    assert np.array_equal(apply_gain(pcm, float("nan")), pcm)
    assert apply_gain(np.zeros(0, dtype=np.float32), 2.0).size == 0


def test_tremolo_makes_voice_quiver_without_clipping() -> None:
    dc = np.ones(24000, dtype=np.float32) * 0.5
    out = tremolo(dc, rate_hz=4.6, depth=0.06, sr=24000)
    assert out.shape == dc.shape and out.dtype == np.float32
    assert float(out.min()) >= 0.5 * (1 - 0.06) - 1e-4
    assert float(out.max()) <= 0.5 + 1e-4
    assert float(out.max() - out.min()) > 0.02
    # модуляция действительно на частоте ~4.6 Гц (проверяем спектр огибающей)
    spectrum = np.abs(np.fft.rfft((out - out.mean()).astype(np.float64)))
    freqs = np.fft.rfftfreq(out.size, 1.0 / 24000.0)
    peak_hz = float(freqs[int(np.argmax(spectrum))])
    assert 4.3 <= peak_hz <= 5.0, peak_hz
    assert np.array_equal(tremolo(dc, 4.6, 0.0), dc)
    assert np.array_equal(tremolo(dc, 0.0, 0.2), dc)
    assert np.array_equal(tremolo(dc, 4.6, -0.1), dc)
    clamped = tremolo(dc, 4.6, 9.0)  # глубина зажата до 0.5
    assert float(np.min(clamped)) >= 0.5 * (1 - 0.5) - 1e-4
    assert float(np.min(clamped)) < 0.3
    assert tremolo(np.zeros(0, dtype=np.float32), 4.6, 0.06).size == 0


# --------------------------------------------------------------- выбор эмоции
class _Cfg:
    voice_emotion_enabled = True


def test_current_emotion_maps_mood_and_offense(monkeypatch) -> None:
    cfg = _Cfg()
    monkeypatch.setattr("app.brain.humor.offense_level", lambda **kw: 0.0)
    for mood, expected in (
        ("warm", "warm"), ("playful", "playful"), ("mischievous", "mischievous"),
        ("calm", "calm"), ("tired", "tired"), ("serious", "serious"), ("night", "night"),
    ):
        monkeypatch.setattr("app.brain.humor.own_mood", lambda mood=mood, **kw: {"key": mood, "mood": mood})
        assert current_emotion(cfg=cfg) == expected, mood
    # старый формат без key — русское название
    monkeypatch.setattr("app.brain.humor.own_mood", lambda **kw: {"mood": "озорное"})
    assert current_emotion(cfg=cfg) == "mischievous"
    # обида важнее любого настроения
    monkeypatch.setattr("app.brain.humor.own_mood", lambda **kw: {"key": "playful"})
    monkeypatch.setattr("app.brain.humor.offense_level", lambda **kw: 0.25)
    assert current_emotion(cfg=cfg) == "offended"
    # сильная обида без извинения (например, 0.8) — уже злой голос
    monkeypatch.setattr("app.brain.humor.offense_level", lambda **kw: emotion_mod.ANGER_THRESHOLD)
    assert current_emotion(cfg=cfg) == "angry"
    monkeypatch.setattr("app.brain.humor.offense_level", lambda **kw: 0.2499)
    assert current_emotion(cfg=cfg) == "playful"
    # серьёзность после грусти звучит по-грустному
    monkeypatch.setattr("app.brain.humor.own_mood", lambda **kw: {"key": "serious", "recent": {"sad": 0.3}})
    assert current_emotion(cfg=cfg) == "sad"
    monkeypatch.setattr("app.brain.humor.own_mood", lambda **kw: {"key": "serious", "recent": {"sad": 0.0}})
    assert current_emotion(cfg=cfg) == "serious"
    # выключатель
    cfg_off = SimpleNamespace(voice_emotion_enabled=False)
    assert current_emotion(cfg=cfg_off) == "neutral"
    # ошибки не роняют озвучку
    monkeypatch.setattr("app.brain.humor.offense_level", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    assert current_emotion(cfg=cfg) == "neutral"


def test_config_voice_emotion_fields() -> None:
    fresh = Config()
    assert fresh.voice_emotion_enabled is True and fresh.voice_emotion_strength == 1.0
    voice = fresh.get("voice")
    assert voice["emotion_enabled"] is True and voice["emotion_strength"] == 1.0
    assert Config(voice_emotion_enabled=0).voice_emotion_enabled is False
    assert Config(voice_emotion_strength=0).voice_emotion_strength == 0.0
    assert Config(voice_emotion_strength=9).voice_emotion_strength == 2.0
    assert Config(voice_emotion_strength=-3).voice_emotion_strength == 0.0
    assert Config(voice_emotion_strength="abc").voice_emotion_strength == 1.0
    assert Config(voice_emotion_strength=float("nan")).voice_emotion_strength == 1.0
    assert Config(voice_emotion_strength=float("inf")).voice_emotion_strength == 1.0


def test_requested_emotion_explicit_tone_requests() -> None:
    cases = {
        "Скажи пошло, детка": "sultry",
        "Ответь томным голосом": "sultry",
        "Говори грустно": "sad",
        "Скажи печальным голосом": "sad",
        "Ответь злым голосом": "angry",
        "Разозлись и скажи сердито": "angry",
        "Скажи игриво": "playful",
        "Говори озорным тоном": "mischievous",
        "Скажи устало": "tired",
        "Говори серьёзно": "serious",
        "Говори ночным голосом": "night",
        "Скажи тёплым голосом": "warm",
        "Скажи обычным голосом": "neutral",
        "Ответь нейтрально": "neutral",
        "Пошути пошло": "sultry",
        "Пошути пошло и чёрно": "sultry",
    }
    for text, expected in cases.items():
        assert emotion_mod.requested_emotion(text) == expected, text
    for text in (
        "Мне грустно", "Он злой сегодня", "Какая пошлая шутка", "Ты злая",
        "Говори злым голосом, нет, не злым голосом", "Привет", "",
    ):
        if text == "Говори злым голосом, нет, не злым голосом":
            # первая просьба остаётся в силе; отрицание после неё не отменяет
            assert emotion_mod.requested_emotion(text) == "angry"
        else:
            assert emotion_mod.requested_emotion(text) is None, text


# --------------------------------------------------------------- TTS-движок
class _Chunk:
    def __init__(self, pcm: np.ndarray, sr: int = 22050) -> None:
        self.audio_int16_bytes = (np.clip(pcm, -1, 1) * 32767).astype(np.int16).tobytes()


class _FakePiperVoice:
    def __init__(self) -> None:
        self.config = SimpleNamespace(sample_rate=22050)
        self.calls: list[tuple[str, object]] = []

    def synthesize(self, text: str, syn_config=None):
        self.calls.append((text, syn_config))
        pcm = _sine(220.0, 0.6, sr=22050, amp=0.5)
        return [_Chunk(pcm)]


class _RecordingEngine(TTSEngine):
    def __init__(self, **kwargs) -> None:
        super().__init__(engine="piper", **kwargs)
        self.runs: list[tuple[str, str, str]] = []

    def _run(self, name, text, profile=None):
        profile = profile or profile_for(None)
        self.runs.append((name, text, profile.key))
        return _sine(200.0, 0.1)


def test_tts_say_uses_style_and_cache_key(monkeypatch) -> None:
    engine = _RecordingEngine()
    assert engine.last_style == "neutral"
    play = engine.say("Привет, милый.", style="playful")
    assert play.size and engine.last_style == "playful" and engine.last_engine == "piper"
    assert engine.runs == [("piper", "Привет, милый.", "playful")]
    # повтор того же стиля — из кэша, движок не вызывается
    engine.say("Привет, милый.", style="playful")
    assert len(engine.runs) == 1
    # тот же текст другим голосом — другой кэш-ключ и другой вызов
    engine.say("Привет, милый.", style="offended")
    assert len(engine.runs) == 2 and engine.runs[-1][2] == "offended"
    assert engine.last_style == "offended"
    # неизвестный/пустой стиль → neutral; выключенная эмоциональность → neutral
    engine.say("Другой текст.", style="unknown")
    assert engine.last_style == "neutral" and engine.runs[-1][2] == "neutral"
    engine.say("Третий текст.", style="playful")
    engine.emotion_enabled = False
    engine.say("Третий текст.", style="playful")
    assert engine.last_style == "neutral" and engine.runs[-1][2] == "neutral"
    engine.emotion_enabled = True
    engine.emotion_strength = 0.0
    engine.say("Четвёртый текст.", style="mischievous")
    assert engine.last_style == "neutral" and engine.runs[-1][2] == "neutral"
    engine.say("", style="playful")
    engine.say("   ", style="playful")
    assert engine.last_style == "neutral"  # пустой текст не синтезируется


def test_piper_gets_synthesisconfig_for_emotions_and_none_for_neutral(monkeypatch) -> None:
    engine = TTSEngine(engine="piper")
    voice = _FakePiperVoice()
    monkeypatch.setattr(engine, "_load_piper", lambda: voice)
    neutral = engine.say("Проверка голоса.", style="neutral")
    assert engine.last_style == "neutral"
    assert voice.calls[-1][1] is None
    playful = engine.say("Проверка голоса.", style="playful")
    cfg_play = voice.calls[-1][1]
    assert cfg_play is not None
    p = PROFILES["playful"]
    assert cfg_play.length_scale == pytest.approx(p.piper_length_scale)
    assert cfg_play.noise_scale == pytest.approx(p.noise_scale)
    assert cfg_play.noise_w_scale == pytest.approx(p.noise_w_scale)
    assert playful.size < neutral.size  # выше/быстрее — короче
    assert float(np.sqrt(np.mean(playful.astype(np.float64) ** 2))) > float(
        np.sqrt(np.mean(neutral.astype(np.float64) ** 2))
    )
    offended = engine.say("Проверка голоса.", style="offended")
    cfg_off = voice.calls[-1][1]
    assert cfg_off is not None and cfg_off.length_scale == pytest.approx(PROFILES["offended"].piper_length_scale)
    assert offended.size > neutral.size
    assert float(np.max(np.abs(offended))) < float(np.max(np.abs(neutral)))
    assert float(np.sqrt(np.mean(offended.astype(np.float64) ** 2))) < float(
        np.sqrt(np.mean(neutral.astype(np.float64) ** 2))
    )


def test_piper_real_model_changes_tone_rate_and_loudness() -> None:
    if not tts_mod.PIPER_MODEL.exists():
        pytest.skip("Piper model is not installed")
    engine = TTSEngine(engine="piper")
    phrase = "Привет! Я Мия. Как твои дела?"
    pcm = {key: engine.say(phrase, style=key) for key in ("neutral", "playful", "mischievous", "offended", "tired")}
    assert all(a.size for a in pcm.values())
    dur = {k: a.size for k, a in pcm.items()}
    rms = {k: float(np.sqrt(np.mean(a.astype(np.float64) ** 2))) for k, a in pcm.items()}
    assert dur["playful"] < dur["neutral"] < dur["offended"]
    # озорной голос — выше и громче; длительность может немного «плавать»
    # из-за стохастики Piper, но он всё равно быстрее нейтрального.
    assert dur["mischievous"] < dur["neutral"]
    assert rms["playful"] > rms["neutral"] > rms["offended"]
    assert rms["mischievous"] > rms["neutral"]
    # тон: оцениваем медианную F0 по озвученным фреймам
    def median_f0(a: np.ndarray) -> float:
        sr = 24000
        vals = []
        for start in range(a.size // 5, max(a.size // 5 + 1, a.size - a.size // 4 - sr // 20), sr // 20):
            ch = a[start:start + sr // 20].astype(np.float64)
            ch = ch - ch.mean()
            if ch.size < 400 or float(np.sqrt(np.mean(ch * ch))) < 0.015:
                continue
            corr = np.correlate(ch, ch, "full")[ch.size - 1:]
            corr = corr / (corr[0] + 1e-9)
            lo, hi = int(sr / 400), int(sr / 70)
            lag = int(np.argmax(corr[lo:hi])) + lo
            if corr[lag] > 0.35:
                vals.append(sr / lag)
        return float(np.median(vals)) if vals else 0.0

    f0 = {k: median_f0(a) for k, a in pcm.items()}
    assert f0["playful"] > f0["neutral"] > f0["offended"]
    assert f0["mischievous"] >= f0["playful"] * 0.99
    assert f0["tired"] < f0["neutral"] and rms["tired"] < rms["neutral"]
    assert dur["tired"] > dur["neutral"]


def test_edge_say_passes_emotion_rate_pitch_volume(monkeypatch) -> None:
    import edge_tts

    captured: list[dict] = []

    class FakeCommunicate:
        def __init__(self, text, voice, *, rate="+0%", volume="+0%", pitch="+0Hz", **kwargs):
            captured.append({"text": text, "voice": voice, "rate": rate, "volume": volume, "pitch": pitch})

        async def stream(self):
            pcm = _sine(220.0, 0.3, sr=24000, amp=0.4)
            buf = io.BytesIO()
            sf.write(buf, pcm, 24000, format="WAV", subtype="PCM_16")
            yield {"type": "audio", "data": buf.getvalue()}

    monkeypatch.setattr(edge_tts, "Communicate", FakeCommunicate)
    engine = TTSEngine(engine="edge")
    out = engine.say("Привет.", style="playful")
    assert out.size and captured[-1]["rate"] == "+18%" and captured[-1]["pitch"] == "+34Hz"
    assert captured[-1]["volume"] == "+10%" and captured[-1]["voice"] == engine.voice
    engine.say("Привет.", style="neutral")
    assert captured[-1]["rate"] == "+6%" and captured[-1]["pitch"] == "+22Hz" and captured[-1]["volume"] == "+0%"
    engine.say("Привет.", style="offended")
    assert captured[-1]["rate"] == "-6%" and captured[-1]["pitch"] == "+12Hz" and captured[-1]["volume"] == "-14%"


def test_sapi_script_uses_emotion_rate_and_pitch(monkeypatch) -> None:
    engine = TTSEngine(engine="sapi")
    scripts: list[str] = []

    def fake_run(cmd, **kwargs):
        script = cmd[-1]
        scripts.append(script)
        m = re.search(r"SetOutputToWaveFile\('([^']+)'", script)
        assert m, script
        pcm = _sine(220.0, 0.4, sr=24000, amp=0.3)
        sf.write(m.group(1), pcm, 24000, format="WAV", subtype="PCM_16")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(tts_mod.subprocess, "run", fake_run)
    neutral = engine._sapi_say("Привет.", PROFILES["neutral"])
    assert neutral.size and "$s.Rate = 1;" in scripts[-1]
    playful = engine._sapi_say("Привет.", PROFILES["playful"])
    assert playful.size and "$s.Rate = 3;" in scripts[-1]
    assert playful.size < neutral.size  # выше и быстрее
    offended = engine._sapi_say("Привет.", PROFILES["offended"])
    assert offended.size and "$s.Rate = -1;" in scripts[-1]
    assert offended.size > neutral.size
    assert float(np.sqrt(np.mean(offended.astype(np.float64) ** 2))) < float(
        np.sqrt(np.mean(neutral.astype(np.float64) ** 2))
    )


# ------------------------------------------------------- Pipeline _speaker_loop
class _StyleTTS:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    def say(self, text: str, *, style: str | None = None) -> np.ndarray:
        self.calls.append((text, style))
        return np.ones(8, dtype=np.float32) * 0.1


class _LegacyTTS:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def say(self, text: str) -> np.ndarray:
        self.calls.append(text)
        return np.ones(8, dtype=np.float32) * 0.1


class _Out:
    def __init__(self) -> None:
        self.items: list[np.ndarray] = []
        self.playing = False

    def enqueue(self, pcm: np.ndarray) -> None:
        self.items.append(pcm)


def _speaker_pipe(tts_obj, *, cfg=None):
    pipe = object.__new__(pipeline_mod.Pipeline)
    pipe.cfg = cfg or SimpleNamespace(voice_emotion_enabled=True)
    pipe._stop = threading.Event()
    pipe._speech = queue.Queue()
    pipe._voice_enabled = True
    pipe.tts = tts_obj
    pipe.out = _Out()
    pipe._last_voice_emotion = None
    for line in ("Первая фраза.", "Вторая фраза."):
        pipe._speech.put(line)
    pipe._speech.put(None)
    return pipe


def test_speaker_loop_applies_current_emotion_to_every_sentence(monkeypatch, caplog) -> None:
    monkeypatch.setattr(pipeline_mod, "current_emotion", lambda **kw: "mischievous", raising=False)
    # current_emotion импортируется внутри метода, поэтому подменяем модуль emotion
    monkeypatch.setattr(emotion_mod, "current_emotion", lambda **kw: "mischievous")
    tts = _StyleTTS()
    pipe = _speaker_pipe(tts)
    with caplog.at_level(logging.INFO, logger="pipeline"):
        pipe._speaker_loop()
    assert tts.calls == [("Первая фраза.", "mischievous"), ("Вторая фраза.", "mischievous")]
    assert len(pipe.out.items) == 2
    messages = [r.getMessage() for r in caplog.records if r.name == "pipeline"]
    assert messages.count("voice emotion: mischievous") == 1
    # при смене эмоции лог пишется заново
    pipe2 = _speaker_pipe(tts)
    seq = iter(["offended", "offended"])
    monkeypatch.setattr(emotion_mod, "current_emotion", lambda **kw: next(seq))
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="pipeline"):
        pipe2._speaker_loop()
    assert tts.calls[-2:] == [("Первая фраза.", "offended"), ("Вторая фраза.", "offended")]
    assert [r.getMessage() for r in caplog.records].count("voice emotion: offended") == 1


def test_speaker_loop_falls_back_for_legacy_tts_and_honors_disable(monkeypatch) -> None:
    monkeypatch.setattr(emotion_mod, "current_emotion", lambda **kw: "playful")
    tts = _LegacyTTS()
    pipe = _speaker_pipe(tts)
    pipe._speaker_loop()  # TypeError от style= ловится, звучит обычный голос
    assert tts.calls == ["Первая фраза.", "Вторая фраза."] and len(pipe.out.items) == 2
    # выключено — даже новый TTS получает нейтральный вызов без style
    style_tts = _StyleTTS()
    pipe2 = _speaker_pipe(style_tts, cfg=SimpleNamespace(voice_emotion_enabled=False))
    pipe2._speaker_loop()
    assert style_tts.calls == [("Первая фраза.", None), ("Вторая фраза.", None)]


def test_pipeline_voice_emotion_now_handles_errors_and_switch(monkeypatch) -> None:
    pipe = _speaker_pipe(_StyleTTS())
    monkeypatch.setattr(emotion_mod, "current_emotion", lambda **kw: "tired")
    assert pipe._voice_emotion_now() == "tired"
    pipe.cfg = SimpleNamespace(voice_emotion_enabled=False)
    assert pipe._voice_emotion_now() == "neutral"
    pipe.cfg = SimpleNamespace(voice_emotion_enabled=True)
    monkeypatch.setattr(emotion_mod, "current_emotion", lambda **kw: (_ for _ in ()).throw(RuntimeError("x")))
    assert pipe._voice_emotion_now() == "neutral"
