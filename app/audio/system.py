"""System audio (WASAPI loopback): the mascot hears what the computer plays.

``soundcard`` exposes a loopback "microphone" for every speaker, which lets us
record music, videos, games and voice calls *without* touching the microphone.
A short ring buffer is kept in memory; the ``listen_system`` agent tool pulls the
last few seconds and runs them through the same faster-whisper model as speech.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Callable

import numpy as np

log = logging.getLogger("audio.system")

RATE = 16000
BLOCK = 1600  # 100 ms blocks
SILENCE_RMS = 0.0008


class SystemAudio:
    """Continuous loopback capture into a bounded ring buffer."""

    def __init__(self, seconds: float = 12.0) -> None:
        self.seconds = max(2.0, min(60.0, float(seconds or 12.0)))
        self._blocks: deque[np.ndarray] = deque(maxlen=int(self.seconds * RATE / BLOCK) + 8)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._recorder = None
        self._first_device: str | None = None
        self.available = False
        self.last_error = ""
        self.device_name = ""
        # Вызывается, когда пользователь выбрал другие динамики или наушники.
        self.on_output_change: Callable[[], None] | None = None

    # ------------------------------------------------------------------ io
    def start(self) -> bool:
        """Open the loopback stream in its own thread; returns True when live."""
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        self.last_error = ""
        self._thread = threading.Thread(target=self._worker, daemon=True, name="sys-audio")
        self._thread.start()
        # give the worker a moment to open the device
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not (self.available or self.last_error):
            time.sleep(0.05)
        return self.available

    def _worker(self) -> None:
        """Own the recorder in this thread: COM (WASAPI) objects are apartment-bound."""
        try:
            import ctypes

            import soundcard as sc
            # Importing soundcard initialises COM for the *current* thread on
            # first import; make sure this worker thread has it as well (the
            # recorder must be created and used in the same apartment).
            try:
                ctypes.windll.ole32.CoInitializeEx(None, 0)  # S_FALSE is fine
            except Exception:  # noqa: BLE001
                pass

            delay = 1.0
            while not self._stop.is_set():
                try:
                    self._capture(sc)
                    delay = 1.0
                except Exception as exc:  # noqa: BLE001
                    # Наушники выдернули или драйвер перезапустился: ждём и пробуем снова.
                    self.last_error = f"{type(exc).__name__}: {exc}"
                    log.warning("system audio lost (%s), retry in %.0fs", self.last_error, delay)
                    self.available = False
                    self._stop.wait(delay)
                    delay = min(60.0, delay * 2)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.warning("system audio unavailable: %s", self.last_error)
        finally:
            self.available = False

    def _capture(self, sc) -> None:
        """Писать звук текущих динамиков, пока Windows не выберет другие."""
        speaker = sc.default_speaker()
        current = str(speaker.id)
        if self._first_device is None:
            self._first_device = current
        elif current != self._first_device:
            self._first_device = current
            log.info("output device changed to %r", str(speaker.name))
            if self.on_output_change is not None:
                try:
                    self.on_output_change()
                except Exception:
                    log.exception("cannot follow the new output device")
        self.device_name = str(speaker.name)
        mic = sc.get_microphone(id=current, include_loopback=True)
        with mic.recorder(samplerate=RATE, channels=1) as recorder:
            self.available, self.last_error = True, ""
            log.info("system audio loopback started on %r", self.device_name)
            checked = time.monotonic()
            while not self._stop.is_set():
                data = recorder.record(numframes=BLOCK)
                mono = np.asarray(data, dtype=np.float32).reshape(-1)
                if mono.size:
                    with self._lock:
                        self._blocks.append(mono.copy())
                if time.monotonic() - checked > 2.0:
                    checked = time.monotonic()
                    if str(sc.default_speaker().id) != current:
                        break

    def recent(self, seconds: float | None = None) -> np.ndarray:
        """Return the last ``seconds`` of captured audio (16 kHz mono float32)."""
        seconds = float(seconds or self.seconds)
        want = max(1, int(seconds * RATE / BLOCK))
        with self._lock:
            blocks = list(self._blocks)[-want:]
        return np.concatenate(blocks) if blocks else np.zeros(0, dtype=np.float32)

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self.available = False


class SystemAudioHub:
    """Module-level glue so agent tools can reach the pipeline's recorder."""

    instance: SystemAudio | None = None
    transcriber: Callable[[np.ndarray], str] | None = None

    @classmethod
    def listen(cls, seconds: float = 6.0) -> str:
        """Transcribe the last ``seconds`` of system audio (user-facing text)."""
        audio = cls.instance
        if audio is None or not audio.available:
            reason = audio.last_error if audio is not None else "не запущен"
            return f"системный звук сейчас не записываю ({reason})"
        pcm = audio.recent(seconds)
        minimal = int(RATE * 1.0)
        if pcm.size < minimal:
            return "ещё не накопила звук — подожди пару секунд и спроси снова"
        rms = float(np.sqrt(np.mean(pcm * pcm))) if pcm.size else 0.0
        log.info("system audio: %.1fs, rms %.4f", pcm.size / RATE, rms)
        if rms < SILENCE_RMS:
            return "в системе тихо: сейчас ничего не звучит или звук идёт в другое устройство"
        if cls.transcriber is None:
            return "распознавание речи недоступно"
        try:
            text = cls.transcriber(pcm).strip()
        except Exception as exc:  # noqa: BLE001
            log.exception("system audio transcription failed")
            return f"не смогла распознать звук: {exc}"
        if not text:
            return "звук есть, но речь не разобрала — возможно, это музыка без слов"
        return text
