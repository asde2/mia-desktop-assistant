"""Клиент процесса Silero: живой русский голос без интернета."""
from __future__ import annotations

import importlib.util
import json
import logging
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from ..config import ROOT

log = logging.getLogger("silero")

MODEL_PATH = ROOT / "assets" / "models" / "silero" / "v5_6_ru.pt"
WORKER = Path(__file__).with_name("silero_worker.py")
SPEAKERS = ("kseniya", "baya", "xenia")
SPEAKER_LABELS = {"xenia": "Ксения", "baya": "Бая", "kseniya": "Ксюша"}
RATE = 24000
START_TIMEOUT = 60.0
SAY_TIMEOUT = 25.0
RETRY_AFTER = 300.0


def installed(model_path: Path | None = None) -> bool:
    try:
        return Path(model_path or MODEL_PATH).is_file() and importlib.util.find_spec("torch") is not None
    except (ImportError, ValueError):
        return False


def _python() -> str:
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console) if exe.name.lower() == "pythonw.exe" and console.exists() else str(exe)


class SileroVoice:
    def __init__(self, model_path: Path | None = None, command: list[str] | None = None) -> None:
        self.model_path = Path(model_path or MODEL_PATH)
        self._command = command
        self._proc: subprocess.Popen | None = None
        self._replies: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._blocked_until = 0.0

    @property
    def ready(self) -> bool:
        return time.monotonic() >= self._blocked_until and (
            self._command is not None or installed(self.model_path)
        )

    def _reader(self, proc: subprocess.Popen, replies: queue.Queue) -> None:
        try:
            while True:
                line = proc.stdout.readline()
                if not line:
                    break
                header = json.loads(line)
                body = proc.stdout.read(int(header.get("bytes") or 0))
                replies.put((header, body))
        except Exception:
            log.debug("silero reader stopped", exc_info=True)
        replies.put(({"ok": False, "dead": True, "error": "процесс голоса завершился"}, b""))

    @property
    def accent_ready(self) -> bool:
        """Установлен ли пакет ударений, без которого звуки не меняются."""
        return self._command is not None or importlib.util.find_spec("silero_stress") is not None

    def _start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        started = time.monotonic()
        command = self._command or [_python(), str(WORKER), str(self.model_path), "4"]
        self._proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._replies = queue.Queue()
        threading.Thread(target=self._reader, args=(self._proc, self._replies),
                         daemon=True, name="silero-reader").start()
        header, _ = self._replies.get(timeout=START_TIMEOUT)
        if not header.get("ok"):
            raise RuntimeError(header.get("error") or "Silero не запустился")
        log.info("silero ready in %.1fs (accent=%s)", time.monotonic() - started, header.get("accent"))

    def say(self, text: str, speaker: str, accent: int = 0) -> np.ndarray:
        """PCM 24 кГц; при любой беде пустой массив, и звучит запасной голос."""
        with self._lock:
            if not self.ready:
                return np.zeros(0, dtype=np.float32)
            try:
                self._start()
                job = {"text": text, "speaker": speaker, "rate": RATE, "accent": int(accent)}
                self._proc.stdin.write(json.dumps(job).encode("ascii") + b"\n")
                self._proc.stdin.flush()
                header, body = self._replies.get(timeout=SAY_TIMEOUT)
                if header.get("dead"):
                    raise RuntimeError(header["error"])
                if not header.get("ok"):
                    # Не понравилась одна фраза: процесс жив, следующую скажет он же.
                    log.warning("silero skipped a phrase: %s", header.get("error"))
                    return np.zeros(0, dtype=np.float32)
                return np.frombuffer(body, dtype="<f4").astype(np.float32)
            except Exception as exc:  # noqa: BLE001
                log.warning("silero unavailable, using a backup voice: %s: %s",
                            type(exc).__name__, exc)
                self._blocked_until = time.monotonic() + RETRY_AFTER
                self._kill()
                return np.zeros(0, dtype=np.float32)

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            log.debug("cannot stop silero", exc_info=True)

    def close(self) -> None:
        with self._lock:
            self._kill()


__all__ = ["MODEL_PATH", "SPEAKERS", "SPEAKER_LABELS", "SileroVoice", "installed"]
