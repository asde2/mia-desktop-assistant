"""Russian text-to-speech with three engines and automatic degradation.

Order of preference (`engine="auto"`):
  1. ``edge``  — Microsoft neural voice (natural, needs network, flaky IP-wise)
  2. ``piper`` — offline neural voice (fast, always works)
  3. ``sapi``  — Windows built-in Irina (robotic, but guaranteed)

Everything returns mono float32 PCM at 24 kHz, so the player stays trivial.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import subprocess
import tempfile
import time
from collections import OrderedDict
from pathlib import Path

import numpy as np
import soundfile as sf

from ..audio.out import SAMPLE_RATE
from .fx import _sinc_read, apply_gain, fade_edges, pitch_shift, soft_limit, time_stretch, tremolo
from .expressive import micro_variation, pause_after, strip_tags
from .foreign import ForeignVoice
from .languages import RU, split_speech, tidy
from .normalize import normalize
from .silero import SPEAKERS, SileroVoice
from .emotion import (
    VoiceProfile,
    clamp_strength,
    format_edge_pitch,
    format_edge_rate,
    format_edge_volume,
    profile_for,
)
from ..config import ROOT

log = logging.getLogger("tts")

PIPER_MODEL = ROOT / "assets" / "models" / "piper" / "ru_RU-irina-medium.onnx"

_MARKUP = re.compile(r"[*_`#>~]+|\[[^\]]*\]\([^)]*\)|https?://\S+")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
_SENT_SPLIT = re.compile(r"(?<=[.!?…])\s+")


def sanitize(text: str) -> str:
    text = _MARKUP.sub(" ", strip_tags(text))
    text = _EMOJI.sub("", text)
    text = text.replace("«", " ").replace("»", " ").replace("—", " — ")
    text = re.sub(r"\s+([.,!?…:;)])", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def split_sentences(text: str, max_len: int = 220) -> list[str]:
    parts = [p.strip() for p in _SENT_SPLIT.split(text) if p.strip()]
    out: list[str] = []
    for part in parts:
        while len(part) > max_len:
            cut = part.rfind(",", 0, max_len)
            cut = cut if cut > 60 else max_len
            out.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            out.append(part)
    return out


def resample(pcm: np.ndarray, sr: int, target: int = SAMPLE_RATE) -> np.ndarray:
    if sr == target or pcm.size == 0:
        return pcm.astype(np.float32)
    n = max(1, int(round(pcm.size * target / sr)))
    x_old = np.linspace(0.0, 1.0, pcm.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, n, endpoint=False)
    return np.interp(x_new, x_old, pcm).astype(np.float32)


def trim_silence(pcm: np.ndarray, before: float = 0.05, after: float = 0.12) -> np.ndarray:
    """Срезать тишину по краям: Supertonic добавляет до 0,6 с с каждой стороны."""
    step = SAMPLE_RATE // 100
    count = pcm.size // step
    if count < 3:
        return pcm
    level = np.sqrt(np.mean(np.square(pcm[: count * step].reshape(count, step)), axis=1))
    loud = np.flatnonzero(level > max(0.0015, float(level.max()) * 0.02))
    if loud.size == 0:
        return pcm
    first = max(0, int(loud[0]) * step - int(before * SAMPLE_RATE))
    last = min(pcm.size, (int(loud[-1]) + 1) * step + int(after * SAMPLE_RATE))
    return pcm[first:last]


class TTSEngine:
    """Blocking synthesis; call from a worker thread. Small LRU cache."""

    def __init__(
        self,
        engine: str = "auto",
        voice: str = "ru-RU-SvetlanaNeural",
        rate: str = "+6%",
        pitch: str = "+22Hz",
        semitones: float = 1.6,
        cache_size: int = 64,
        emotion_strength: float = 1.0,
        emotion_enabled: bool = True,
    ) -> None:
        self.engine = engine
        self.voice = voice
        self.rate = rate
        self.pitch = pitch
        self.semitones = float(semitones)
        # Мия 3.6: эмоциональная окраска голоса (силу применяет профиль).
        self.emotion_strength = clamp_strength(emotion_strength)
        self.emotion_enabled = bool(emotion_enabled)
        self.last_style = "neutral"
        self._cache: "OrderedDict[str, np.ndarray]" = OrderedDict()
        self._cache_size = cache_size
        self._piper = None
        self._edge_ok = True
        self._edge_block_until = 0.0
        self._lock = __import__("threading").Lock()
        self.last_engine = "-"
        # Мия 3.7: Silero — живой голос без интернета; общий темп речи.
        self.silero = SileroVoice()
        self.silero_speaker = SPEAKERS[0]
        self.silero_semitones = 0.3
        self.speed = 1.0
        # Мия 4.3: язык разговора, язык текущей просьбы и голос для чужих языков.
        self.foreign = ForeignVoice()
        self.foreign_voice = "F2"
        self.language = RU
        self.language_hint = ""
        self.accent_level = 0  # китайский акцент: 0 нет, 1 лёгкий, 2 сильный

    # ---------------------------------------------------------------- api
    def say(self, text: str, *, style: str | None = None) -> np.ndarray:
        clean = sanitize(text)
        if not clean:
            return np.zeros(0, dtype=np.float32)
        profile = profile_for(style, strength=self.emotion_strength) if self.emotion_enabled else profile_for(None)
        self.last_style = profile.key
        ready = self.foreign.languages()
        if ready:
            parts = split_speech(clean, mode=self.language, hint=self.language_hint, available=ready)
            if any(lang != RU for lang, _ in parts):
                return self._say_mixed(parts, profile)
        return self._say_russian(clean, profile)

    def _say_mixed(self, parts: list[tuple[str, str]], profile: VoiceProfile) -> np.ndarray:
        """Каждый кусочек фразы читает голос своего языка."""
        out: list[np.ndarray] = []
        for lang, part in parts:
            pcm = np.zeros(0, dtype=np.float32)
            if lang != RU:
                pcm = self.say_foreign(part, lang, profile)
            if pcm.size == 0:  # чужой голос не справился — прежний путь
                part = part.strip(" ,;:)")
                if not normalize(part):
                    continue
                pcm = self._say_russian(part, profile)
            if pcm.size:
                if out:
                    out.append(np.zeros(int(0.12 * SAMPLE_RATE), dtype=np.float32))
                out.append(pcm)
        return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)

    def say_foreign(self, text: str, lang: str, profile: VoiceProfile | None = None) -> np.ndarray:
        profile = profile or profile_for(None)
        clean = tidy(text)
        if not re.search(r"\w", clean):
            return np.zeros(0, dtype=np.float32)
        # Темп задаёт сама модель: растягивать готовый звук не нужно.
        speed = max(0.7, min(1.5, self.speed * (1.0 + (profile.pace - 1.0) * 0.5)))
        if lang == "zh" and len(clean) <= 3:
            speed *= 0.8  # одиночный слог иначе пролетает за четверть секунды
        key = f"foreign|{lang}|{self.foreign_voice}|{speed:.3f}|{profile.key}|{profile.gain:.3f}|{profile.tremolo_depth:.4f}|{clean}"
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        started = time.monotonic()
        pcm, rate = self.foreign.speak(clean, lang, self.foreign_voice, speed)
        if pcm.size == 0 or not rate:
            return np.zeros(0, dtype=np.float32)
        if rate != SAMPLE_RATE:
            count = max(1, int(round(pcm.size * SAMPLE_RATE / rate)))
            pcm = _sinc_read(pcm, count, rate / SAMPLE_RATE)
        pcm = trim_silence(pcm)
        # Громкость как у русского голоса, иначе языки скачут в одной фразе.
        voiced = pcm[np.abs(pcm) > 0.02]
        if voiced.size:
            level = float(np.sqrt(np.mean(np.square(voiced))))
            pcm = pcm * min(4.0, 0.11 / level, 0.85 / float(np.max(np.abs(pcm))))
        pcm = self._apply_profile(fade_edges(pcm.astype(np.float32)), profile)
        self.last_engine = f"foreign:{lang}"
        log.info("foreign [%s] %.2fs audio in %.2fs", lang, pcm.size / SAMPLE_RATE, time.monotonic() - started)
        with self._lock:
            self._cache[key] = pcm
            if len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return pcm

    def _say_russian(self, clean: str, profile: VoiceProfile) -> np.ndarray:
        key = (
            f"{self.engine}|{self.voice}|{self.rate}|{self.pitch}|{self.semitones}|"
            f"{profile.key}|{profile.pitch_semitones:.3f}|{profile.pace:.3f}|"
            f"{profile.gain:.3f}|{profile.tremolo_depth:.4f}|"
            f"{self.silero_speaker}|{self.silero_semitones}|{self.speed:.3f}|{self.accent_level}|{clean}"
        )
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]

        pcm = np.zeros(0, dtype=np.float32)
        order = self._engine_order()
        for name in order:
            pcm = self._run(name, clean, profile)
            if pcm.size:
                if self.speed != 1.0:
                    pcm = time_stretch(pcm, self.speed)
                self.last_engine = name
                break
        if pcm.size == 0:
            log.error("all TTS engines failed for: %s", clean[:60])
            return pcm

        with self._lock:
            self._cache[key] = pcm
            if len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return pcm

    def pause_after(self, text: str, style: str | None = None) -> np.ndarray:
        """Тишина после фразы: дыхание между предложениями."""
        seconds = pause_after(sanitize(text), style) / max(0.5, self.speed)
        return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)

    def close(self) -> None:
        self.silero.close()
        self.foreign.close()

    def _engine_order(self) -> list[str]:
        if self.engine in ("edge", "piper", "sapi"):
            base = [self.engine]
        else:  # auto | silero
            base = ["edge", "piper", "sapi"]
            if self.silero.ready:
                base.insert(0, "silero")
        if self._edge_block_until > time.monotonic():
            base = [e for e in base if e != "edge"]
        if "piper" not in base and PIPER_MODEL.exists() and self.engine in ("auto", "edge"):
            base.append("piper")
        if "sapi" not in base:
            base.append("sapi")
        return base

    def _run(self, name: str, text: str, profile: VoiceProfile | None = None) -> np.ndarray:
        profile = profile or profile_for(None)
        try:
            if name == "silero":
                return self._silero_say(text, profile)
            if name == "piper":
                return self._piper_say(text, profile)
            if name == "edge":
                return self._edge_say(text, profile)
            if name == "sapi":
                return self._sapi_say(text, profile)
        except Exception:
            log.exception("tts engine %s crashed", name)
        return np.zeros(0, dtype=np.float32)

    # ------------------------------------------------------------ silero
    def _silero_say(self, text: str, profile: VoiceProfile) -> np.ndarray:
        started = time.monotonic()
        parts: list[np.ndarray] = []
        for part in split_sentences(text, 400):
            words = normalize(part)
            if not re.search(r"[а-яё]", words, re.IGNORECASE):
                continue
            pcm = self.silero.say(words, self.silero_speaker, self.accent_level)
            if pcm.size == 0:
                return pcm
            # Голос и так живой. Сдвиг тона двигает и тембр, поэтому он маленький и
            # почти одинаковый во всех фразах: иначе слышен «переход» между голосами.
            tone, tempo = micro_variation(part)
            semitones = self.silero_semitones + profile.pitch_semitones * 0.3 + tone * 0.3
            pace = (1.0 + (profile.pace - 1.0) * 0.6) * tempo
            if abs(semitones) >= 0.1:
                pcm = pitch_shift(pcm, semitones)
                pace /= 2.0 ** (semitones / 12.0)
            if abs(pace - 1.0) >= 0.04:
                pcm = time_stretch(pcm, pace)
            if parts:
                parts.append(np.zeros(int(0.18 * SAMPLE_RATE), dtype=np.float32))
            parts.append(fade_edges(pcm))
        if not parts:
            return np.zeros(0, dtype=np.float32)
        out = self._apply_profile(np.concatenate(parts), profile)
        log.info("silero %.2fs audio in %.2fs [%s]",
                 out.size / SAMPLE_RATE, time.monotonic() - started, profile.key)
        return out

    # ------------------------------------------------------------- piper
    def _apply_profile(self, pcm: np.ndarray, profile: VoiceProfile) -> np.ndarray:
        """Базовый лимитер → дрожь → громкость → финальный лимитер.

        Нейтральный профиль (gain=1, без дрожи) даёт тот же звук, что и до
        3.6; тихие эмоции остаются тише, а возбуждённые — громче, потому что
        финальный лимитер мягче базового (0.98 против 0.85).
        """
        out = soft_limit(pcm, 0.85)
        if profile.tremolo_depth > 0.0:
            out = tremolo(out, profile.tremolo_hz, profile.tremolo_depth)
        if abs(profile.gain - 1.0) > 1e-4:
            out = apply_gain(out, profile.gain)
        return soft_limit(out, 0.98)

    def _piper_say(self, text: str, profile: VoiceProfile | None = None) -> np.ndarray:
        profile = profile or profile_for(None)
        voice = self._load_piper()
        if voice is None:
            return np.zeros(0, dtype=np.float32)
        started = time.monotonic()
        chunks: list[bytes] = []
        syn_config = None
        if profile.key != "neutral":
            try:
                from piper import SynthesisConfig

                syn_config = SynthesisConfig(
                    length_scale=float(profile.piper_length_scale),
                    noise_scale=float(profile.noise_scale),
                    noise_w_scale=float(profile.noise_w_scale),
                )
            except Exception:
                # Старая версия Piper без SynthesisConfig — остаётся только
                # ресемплинг тона/темпа и громкость, голос всё равно отличим.
                log.debug("piper SynthesisConfig unavailable", exc_info=True)
                syn_config = None
        for chunk in voice.synthesize(text, syn_config):
            chunks.append(chunk.audio_int16_bytes)
        raw = b"".join(chunks)
        if not raw:
            return np.zeros(0, dtype=np.float32)
        pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        sr = getattr(voice.config, "sample_rate", 22050)
        pcm = pitch_shift(resample(pcm, int(sr)), self.semitones + profile.pitch_semitones)
        pcm = self._apply_profile(pcm, profile)
        log.info(
            "piper %.2fs audio in %.2fs [%s]",
            pcm.size / SAMPLE_RATE, time.monotonic() - started, profile.key,
        )
        return pcm

    def _load_piper(self):
        with self._lock:
            if self._piper is not None:
                return self._piper or None
            if not PIPER_MODEL.exists():
                log.warning("piper model missing: %s", PIPER_MODEL)
                self._piper = False
                return None
            try:
                from piper import PiperVoice

                started = time.monotonic()
                self._piper = PiperVoice.load(str(PIPER_MODEL))
                log.info("piper loaded in %.1fs", time.monotonic() - started)
            except Exception:
                log.exception("cannot load piper")
                self._piper = False
            return self._piper or None

    # -------------------------------------------------------------- edge
    def _edge_say(self, text: str, profile: VoiceProfile | None = None) -> np.ndarray:
        profile = profile or profile_for(None)
        import edge_tts

        async def _collect() -> bytes:
            comm = edge_tts.Communicate(
                text,
                self.voice,
                rate=format_edge_rate(self.rate, profile),
                volume=format_edge_volume(profile),
                pitch=format_edge_pitch(self.pitch, profile),
            )
            buf = bytearray()
            async for chunk in comm.stream():
                if chunk.get("type") == "audio":
                    buf.extend(chunk["data"])
            return bytes(buf)

        # Edge is flaky from some networks: one short attempt, then Piper.
        # Two 7-second timeouts used to leave the pet silent for ~15 seconds.
        for attempt in range(1):
            try:
                started = time.monotonic()
                raw = asyncio.run(asyncio.wait_for(_collect(), 4))
                if not raw:
                    raise RuntimeError("empty audio")
                pcm, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=False)
                pcm = resample(np.asarray(pcm, dtype=np.float32), int(sr))
                pcm = self._apply_profile(pcm, profile)
                self._block_edge(0.0)
                log.info(
                    "edge %.2fs audio in %.2fs [%s]",
                    pcm.size / SAMPLE_RATE, time.monotonic() - started, profile.key,
                )
                return pcm
            except Exception as exc:
                log.warning("edge attempt %d: %s", attempt + 1, exc)
        self._block_edge(900.0)  # give up on edge for 15 minutes
        return np.zeros(0, dtype=np.float32)

    def _block_edge(self, seconds: float) -> None:
        self._edge_block_until = time.monotonic() + seconds

    # -------------------------------------------------------------- sapi
    def _sapi_say(self, text: str, profile: VoiceProfile | None = None) -> np.ndarray:
        profile = profile or profile_for(None)
        sapi_rate = max(-10, min(10, int(round(1.0 + (profile.pace - 1.0) * 10.0))))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                wav = Path(tmp) / "say.wav"
                script = (
                    "Add-Type -AssemblyName System.Speech; "
                    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo("
                    "24000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, "
                    "[System.Speech.AudioFormat.AudioChannel]::Mono); "
                    f"$s.SetOutputToWaveFile('{wav}', $fmt); $s.Rate = {sapi_rate}; "
                    "$s.Speak([Console]::In.ReadToEnd()); $s.Dispose()"
                )
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                    input=text.encode("utf-8"),
                    capture_output=True,
                    timeout=90,
                )
                if not wav.exists() or wav.stat().st_size < 2000:
                    log.error("sapi produced nothing: %s", proc.stderr.decode("utf-8", "ignore")[:200])
                    return np.zeros(0, dtype=np.float32)
                pcm, sr = sf.read(str(wav), dtype="float32", always_2d=False)
                pcm = resample(np.asarray(pcm, dtype=np.float32), int(sr))
                pcm = pitch_shift(pcm, self.semitones + profile.pitch_semitones)
                return self._apply_profile(pcm, profile)
        except Exception:
            log.exception("sapi crashed")
            return np.zeros(0, dtype=np.float32)

    # ----------------------------------------------------------- helpers
    def status(self) -> str:
        if self.engine in ("auto", "silero") and self.silero.ready:
            return f"silero ({self.silero_speaker})"
        if self.engine not in ("auto", "silero"):
            return self.engine
        if self._edge_block_until > time.monotonic():
            return "piper (edge недоступен)"
        return "auto"


if __name__ == "__main__":  # python -m app.voice.tts "текст" [--play]
    import sys

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    phrase = "Привет! Я DeepSeek, китодевочка на твоём рабочем столе."
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if args:
        phrase = args[0]
    eng = TTSEngine()
    t0 = time.monotonic()
    audio = eng.say(phrase)
    dt = time.monotonic() - t0
    print(f"[{eng.last_engine}] {audio.size / SAMPLE_RATE:.2f}s audio in {dt:.2f}s")
    if audio.size and "--play" in sys.argv:
        from ..audio.out import AudioOut

        out = AudioOut()
        out.enqueue(audio)
        out.wait_idle()
        out.close()
        print("played")
