"""Мия 4.1: дождь, море, камин и шум для сосредоточения.

Звук рассчитывается на месте, без файлов и интернета. Когда Мия говорит, фон
становится тише.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Callable

import numpy as np

log = logging.getLogger("audio.ambient")

RATE = 24000
SECONDS = 24
_NAMES = {
    "rain": ("дождь", r"дожд\w*|ливень"), "sea": ("море", r"мор[еяю]\w*|прибой|океан\w*"),
    "fire": ("камин", r"камин\w*|кост[её]р\w*|огонь"), "noise": ("мягкий шум", r"(?:бел\w+|мягк\w+|коричнев\w+|фонов\w+)? ?шум\w*"),
}


def _shaped(rng: np.random.Generator, size: int, curve: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
    """Шум с заданным спектром; получается бесшовно зацикленным."""
    freqs = np.fft.rfftfreq(size, 1.0 / RATE)
    spectrum = np.fft.rfft(rng.standard_normal(size)) * curve(np.maximum(freqs, 1.0))
    wave = np.fft.irfft(spectrum, size)
    return wave / (np.sqrt(np.mean(wave * wave)) + 1e-9)


def _grains(rng: np.random.Generator, size: int, count: int, length: tuple[float, float], power: float,
            tone: tuple[float, float] | None) -> np.ndarray:
    """Капли или потрескивания: короткие затухающие звуки по кругу."""
    out = np.zeros(size)
    for _ in range(count):
        n = int(rng.uniform(*length) * RATE)
        t = np.arange(n) / RATE
        body = np.sin(2 * np.pi * rng.uniform(*tone) * t) if tone else rng.standard_normal(n)
        body = body * np.exp(-t * 6.0 * RATE / n) * rng.pareto(2.5) * power
        body[: min(n, 24)] *= np.linspace(0, 1, min(n, 24))
        np.add.at(out, (rng.integers(size) + np.arange(n)) % size, body)
    return out


def render(kind: str, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    size = RATE * SECONDS
    t = np.arange(size) / size * 2 * np.pi  # полный круг: края совпадают
    if kind == "rain":
        wave = _shaped(rng, size, lambda f: f ** -0.35 * (f > 250) * np.exp(-f / 9000))
        wave = wave * (1 + 0.12 * np.sin(3 * t)) + _grains(rng, size, 1500, (0.006, 0.02), 0.9, (1500, 5200))
    elif kind == "sea":
        swell = (0.5 + 0.5 * np.sin(3 * t)) ** 2
        foam = (0.5 + 0.5 * np.sin(3 * t - 0.7)) ** 4
        wave = _shaped(rng, size, lambda f: 1.0 / f) * (0.35 + 0.9 * swell)
        wave = wave + 0.55 * foam * _shaped(rng, size, lambda f: f ** -0.4 * (f > 500) * np.exp(-f / 6000))
    elif kind == "fire":
        wave = 0.7 * _shaped(rng, size, lambda f: f ** -0.9 * (f > 60) * np.exp(-f / 1500))
        wave = wave + _grains(rng, size, 260, (0.004, 0.03), 1.6, None)
    else:
        wave = _shaped(rng, size, lambda f: f ** -0.75 * (f > 40) * np.exp(-f / 7000))
    wave = np.tanh(wave / (np.sqrt(np.mean(wave * wave)) * 3.2))
    return (wave / np.max(np.abs(wave)) * 0.8).astype(np.float32)


class Ambient:
    def __init__(self, speaking: Callable[[], bool] = lambda: False, open_stream: Callable | None = None) -> None:
        self.speaking = speaking
        self._open = open_stream or self._default_stream
        self._lock = threading.Lock()
        self._stream = None
        self._loop: np.ndarray | None = None
        self._at = 0
        self._level = 0.0
        self.kind = ""
        self.volume = 0.3

    @staticmethod
    def _default_stream(callback):
        import sounddevice as sd

        from .out import default_output

        return sd.OutputStream(samplerate=RATE, channels=1, dtype="float32", device=default_output(), callback=callback)

    def _callback(self, out: np.ndarray, frames: int, _time, _status) -> None:
        loop = self._loop
        if loop is None:
            out[:] = 0
            return
        target = self.volume * (0.35 if self.speaking() else 1.0) if self.kind else 0.0
        # Плавная громкость: полный переход примерно за полсекунды.
        step = frames / RATE * 0.8
        level = max(self._level - step, min(self._level + step, target))
        index = (self._at + np.arange(frames)) % loop.size
        out[:, 0] = loop[index] * np.linspace(self._level, level, frames, dtype=np.float32)
        self._at, self._level = int((self._at + frames) % loop.size), level

    def play(self, kind: str) -> None:
        wave = render(kind)
        with self._lock:
            self._loop, self.kind = wave, kind
            if self._stream is None:
                stream = self._open(self._callback)
                stream.start()
                self._stream = stream

    def stop(self) -> None:
        self.kind = ""  # громкость сама уйдёт в ноль

    def reopen(self) -> None:
        """Перейти на новое устройство вывода Windows."""
        with self._lock:
            old, self._stream = self._stream, None
            if old is None:
                return
            try:
                old.stop()
                old.close()
            except Exception:
                log.debug("old ambient stream", exc_info=True)
            if self.kind:
                stream = self._open(self._callback)
                stream.start()
                self._stream = stream

    def close(self) -> None:
        self.kind = ""
        self.reopen()

    def handle(self, text: str) -> str | None:
        norm = " ".join(re.findall(r"\w+", str(text or "").casefold()))
        norm = re.sub(r"^(?:мия|миа) ", "", norm)
        if self.kind and re.match(r"^(?:сделай )?(?:фон|шум|дождь|море|камин|звук фона) (?:по)?(тише|громче)$", norm):
            up = norm.endswith("громче")
            self.volume = max(0.05, min(0.9, self.volume * (1.5 if up else 0.65)))
            return "Сделала погромче." if up else "Сделала потише."
        if self.kind and re.match(rf"^(?:выключи|убери|останови|хватит) (?:фон|звуки?|{'|'.join(p for _n, p in _NAMES.values())})$", norm):
            self.stop()
            return "Выключила. Тишина тоже хороша."
        match = re.match(r"^(?:включи|поставь|сделай|хочу)(?: мне)?(?: звуки?| шум| фоном?)? ?(.+)$", norm)
        if not match:
            return None
        target = match.group(1)
        for kind, (title, pattern) in _NAMES.items():
            if re.fullmatch(rf"(?:звуки? |шум )?(?:{pattern})(?: фоном)?", target.strip()):
                try:
                    self.play(kind)
                except Exception as exc:  # noqa: BLE001
                    log.warning("ambient unavailable: %s", type(exc).__name__)
                    self.kind = ""
                    return "Не получилось включить фон: не открылось устройство звука."
                return f"Включаю {title}. Скажи «фон тише», если громко."
        return None


__all__ = ["Ambient", "render"]
