"""Клиент иностранных голосов: английский, немецкий, японский, корейский и китайский."""
from __future__ import annotations

import importlib.util
import json
import logging
import queue
import threading
import time
from pathlib import Path

import numpy as np

from ..config import ROOT
from .silero import RETRY_AFTER, SileroVoice, _python

log = logging.getLogger("foreign")

SUPERTONIC_DIR = ROOT / "assets" / "models" / "supertonic3"
CHINESE_MODEL = ROOT / "assets" / "models" / "piper" / "zh_CN-huayan-medium.onnx"
WORKER = Path(__file__).with_name("foreign_worker.py")
SUPERTONIC_FILES = ("onnx/tts.json", "onnx/unicode_indexer.json", "onnx/duration_predictor.onnx",
                    "onnx/text_encoder.onnx", "onnx/vector_estimator.onnx", "onnx/vocoder.onnx",
                    "voice_styles/F2.json")
SAY_TIMEOUT = 60.0  # первая фраза ждёт загрузку модели


def _has(package: str) -> bool:
    try:
        return importlib.util.find_spec(package) is not None
    except (ImportError, ValueError):
        return False


class ForeignVoice(SileroVoice):
    """Тот же дочерний процесс и та же защита от сбоев, что у Silero."""

    def __init__(self, supertonic_dir: Path | None = None, chinese_model: Path | None = None,
                 command: list[str] | None = None, languages: tuple[str, ...] | None = None) -> None:
        self.supertonic_dir = Path(supertonic_dir or SUPERTONIC_DIR)
        self.chinese_model = Path(chinese_model or CHINESE_MODEL)
        self._fixed = languages
        self._checked: tuple[float, tuple[str, ...]] = (-1e9, ())
        super().__init__(self.chinese_model, command or [
            _python(), str(WORKER), str(self.supertonic_dir), str(self.chinese_model)])

    def languages(self) -> tuple[str, ...]:
        """Для каких языков голос установлен и сейчас исправен."""
        if time.monotonic() < self._blocked_until:
            return ()
        if self._fixed is not None:
            return self._fixed
        when, found = self._checked
        if time.monotonic() - when > 20.0:
            found = ()
            if all((self.supertonic_dir / name).is_file() for name in SUPERTONIC_FILES) and _has("supertonic"):
                found += ("en", "de", "ja", "ko")
            if self.chinese_model.is_file() and Path(f"{self.chinese_model}.json").is_file() and _has("piper"):
                found += ("zh",)
            self._checked = (time.monotonic(), found)
        return found

    def warm(self, lang: str) -> None:
        """Загрузить модель заранее, чтобы первая фраза не задерживалась."""
        threading.Thread(target=self._job, args=({"text": "", "lang": lang},),
                         daemon=True, name="foreign-warmup").start()

    def speak(self, text: str, lang: str, voice: str, speed: float = 1.0) -> tuple[np.ndarray, int]:
        """(PCM, частота); при любой беде пустой массив."""
        return self._job({"text": text, "lang": lang, "voice": voice, "speed": round(float(speed), 3)})

    def _job(self, job: dict) -> tuple[np.ndarray, int]:
        empty = np.zeros(0, dtype=np.float32)
        with self._lock:
            if time.monotonic() < self._blocked_until:
                return empty, 0
            try:
                self._start()
                self._proc.stdin.write(json.dumps(job).encode("ascii") + b"\n")
                self._proc.stdin.flush()
                header, body = self._replies.get(timeout=SAY_TIMEOUT)
                if header.get("dead"):
                    raise RuntimeError(header["error"])
                if not header.get("ok"):
                    log.warning("foreign voice skipped a phrase (%s): %s", job["lang"], header.get("error"))
                    return empty, 0
                return np.frombuffer(body, dtype="<f4").astype(np.float32), int(header.get("rate") or 0)
            except Exception as exc:  # noqa: BLE001
                reason = "нет ответа" if isinstance(exc, queue.Empty) else exc
                log.warning("foreign voice unavailable: %s: %s", type(exc).__name__, reason)
                self._blocked_until = time.monotonic() + RETRY_AFTER
                self._kill()
                return empty, 0


__all__ = ["ForeignVoice", "SUPERTONIC_DIR", "CHINESE_MODEL", "SUPERTONIC_FILES"]
