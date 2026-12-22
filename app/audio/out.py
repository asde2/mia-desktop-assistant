"""Speaker output: a single long-lived stream fed by a queue of float32 chunks.

The PortAudio callback also measures loudness, which drives the mascot's
"talking" animation in QML, so no extra analysis pass is needed.
"""
from __future__ import annotations

import logging
import queue
import threading

import numpy as np
import sounddevice as sd

log = logging.getLogger("audio.out")

SAMPLE_RATE = 24000
CHUNK = 1200  # 50 ms blocks: fine-grained enough for instant barge-in


def default_output() -> int | None:
    """Вывод, который следует за выбором Windows.

    PortAudio запоминает устройство по умолчанию при запуске, а «Переназначение
    звуковых устройств» каждый раз открывает то, что выбрано сейчас.
    """
    try:
        for index, info in enumerate(sd.query_devices()):
            name = str(info.get("name") or "").lower()
            if int(info.get("max_output_channels") or 0) > 0 and (
                "sound mapper" in name or "переназначение" in name
            ):
                return index
    except Exception:
        log.debug("cannot look up the sound mapper", exc_info=True)
    return None


class AudioOut:
    def __init__(self, device: int | str | None = None, rate: int = SAMPLE_RATE, gain: float = 1.0) -> None:
        self.rate = rate
        self.gain = max(0.0, min(2.0, float(gain)))
        self._q: queue.Queue[np.ndarray] = queue.Queue()
        self._buf = np.zeros(0, dtype=np.float32)
        self._lock = threading.Lock()
        self.energy = 0.0
        self._stream: sd.OutputStream | None = None
        self.device = device
        self._open()

    # ------------------------------------------------------------------ io
    def _open(self) -> None:
        try:
            self._stream = sd.OutputStream(
                samplerate=self.rate,
                channels=1,
                dtype="float32",
                device=self.device,
                blocksize=0,
                callback=self._callback,
            )
            self._stream.start()
            log.info("output stream %s Hz on device %s", self.rate, self._stream.device)
        except Exception:
            log.exception("cannot open output device %s, falling back to default", self.device)
            self.device = None
            self._stream = sd.OutputStream(
                samplerate=self.rate, channels=1, dtype="float32", callback=self._callback
            )
            self._stream.start()

    def reopen(self) -> None:
        """Windows переключил динамики: продолжить в новых, не теряя очередь."""
        old = self._stream
        self.device = default_output()
        self._open()
        try:
            if old is not None:
                old.stop()
                old.close()
        except Exception:
            log.debug("old output stream", exc_info=True)

    def _callback(self, outdata: np.ndarray, frames: int, time, status) -> None:
        if status:
            log.debug("output status %s", status)
        with self._lock:
            while len(self._buf) < frames:
                try:
                    chunk = self._q.get_nowait()
                except queue.Empty:
                    break
                self._buf = chunk if len(self._buf) == 0 else np.concatenate((self._buf, chunk))
            take = min(frames, len(self._buf))
            outdata[:take, 0] = self._buf[:take]
            if take < frames:
                outdata[take:, 0] = 0.0
            self._buf = self._buf[take:]

        block = outdata[:take, 0]
        level = float(np.sqrt(np.mean(block * block))) if block.size else 0.0
        # punchy, slightly compressed envelope for the animation
        target = min(1.0, level * 4.6)
        self.energy = target if target > self.energy else self.energy * 0.86

    # ------------------------------------------------------------- control
    def enqueue(self, pcm: np.ndarray) -> None:
        pcm = np.asarray(pcm, dtype=np.float32).reshape(-1)
        if self.gain != 1.0:
            pcm = np.clip(pcm * self.gain, -1.0, 1.0)
        for i in range(0, pcm.size, CHUNK):
            self._q.put(pcm[i : i + CHUNK].copy())

    def set_gain(self, gain: float) -> None:
        self.gain = max(0.0, min(2.0, float(gain)))

    def stop_all(self) -> None:
        """Drop everything queued and playing (barge-in)."""
        with self._lock:
            self._buf = np.zeros(0, dtype=np.float32)
            while True:
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    break
            self.energy = 0.0

    @property
    def playing(self) -> bool:
        with self._lock:
            return len(self._buf) > 0 or not self._q.empty()

    @property
    def pending_seconds(self) -> float:
        """Сколько ещё будет звучать то, что уже в очереди."""
        with self._lock:
            waiting = len(self._buf) + sum(len(chunk) for chunk in list(self._q.queue))
        return waiting / float(self.rate)

    def wait_idle(self, timeout: float = 30.0) -> None:
        import time

        deadline = time.time() + timeout
        while self.playing and time.time() < deadline:
            time.sleep(0.03)

    def close(self) -> None:
        try:
            if self._stream:
                self._stream.stop()
                self._stream.close()
        except Exception:
            pass
