"""Microphone capture with energy VAD and utterance segmentation.

One PortAudio input stream at 16 kHz mono.  The callback only does cheap numpy
work: it keeps a pre-roll ring, decides where speech starts/stops and hands
finished utterances to a worker thread.  ``set_enabled(False)`` closes the
stream outright, so a disabled microphone really captures nothing.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

import numpy as np
import sounddevice as sd

from .devices import resample

log = logging.getLogger("audio.in")

RATE = 16000
BLOCK = 1600            # 100 ms
PRE_ROLL = 4            # keep 400 ms before the trigger
HANGOVER_BLOCKS = 6     # silence blocks before we cut the utterance


class MicIn:
    def __init__(
        self,
        on_segment: Callable[[np.ndarray], None],
        on_level: Callable[[float], None] | None = None,
        device: int | str | None = None,
        capture_rate: int = RATE,
        threshold: float = 0.022,
        silence_ms: int = 620,
        min_speech_ms: int = 260,
        max_utterance_s: float = 20.0,
        on_partial: Callable[[np.ndarray], None] | None = None,
        on_speech_start: Callable[[], None] | None = None,
        partial_interval_blocks: int = 3,
    ) -> None:
        self.device = device
        self.capture_rate = int(capture_rate)
        self.threshold = threshold
        # Speech starts on a high threshold but continues on a lower one, so
        # short dips between words do not cut the phrase in half.
        self.release_threshold = max(0.004, threshold * 0.5)
        self.silence_blocks = max(2, silence_ms // 100)
        self.min_blocks = max(1, min_speech_ms // 100)
        self.max_blocks = int(max_utterance_s * 10)
        self.on_segment = on_segment
        self.on_level = on_level
        # Streaming STT (Мия 3.4): optional callbacks.  ``on_partial`` receives
        # growing snapshots of the current phrase (pre-roll + buf) from a
        # bounded latest-wins worker, never from the PortAudio callback itself.
        self.on_partial = on_partial
        self.on_speech_start = on_speech_start
        try:
            interval = int(partial_interval_blocks)
        except (TypeError, ValueError):
            interval = 3
        self.partial_interval_blocks = max(1, interval)
        self._partial_blocks = 0

        self._stream: sd.InputStream | None = None
        self._enabled = False
        self._paused = False
        self._lock = threading.Lock()
        self._buf: list[np.ndarray] = []
        self._pre: list[np.ndarray] = []
        self._silence = 0
        self._speaking = False
        self._noise = 0.004
        self._level = 0.0
        self.level = 0.0

        self._segments: queue.Queue[np.ndarray] = queue.Queue(maxsize=8)
        self._worker = threading.Thread(target=self._consume, daemon=True, name="stt-worker")
        self._worker.start()

        # One-slot mailbox + one daemon worker: if the partial callback/STT is
        # slower than real time, intermediate snapshots are dropped and only
        # the newest pending snapshot is processed.
        self._partial_cond = threading.Condition()
        self._partial_pending: tuple[int, tuple[np.ndarray, ...]] | None = None
        self._partial_gen = 0
        self._partial_closing = False
        self._partial_worker: threading.Thread | None = None
        self._ensure_partial_worker()

    # ----------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._stream is not None:
            return
        try:
            self._stream = sd.InputStream(
                samplerate=self.capture_rate,
                channels=1,
                dtype="int16",
                device=self.device,
                blocksize=int(self.capture_rate * 0.1),
                callback=self._callback,
            )
            self._stream.start()
            self._enabled = True
            self._ensure_partial_worker()
            log.info(
                "microphone open on %s at %d Hz (%.1f dBFS floor)",
                self._stream.device,
                self.capture_rate,
                20 * np.log10(max(1e-9, float(np.sqrt(max(1e-12, self._noise))))),
            )
        except Exception:
            log.exception("cannot open microphone (device=%s)", self.device)
            self._stream = None
            self._enabled = False

    def stop(self) -> None:
        self._enabled = False
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        except Exception:
            pass
        self._stream = None
        self._stop_partial_worker()

    def set_enabled(self, enabled: bool) -> None:
        if enabled:
            self.start()
        else:
            self.stop()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_paused(self, paused: bool) -> None:
        """Temporarily ignore input (used while the mascot is talking)."""
        with self._lock:
            self._paused = paused
            if paused:
                self._buf.clear()
                self._pre.clear()
                self._speaking = False
                self._silence = 0
                self._partial_blocks = 0
                self._cancel_partial_pending()

    # ------------------------------------------------------ partial streaming
    def _ensure_partial_worker(self) -> None:
        with self._partial_cond:
            if self._partial_worker is not None and self._partial_worker.is_alive():
                return
            self._partial_closing = False
            worker = threading.Thread(
                target=self._partial_loop, daemon=True, name="mic-partial-worker"
            )
            self._partial_worker = worker
            worker.start()

    def _stop_partial_worker(self) -> None:
        with self._partial_cond:
            self._partial_closing = True
            self._partial_gen += 1
            self._partial_pending = None
            self._partial_cond.notify_all()
            worker = self._partial_worker
        if (
            worker is not None
            and worker is not threading.current_thread()
            and worker.is_alive()
        ):
            worker.join(timeout=0.5)

    def _cancel_partial_pending(self) -> None:
        """Drop queued partial snapshots and invalidate in-flight ones."""
        with self._partial_cond:
            self._partial_gen += 1
            self._partial_pending = None

    def _reset_partial_epoch(self) -> None:
        with self._partial_cond:
            self._partial_gen += 1
            self._partial_pending = None

    def _submit_partial(self, blocks: tuple[np.ndarray, ...]) -> None:
        if not callable(self.on_partial):
            return
        # Пауза/остановка могли произойти, пока on_speech_start блокировал
        # аудио-callback: не отдаём снимок после них.
        with self._lock:
            if self._paused or not self._enabled:
                return
        with self._partial_cond:
            if self._partial_closing:
                return
            # Exactly one slot: a newer snapshot replaces any unprocessed one.
            self._partial_pending = (self._partial_gen, blocks)
            self._partial_cond.notify()

    def _partial_loop(self) -> None:
        while True:
            with self._partial_cond:
                while self._partial_pending is None and not self._partial_closing:
                    self._partial_cond.wait(timeout=0.25)
                if self._partial_closing:
                    return
                pending = self._partial_pending
                self._partial_pending = None
                if pending is None:
                    continue
                gen, blocks = pending
                if gen != self._partial_gen:
                    continue
            try:
                snapshot = np.concatenate(blocks).astype(np.float32) if blocks else None
            except Exception:
                log.exception("cannot assemble partial snapshot")
                continue
            if snapshot is None or snapshot.size == 0:
                continue
            with self._partial_cond:
                # A newer phrase/pause/stop makes this snapshot stale.  A newer
                # pending snapshot is fine: this one was already taken, and the
                # loop will immediately process the latest pending afterwards.
                if self._partial_closing or gen != self._partial_gen:
                    continue
            callback = self.on_partial
            if not callable(callback):
                continue
            try:
                callback(snapshot)
            except Exception:
                log.exception("partial handler crashed")

    def _notify_speech_start(self) -> None:
        callback = self.on_speech_start
        if callable(callback):
            try:
                callback()
            except Exception:
                log.exception("speech start handler crashed")

    # ------------------------------------------------------------ callback
    def _callback(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        if status:
            log.debug("mic status %s", status)
        frame = indata[:, 0].copy()
        if frame.dtype == np.int16:
            frame = frame.astype(np.float32) / 32768.0
        if self.capture_rate != RATE:
            frame = resample(frame, self.capture_rate, RATE)
        rms = float(np.sqrt(np.mean(frame * frame))) if frame.size else 0.0
        # smooth level for the UI meter
        self._level = max(rms, self._level * 0.82)
        self.level = min(1.0, self._level * 6.0)
        if self.on_level:
            self.on_level(self.level)

        speech_started = False
        partial_blocks_snapshot: tuple[np.ndarray, ...] | None = None
        with self._lock:
            if self._paused or not self._enabled:
                return
            if not self._speaking:
                self._pre.append(frame)
                if len(self._pre) > PRE_ROLL:
                    self._pre.pop(0)
                speech = rms > max(self.threshold, self._noise * 2.0)
                self._noise = 0.97 * self._noise + 0.03 * rms
                if speech:
                    self._speaking = True
                    self._buf = list(self._pre)
                    self._silence = 0
                    self._partial_blocks = 1
                    speech_started = True
                    if (
                        callable(self.on_partial)
                        and self.partial_interval_blocks == 1
                    ):
                        partial_blocks_snapshot = tuple(self._buf)
            else:
                self._buf.append(frame)
                voiced = rms > max(self.release_threshold, self._noise * 1.3)
                if voiced:
                    self._silence = 0
                    if callable(self.on_partial):
                        self._partial_blocks += 1
                        if self._partial_blocks % self.partial_interval_blocks == 0:
                            partial_blocks_snapshot = tuple(self._buf)
                else:
                    self._silence += 1
                too_long = len(self._buf) >= self.max_blocks
                if self._silence >= self.silence_blocks or too_long:
                    self._finish()
                    partial_blocks_snapshot = None
        if speech_started:
            # New phrase epoch: drop stale partials before announcing the start
            # and before the first snapshot of the new phrase is submitted.
            self._reset_partial_epoch()
            self._notify_speech_start()
        if partial_blocks_snapshot is not None:
            self._submit_partial(partial_blocks_snapshot)

    def _finish(self) -> None:
        blocks = self._buf
        self._buf = []
        self._speaking = False
        self._silence = 0
        self._partial_blocks = 0
        self._pre.clear()
        self._cancel_partial_pending()
        if len(blocks) < self.min_blocks:
            return
        audio = np.concatenate(blocks).astype(np.float32)
        try:
            self._segments.put_nowait(audio)
        except queue.Full:
            log.warning("segment queue full, dropping utterance")

    def _consume(self) -> None:
        while True:
            audio = self._segments.get()
            if audio is None:
                break
            try:
                self.on_segment(audio)
            except Exception:
                log.exception("segment handler crashed")

    def close(self) -> None:
        self.stop()
        self._segments.put(None) if not self._segments.full() else None
