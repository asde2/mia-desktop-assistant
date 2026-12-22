"""Мия 3.4: потоковое распознавание речи — MicIn partial, STT fast-mode,
local agreement/StreamingTranscriber и интеграция Pipeline. Без железа/сети."""
from __future__ import annotations

import inspect
import json
import logging
import queue
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app import config as cfgmod
from app import pipeline as pmod
from app.audio.mic import BLOCK, MicIn
from app.config import Config
from app.pipeline import Pipeline
from app.ui_state import UiState
from app.voice import stt as stt_mod
from app.voice.stt import STT
from app.voice.streaming import (
    PartialTranscript,
    StreamingTranscriber,
    local_agreement,
    normalize_hypothesis,
    normalize_text,
    normalize_tokens,
)


def _wait_for(predicate, timeout: float = 2.0, interval: float = 0.005) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


LOUD = np.full((BLOCK, 1), 0.2, dtype=np.float32)
QUIET = np.zeros((BLOCK, 1), dtype=np.float32)


# ===========================================================================
# 1. MicIn: partial snapshots, on_speech_start, pause/stop/close, slow cb
# ===========================================================================
def test_mic_new_kwargs_are_optional_and_old_call_still_works() -> None:
    sig = inspect.signature(MicIn.__init__)
    assert sig.parameters["on_partial"].default is None
    assert sig.parameters["on_speech_start"].default is None
    assert sig.parameters["partial_interval_blocks"].default == 3
    old = [p for p in sig.parameters if p not in ("self", "on_partial", "on_speech_start", "partial_interval_blocks")]
    assert old == [
        "on_segment", "on_level", "device", "capture_rate", "threshold",
        "silence_ms", "min_speech_ms", "max_utterance_s",
    ]
    mic = MicIn(lambda audio: None, None, None, 16000, 0.022, 620, 260, 20.0)
    try:
        assert mic.on_partial is None and mic.on_speech_start is None
        assert mic.partial_interval_blocks == 3
        assert mic._partial_worker is not None and mic._partial_worker.daemon
    finally:
        mic.close()
    assert _wait_for(lambda: not mic._partial_worker.is_alive(), timeout=1.0)


def test_mic_partial_snapshots_grow_during_speech_and_include_preroll() -> None:
    partials: list[np.ndarray] = []
    segments: list[np.ndarray] = []
    mic = MicIn(on_segment=segments.append, on_partial=partials.append, partial_interval_blocks=2)
    mic._enabled = True
    try:
        for _ in range(2):
            mic._callback(QUIET, BLOCK, None, None)
        for _ in range(2):
            mic._callback(LOUD, BLOCK, None, None)
        assert _wait_for(lambda: len(partials) == 1, 1.0)
        first = partials[0]
        assert isinstance(first, np.ndarray) and first.ndim == 1
        assert first.dtype == np.float32
        assert first.size == 4 * BLOCK  # 2 pre-roll + 2 speech blocks
        assert np.all(first[2 * BLOCK :] > 0.1)

        for _ in range(2):
            mic._callback(LOUD, BLOCK, None, None)
        assert _wait_for(lambda: len(partials) == 2, 1.0)
        assert partials[1].dtype == np.float32
        assert partials[1].size == 6 * BLOCK
        assert partials[1].size > first.size
        assert np.array_equal(partials[1][: first.size], first)

        # Конец фразы: полный сегмент по-прежнему уходит в on_segment.
        for _ in range(10):
            mic._callback(QUIET, BLOCK, None, None)
        assert _wait_for(lambda: bool(segments), 1.0)
        assert segments[0].size >= 4 * BLOCK
        time.sleep(0.03)
        assert len(partials) == 2, "на паузе/после конца фразы partial не эмитятся"
    finally:
        mic.close()


def test_mic_speech_start_once_per_phrase_and_no_partial_on_silence() -> None:
    starts: list[int] = []
    partials: list[np.ndarray] = []
    mic = MicIn(
        on_segment=lambda audio: None,
        on_partial=partials.append,
        on_speech_start=lambda: starts.append(1),
        partial_interval_blocks=2,
    )
    mic._enabled = True
    try:
        for _ in range(12):
            mic._callback(QUIET, BLOCK, None, None)
        time.sleep(0.05)
        assert starts == [] and partials == []
        for _ in range(2):
            mic._callback(LOUD, BLOCK, None, None)
        assert starts == [1], "on_speech_start вызывается один раз на фразу, не на блок"
        assert _wait_for(lambda: len(partials) == 1, 1.0)
        for _ in range(2):
            mic._callback(LOUD, BLOCK, None, None)
        assert _wait_for(lambda: len(partials) == 2, 1.0)
        assert partials[0].size == 5 * BLOCK and partials[1].size == 7 * BLOCK
        for _ in range(10):
            mic._callback(QUIET, BLOCK, None, None)
        assert _wait_for(lambda: mic._speaking is False, 1.0)
        time.sleep(0.04)
        assert starts == [1] and len(partials) == 2
        for _ in range(10):
            mic._callback(QUIET, BLOCK, None, None)
        time.sleep(0.03)
        assert starts == [1] and len(partials) == 2
        # Новая фраза — новый on_speech_start.
        for _ in range(2):
            mic._callback(LOUD, BLOCK, None, None)
        assert starts == [1, 1]
        assert _wait_for(lambda: len(partials) >= 3, 1.0)
    finally:
        mic.close()


def test_mic_set_paused_and_stop_suppress_partials() -> None:
    starts: list[int] = []
    partials: list[np.ndarray] = []
    mic = MicIn(
        on_segment=lambda audio: None,
        on_partial=partials.append,
        on_speech_start=lambda: starts.append(1),
        partial_interval_blocks=1,
    )
    mic._enabled = True
    try:
        mic._callback(LOUD, BLOCK, None, None)
        assert _wait_for(lambda: len(partials) == 1, 1.0)
        mic._callback(LOUD, BLOCK, None, None)
        assert _wait_for(lambda: len(partials) == 2, 1.0)
        assert starts == [1]
        mic.set_paused(True)
        base_starts, base_partials = len(starts), len(partials)
        for _ in range(6):
            mic._callback(LOUD, BLOCK, None, None)
        time.sleep(0.05)
        assert len(starts) == base_starts and len(partials) <= base_partials + 1
        assert mic._partial_pending is None
        mic.set_paused(False)
        mic._callback(LOUD, BLOCK, None, None)
        assert _wait_for(lambda: starts == [1, 1], 1.0)
        assert _wait_for(lambda: len(partials) > base_partials, 1.0)
        mic.stop()
        assert mic._enabled is False
        assert _wait_for(lambda: not mic._partial_worker.is_alive(), timeout=1.0)
        stopped_count = len(partials)
        for _ in range(4):
            mic._callback(LOUD, BLOCK, None, None)
        time.sleep(0.04)
        assert len(partials) == stopped_count
        assert len(starts) == 2
    finally:
        mic.close()
    assert not mic._partial_worker.is_alive()


def test_mic_slow_partial_callback_never_blocks_audio_callback() -> None:
    gate = threading.Event()
    entered = threading.Event()
    received: list[np.ndarray] = []
    blocked_once = [False]

    def slow_callback(snapshot: np.ndarray) -> None:
        if not blocked_once[0]:
            blocked_once[0] = True
            entered.set()
            assert gate.wait(timeout=2.0)
        received.append(snapshot)

    mic = MicIn(on_segment=lambda audio: None, on_partial=slow_callback, partial_interval_blocks=1)
    mic._enabled = True
    try:
        mic._callback(LOUD, BLOCK, None, None)
        assert entered.wait(timeout=1.0), "частичный колбэк не стартовал в фоне"
        started = time.perf_counter()
        for _ in range(11):
            mic._callback(LOUD, BLOCK, None, None)
        elapsed = time.perf_counter() - started
        assert elapsed < 0.35, f"аудио-callback заблокирован медленным on_partial: {elapsed:.2f}s"
        assert not received, "колбэк всё ещё ждёт release"
        gate.set()
        assert _wait_for(lambda: len(received) >= 2, 1.0)
        # Первый снимок (1 блок) и самый свежий (12 блоков); промежуточные latest-wins выброшены.
        sizes = [item.size for item in received]
        assert sizes[0] == BLOCK
        assert sizes[-1] == 12 * BLOCK
        assert sizes == sorted(sizes)
        assert len(received) <= 3
        assert all(item.dtype == np.float32 for item in received)
    finally:
        gate.set()
        mic.close()


def test_mic_close_is_idempotent_and_stops_partial_worker() -> None:
    partials: list[np.ndarray] = []
    mic = MicIn(on_segment=lambda audio: None, on_partial=partials.append, partial_interval_blocks=1)
    mic._enabled = True
    mic._callback(LOUD, BLOCK, None, None)
    assert _wait_for(lambda: len(partials) == 1, 1.0)
    worker = mic._partial_worker
    assert worker is not None and worker.daemon and worker.is_alive()
    mic.close()
    mic.close()
    assert _wait_for(lambda: not worker.is_alive(), timeout=1.0)
    mic._enabled = True
    mic._callback(LOUD, BLOCK, None, None)
    time.sleep(0.03)
    assert len(partials) == 1


# ===========================================================================
# 2. STT: partial fast mode, thresholds, logging, serialization lock
# ===========================================================================
class _FakeWhisper:
    def __init__(self) -> None:
        self.calls: list[tuple[np.ndarray, dict]] = []

    def transcribe(self, audio, **kwargs):
        self.calls.append((np.array(audio), dict(kwargs)))
        return [SimpleNamespace(text=" Привет "), SimpleNamespace(text="мир ")], SimpleNamespace()


def test_stt_partial_fast_mode_and_final_default_params(caplog) -> None:
    stt = STT()
    model = _FakeWhisper()
    stt._model = model
    audio = np.full(16000, 0.1, dtype=np.float32)

    with caplog.at_level(logging.INFO, logger="stt"):
        final = stt.transcribe(audio)
    assert final == "Привет мир"
    final_kwargs = model.calls[-1][1]
    assert final_kwargs["beam_size"] == 2
    assert final_kwargs["language"] == "ru"
    assert final_kwargs["without_timestamps"] is True
    assert final_kwargs["initial_prompt"] == stt_mod.INITIAL_PROMPT
    assert final_kwargs["best_of"] == 1
    assert final_kwargs["temperature"] == 0.0
    assert final_kwargs["condition_on_previous_text"] is False
    assert final_kwargs["vad_filter"] is False
    final_log = [r.getMessage() for r in caplog.records]
    assert any(msg.startswith("stt ") for msg in final_log)
    assert not any("stt partial" in msg for msg in final_log)

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="stt"):
        partial = stt.transcribe(audio, partial=True)
    assert partial == "Привет мир"
    partial_kwargs = model.calls[-1][1]
    assert partial_kwargs["beam_size"] == 1
    assert partial_kwargs["without_timestamps"] is True
    assert partial_kwargs["language"] == final_kwargs["language"]
    assert partial_kwargs["initial_prompt"] == final_kwargs["initial_prompt"]
    for key in ("best_of", "temperature", "condition_on_previous_text", "vad_filter"):
        assert partial_kwargs[key] == final_kwargs[key]
    assert any("stt partial" in r.getMessage() for r in caplog.records)

    alias = stt.transcribe_partial(audio)
    assert alias == "Привет мир"
    assert model.calls[-1][1]["beam_size"] == 1


def test_stt_partial_softer_thresholds_and_short_audio_safe() -> None:
    stt = STT()
    model = _FakeWhisper()
    stt._model = model
    assert stt.transcribe(np.zeros(0, dtype=np.float32)) == ""
    assert stt.transcribe(np.zeros(0, dtype=np.float32), partial=True) == ""
    assert model.calls == []

    short = np.full(800, 0.2, dtype=np.float32)  # 50 ms: меньше финальных 100 ms
    assert stt.transcribe(short) == ""
    assert len(model.calls) == 0
    assert stt.transcribe(short, partial=True) == "Привет мир"
    assert len(model.calls) == 1

    tiny = np.full(100, 0.2, dtype=np.float32)
    before = len(model.calls)
    assert stt.transcribe(tiny, partial=True) == ""
    assert len(model.calls) == before

    low = np.full(1600, 0.01, dtype=np.float32)
    assert stt.transcribe(low) == ""
    before = len(model.calls)
    assert stt.transcribe(low, partial=True) == "Привет мир"
    assert len(model.calls) == before + 1

    very_low = np.full(1600, 0.001, dtype=np.float32)
    before = len(model.calls)
    assert stt.transcribe(very_low, partial=True) == ""
    assert len(model.calls) == before


def test_stt_inference_lock_serializes_partial_and_final() -> None:
    class SerialModel:
        def __init__(self) -> None:
            self.active = 0
            self.max_active = 0
            self.order: list[str] = []
            self.lock = threading.Lock()

        def transcribe(self, audio, **kwargs):
            kind = "partial" if kwargs.get("beam_size") == 1 else "final"

            def generator():
                with self.lock:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                    self.order.append(kind)
                try:
                    time.sleep(0.08)
                    yield SimpleNamespace(text=kind)
                finally:
                    with self.lock:
                        self.active -= 1

            return generator(), SimpleNamespace()

    stt = STT()
    model = SerialModel()
    stt._model = model
    audio = np.full(16000, 0.1, dtype=np.float32)
    barrier = threading.Barrier(2)
    results: dict[str, str] = {}

    def run(name: str, partial: bool) -> None:
        barrier.wait(timeout=2.0)
        results[name] = stt.transcribe(audio, partial=partial)

    threads = [
        threading.Thread(target=run, args=("partial", True)),
        threading.Thread(target=run, args=("final", False)),
    ]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=3.0)
        assert not th.is_alive()
    assert results == {"partial": "partial", "final": "final"}
    assert model.max_active == 1, "частичная и финальная транскрибация не должны идти одновременно"
    assert sorted(model.order) == ["final", "partial"]


# ===========================================================================
# 3. app.voice.streaming: normalization, local agreement, partial transcript
# ===========================================================================
def test_normalization_and_local_agreement_helpers() -> None:
    assert normalize_tokens("  Привет,   МИР! Ёжик-ёж  ") == ["привет", "мир", "ежик-еж"]
    assert normalize_hypothesis("  ЁЛКА,   дом!  ") == "елка дом"
    assert normalize_text("Привет...   мир!") == "привет мир"
    assert local_agreement("Привет, мир!", "привет мир как дела") == "привет мир"
    assert local_agreement("", "Привет") == ""
    assert local_agreement("привет", "") == ""
    assert local_agreement("раз два", "два раз") == ""


def test_partial_transcript_local_agreement_sequence_and_reset() -> None:
    p = PartialTranscript()
    assert p.text == "" and p.committed == "" and p.tentative == ""
    assert p.update("Привет") == "Привет"
    assert p.committed == "" and p.tentative == "Привет"
    out2 = p.update("Привет, как дела?")
    assert p.committed == "Привет,"
    assert p.tentative == "как дела?"
    assert out2 == "Привет, как дела?"
    out3 = p.update("привет как у тебя дела")
    assert p.committed == "Привет, как"
    assert p.tentative == "у тебя дела"
    assert "у тебя дела" in out3
    out4 = p.update("привет как дела")
    assert p.committed == "Привет, как"
    assert p.tentative == "дела"
    assert "у тебя" not in out4
    out5 = p.update("привет как дела в школе")
    assert "как дела" in p.committed
    assert p.tentative == "в школе" and "школе" in out5
    p.reset()
    assert p.text == "" and p.committed == "" and p.tentative == ""
    assert p.update("Новая фраза") == "Новая фраза"
    assert p.committed == "" and p.tentative == "Новая фраза"


def test_partial_transcript_empty_punctuation_rollback_and_permutation() -> None:
    p = PartialTranscript()
    first = p.update("Раз два три")
    assert first == "Раз два три" and p.committed == ""
    assert p.update("") == first
    assert p.update("   ... !!! ") == first
    assert p.update("РАЗ, ДВА!") == "РАЗ, ДВА!"
    assert p.committed == "РАЗ, ДВА!"
    assert normalize_hypothesis(p.committed) == "раз два"

    # Перестановка/пересмотр уже зафиксированного префикса: без мусора и склейки.
    p2 = PartialTranscript()
    p2.update("раз два три")
    assert p2.update("раз два три четыре") == "раз два три четыре"
    assert p2.committed == "раз два три"
    out = p2.update("два раз три четыре")
    assert p2.committed == ""
    assert out == "два раз три четыре"
    assert p2.text == "два раз три четыре"

    p3 = PartialTranscript()
    p3.update("Сегодня хорошая погода")
    p3.update("Сегодня хорошая погода в Москве")
    assert "Москве" in p3.tentative
    p3.update("Сегодня хорошая погода в Москве и области")
    assert "Москве" in p3.committed
    out3 = p3.update("Сегодня хорошая погода в Питере")
    assert "Москве" not in out3 and "Питере" in out3
    assert out3 == "Сегодня хорошая погода в Питере"
    assert "Москве" not in p3.committed
    # Более короткая гипотеза не ломает committed и текст.
    out4 = p3.update("сегодня хорошая")
    assert normalize_hypothesis(out4) == "сегодня хорошая"
    assert normalize_hypothesis(p3.committed) == "сегодня хорошая"


# ===========================================================================
# 4. StreamingTranscriber: latest-wins, adapters, errors, epochs, close
# ===========================================================================
class _BlockingSTT:
    """Каждый вызов ждёт свой gate; entered/gates позволяют управлять порядком."""

    def __init__(self) -> None:
        self.calls: list[int] = []
        self.entered: queue.Queue[int] = queue.Queue()
        self.gates: queue.Queue[queue.Queue] = queue.Queue()
        self.finished: list[int] = []
        self.lock = threading.Lock()

    def transcribe_partial(self, audio) -> str:
        value = int(audio[0])
        with self.lock:
            self.calls.append(value)
        gate: queue.Queue = queue.Queue()
        self.gates.put(gate)
        self.entered.put(value)
        gate.get(timeout=3.0)
        with self.lock:
            self.finished.append(value)
        return f"текст {value}"


def _release_call(stt: _BlockingSTT) -> None:
    stt.gates.get(timeout=2.0).put(True)


def test_streaming_transcriber_latest_wins_drops_queue_and_stale_results() -> None:
    stt = _BlockingSTT()
    out: list[str] = []
    tr = StreamingTranscriber(stt, on_partial=out.append)
    try:
        tr.submit(np.array([1], dtype=np.float32))
        assert stt.entered.get(timeout=1.0) == 1
        started = time.perf_counter()
        for value in range(2, 7):
            tr.submit(np.array([value], dtype=np.float32))
        assert time.perf_counter() - started < 0.2, "submit не должен блокировать на медленном STT"
        assert stt.calls == [1], "пока воркер занят, новые снимки только заменяют слот"
        _release_call(stt)
        assert stt.entered.get(timeout=1.0) == 6, "из очереди берётся только последний снимок"
        _release_call(stt)
        assert _wait_for(lambda: out == ["текст 6"], 1.0)
        assert stt.calls == [1, 6], "устаревшие/промежуточные снимки 2..5 отброшены"
        assert stt.finished == [1, 6]
        tr.submit(None)
        tr.submit(np.zeros(0, dtype=np.float32))
        time.sleep(0.02)
        assert out == ["текст 6"]
    finally:
        tr.close()
        assert not tr.worker.is_alive()


def test_streaming_transcriber_stt_adapters_and_legacy_fallback() -> None:
    class PartialOnly:
        def __init__(self) -> None:
            self.partial: list[float] = []
            self.plain: list[float] = []

        def transcribe_partial(self, audio) -> str:
            self.partial.append(float(audio[0]))
            return "частично"

        def transcribe(self, audio) -> str:
            self.plain.append(float(audio[0]))
            return "полностью"

    partial_stt = PartialOnly()
    out: list[str] = []
    tr = StreamingTranscriber(partial_stt, on_partial=out.append)
    tr.submit(np.array([1.0], dtype=np.float32))
    assert _wait_for(lambda: out == ["частично"], 1.0)
    assert partial_stt.partial == [1.0] and partial_stt.plain == []
    tr.close()

    class KwOnly:
        def __init__(self) -> None:
            self.calls: list[tuple[float, bool]] = []

        def transcribe(self, audio, *, partial: bool = False) -> str:
            self.calls.append((float(audio[0]), partial))
            return "быстро" if partial else "медленно"

    kw_stt = KwOnly()
    out2: list[str] = []
    tr2 = StreamingTranscriber(kw_stt, on_partial=out2.append)
    tr2.submit(np.array([2.0], dtype=np.float32))
    assert _wait_for(lambda: out2 == ["быстро"], 1.0)
    assert kw_stt.calls == [(2.0, True)]
    tr2.close()

    class Legacy:
        def __init__(self) -> None:
            self.calls: list[float] = []

        def transcribe(self, audio) -> str:
            self.calls.append(float(audio[0]))
            return "по-старому"

    legacy = Legacy()
    out3: list[str] = []
    tr3 = StreamingTranscriber(legacy, on_partial=out3.append)
    tr3.submit(np.array([3.0], dtype=np.float32))
    assert _wait_for(lambda: out3 == ["по-старому"], 1.0)
    assert legacy.calls == [3.0]
    tr3.close()


def test_streaming_transcriber_stt_and_callback_errors_do_not_kill_worker() -> None:
    class Flaky:
        def __init__(self) -> None:
            self.calls = 0

        def transcribe_partial(self, audio) -> str:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("stt boom")
            return f"ответ {self.calls}"

    stt = Flaky()
    seen: list[str] = []

    def callback(text: str) -> None:
        seen.append(text)
        if len(seen) == 1:
            raise ValueError("ui callback boom")

    tr = StreamingTranscriber(stt, on_partial=callback)
    try:
        tr.submit(np.array([1.0], dtype=np.float32))
        assert _wait_for(lambda: stt.calls >= 1, 1.0)
        assert seen == []
        tr.submit(np.array([2.0], dtype=np.float32))
        assert _wait_for(lambda: len(seen) == 1, 1.0), "ошибка STT не должна убивать воркер"
        assert seen == ["ответ 2"]
        tr.submit(np.array([3.0], dtype=np.float32))
        assert _wait_for(lambda: len(seen) == 2, 1.0), "ошибка колбэка не должна убивать воркер"
        assert seen == ["ответ 2", "ответ 3"]
        assert tr.worker.is_alive()
    finally:
        tr.close()


def test_streaming_transcriber_begin_cancel_finish_invalidate_inflight() -> None:
    stt = _BlockingSTT()
    out: list[str] = []
    tr = StreamingTranscriber(stt, on_partial=out.append)
    try:
        # finish(), пока partial ещё считается: запоздавший ответ не всплывает.
        tr.submit(np.array([1], dtype=np.float32))
        assert stt.entered.get(timeout=1.0) == 1
        assert tr.finish() == ""
        assert tr.partial.text == ""
        _release_call(stt)
        assert _wait_for(lambda: 1 in stt.finished, 1.0)
        time.sleep(0.04)
        assert out == []

        tr.submit(np.array([2], dtype=np.float32))
        assert stt.entered.get(timeout=1.0) == 2
        _release_call(stt)
        assert _wait_for(lambda: out == ["текст 2"], 1.0)
        assert tr.finish() == "текст 2"
        assert tr.partial.text == ""

        # begin_utterance(), пока старая гипотеза считается: эпоха сменилась.
        tr.submit(np.array([3], dtype=np.float32))
        assert stt.entered.get(timeout=1.0) == 3
        tr.begin_utterance()
        assert tr.partial.text == ""
        _release_call(stt)
        assert _wait_for(lambda: 3 in stt.finished, 1.0)
        time.sleep(0.04)
        assert out == ["текст 2"]

        tr.submit(np.array([4], dtype=np.float32))
        assert stt.entered.get(timeout=1.0) == 4
        _release_call(stt)
        assert _wait_for(lambda: out == ["текст 2", "текст 4"], 1.0)

        # cancel(): отмена фразы, запоздавший partial не перезаписывает UI.
        tr.submit(np.array([5], dtype=np.float32))
        assert stt.entered.get(timeout=1.0) == 5
        tr.cancel()
        assert tr.partial.text == ""
        _release_call(stt)
        assert _wait_for(lambda: 5 in stt.finished, 1.0)
        time.sleep(0.04)
        assert out == ["текст 2", "текст 4"]
    finally:
        tr.close()


def test_streaming_transcriber_partial_transcript_visible_and_reset() -> None:
    class Scripted:
        def __init__(self, responses: list[str]) -> None:
            self.responses = list(responses)
            self.calls = 0

        def transcribe_partial(self, audio) -> str:
            index = min(self.calls, len(self.responses) - 1)
            self.calls += 1
            return self.responses[index]

    stt = Scripted(["привет", "привет как дела", "привет как делишки", "новая фраза"])
    out: list[str] = []
    tr = StreamingTranscriber(stt, on_partial=out.append)
    try:
        tr.submit(np.ones(100, dtype=np.float32))
        assert _wait_for(lambda: len(out) == 1, 1.0)
        assert out[0] == "привет"
        tr.submit(np.ones(200, dtype=np.float32))
        assert _wait_for(lambda: len(out) == 2, 1.0)
        assert out[1] == "привет как дела"
        tr.submit(np.ones(300, dtype=np.float32))
        assert _wait_for(lambda: len(out) == 3, 1.0)
        assert out[2] == "привет как делишки"
        assert tr.partial.committed == "привет как"
        assert "делишки" in tr.partial.tentative
        tr.begin_utterance()
        assert tr.partial.text == "" and tr.partial.committed == ""
        tr.submit(np.ones(400, dtype=np.float32))
        assert _wait_for(lambda: len(out) == 4, 1.0)
        assert out[3] == "новая фраза"
        assert tr.partial.committed == ""
    finally:
        tr.close()


def test_streaming_transcriber_close_stops_worker_and_ignores_late_submits() -> None:
    class Quick:
        def __init__(self) -> None:
            self.calls: list[int] = []

        def transcribe_partial(self, audio) -> str:
            self.calls.append(int(audio[0]))
            return f"ок {int(audio[0])}"

    stt = Quick()
    out: list[str] = []
    tr = StreamingTranscriber(stt, on_partial=out.append)
    tr.submit(np.array([1], dtype=np.float32))
    assert _wait_for(lambda: out == ["ок 1"], 1.0)
    worker = tr.worker
    assert worker.daemon and worker.is_alive() and not tr.closed
    tr.close()
    assert tr.closed
    assert _wait_for(lambda: not worker.is_alive(), timeout=1.0)
    tr.close()  # идемпотентно
    calls_before = list(stt.calls)
    tr.submit(np.array([9], dtype=np.float32))
    time.sleep(0.05)
    assert stt.calls == calls_before and out == ["ок 1"]


# ===========================================================================
# 5. Config + UiState
# ===========================================================================
def test_config_streaming_fields_defaults_limits_and_old_config_load(tmp_path: Path, monkeypatch) -> None:
    cfg = Config()
    assert cfgmod.CONFIG_VERSION == 4 and cfg.version == 4
    assert cfg.stt_streaming is True
    assert cfg.stt_partial_interval_ms == 300
    assert cfg.stt_fast_silence_ms == 480
    assert cfg.voice_full_answers is False
    for name in ("stt_streaming", "stt_partial_interval_ms", "stt_fast_silence_ms"):
        assert name in Config.__dataclass_fields__
        assert name in cfg.as_dict()
    section = cfg.get("stt")
    assert section["streaming"] is True
    assert section["partial_interval_ms"] == 300 and section["fast_silence_ms"] == 480

    assert Config(stt_streaming=0).stt_streaming is False
    assert Config(stt_partial_interval_ms=5, stt_fast_silence_ms=10).stt_partial_interval_ms == 100
    assert Config(stt_partial_interval_ms=99999, stt_fast_silence_ms=99999).stt_partial_interval_ms == 2000
    assert Config(stt_partial_interval_ms=5, stt_fast_silence_ms=10).stt_fast_silence_ms == 200
    assert Config(stt_partial_interval_ms=99999, stt_fast_silence_ms=99999).stt_fast_silence_ms == 3000
    bad = Config(stt_partial_interval_ms="bad", stt_fast_silence_ms=None)
    assert bad.stt_partial_interval_ms == 300 and bad.stt_fast_silence_ms == 480
    assert Config(stt_partial_interval_ms=450, stt_fast_silence_ms=650).stt_partial_interval_ms == 450

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    path = config_dir / "config.json"
    path.write_text(json.dumps({"version": 4, "name": "Мия"}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(cfgmod, "CONFIG_PATH", path)
    loaded = Config.load()
    assert loaded.stt_streaming is True
    assert loaded.stt_partial_interval_ms == 300 and loaded.stt_fast_silence_ms == 480
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["version"] == 4
    assert saved["stt_streaming"] is True
    assert saved["stt_partial_interval_ms"] == 300 and saved["stt_fast_silence_ms"] == 480
    assert saved["voice_full_answers"] is False


def test_ui_state_has_partial_text_field_and_marks_dirty() -> None:
    ui = UiState()
    assert ui.partial_text == ""
    ui.take_changes()
    ui.stream("Слышу: привет")
    assert ui.partial_text == ""
    ui.partial_text = "привет"
    assert ui.partial_text == "привет"
    assert "partial_text" in ui.take_changes()
    ui.partial_text = "привет"
    assert "partial_text" not in ui.take_changes()


# ===========================================================================
# 6. Pipeline integration (fake MicIn/STT/Agent/Audio/TTS/LLM)
# ===========================================================================
class _DummyOut:
    def __init__(self, *args, **kwargs) -> None:
        self.playing = False
        self.energy = 0.0

    def set_gain(self, value) -> None:
        pass

    def stop_all(self) -> None:
        pass

    def enqueue(self, pcm) -> None:
        pass

    def close(self) -> None:
        pass


class _DummyTTS:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def say(self, text: str):
        return np.zeros(0, dtype=np.float32)


class _IdleSTT:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def preload(self, progress=None) -> None:
        pass

    def transcribe(self, audio) -> str:
        return ""


class _DummyAgent:
    def __init__(self, llm, name="Мия", max_steps=6, history_turns=8, **kwargs) -> None:
        self.llm = llm
        self.kwargs = kwargs
        self.asked: list[str] = []

    def ask(self, text: str):
        self.asked.append(text)
        yield ("final", f"Агент: {text}")

    def reset(self) -> None:
        self.asked.clear()


class _DummyLLM:
    def __init__(self, *args, **kwargs) -> None:
        self.enabled = False

    def close(self) -> None:
        pass


class _DummySystemAudio:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


class _RecordingMic:
    instances: list["_RecordingMic"] = []

    def __init__(
        self,
        on_segment,
        on_level=None,
        device=None,
        capture_rate: int = 16000,
        threshold: float = 0.022,
        silence_ms: int = 620,
        min_speech_ms: int = 260,
        max_utterance_s: float = 20.0,
        **kwargs,
    ) -> None:
        self.on_segment = on_segment
        self.on_level = on_level
        self.device = device
        self.capture_rate = capture_rate
        self.threshold = threshold
        self.silence_ms = silence_ms
        self.min_speech_ms = min_speech_ms
        self.max_utterance_s = max_utterance_s
        self.extra = dict(kwargs)
        self.on_partial = kwargs.get("on_partial")
        self.on_speech_start = kwargs.get("on_speech_start")
        self.partial_interval_blocks = kwargs.get("partial_interval_blocks")
        self.enabled = True
        self.stopped = False
        self.paused = False
        self.level = 0.0
        _RecordingMic.instances.append(self)

    def start(self) -> None:
        self.enabled = True
        self.stopped = False

    def stop(self) -> None:
        self.enabled = False
        self.stopped = True

    def set_enabled(self, enabled) -> None:
        self.enabled = bool(enabled)
        self.stopped = not self.enabled

    def set_paused(self, value) -> None:
        self.paused = bool(value)

    def close(self) -> None:
        self.stop()


class _FakeStreamingTranscriber:
    instances: list["_FakeStreamingTranscriber"] = []

    def __init__(self, stt, on_partial=None) -> None:
        self.stt = stt
        self.on_partial = on_partial
        self.calls: list[str] = []
        self.submitted: list[np.ndarray] = []
        self.closed = False
        self.partial_text = ""
        _FakeStreamingTranscriber.instances.append(self)

    def begin_utterance(self) -> None:
        self.calls.append("begin")
        self.partial_text = ""

    def finish(self) -> str:
        self.calls.append("finish")
        text = self.partial_text
        self.partial_text = ""
        return text

    def cancel(self) -> None:
        self.calls.append("cancel")
        self.partial_text = ""

    def submit(self, audio) -> None:
        self.calls.append("submit")
        self.submitted.append(audio)

    def close(self) -> None:
        self.closed = True
        self.calls.append("close")


def _build_pipeline(
    tmp_path: Path,
    monkeypatch,
    cfg: Config | None = None,
    *,
    streaming_fake: bool = True,
    stt_cls=None,
):
    if cfg is None:
        cfg = Config(system_audio_enabled=False, persist_dialog=False)
    cfg.save = lambda: None  # type: ignore[method-assign]
    _RecordingMic.instances.clear()
    _FakeStreamingTranscriber.instances.clear()
    monkeypatch.setattr(pmod, "AudioOut", _DummyOut)
    monkeypatch.setattr(pmod, "TTSEngine", _DummyTTS)
    monkeypatch.setattr(pmod, "STT", stt_cls or _IdleSTT)
    monkeypatch.setattr(pmod, "SystemAudio", _DummySystemAudio)
    monkeypatch.setattr(pmod, "LLM", _DummyLLM)
    monkeypatch.setattr(pmod, "Agent", _DummyAgent)
    monkeypatch.setattr(pmod, "MicIn", _RecordingMic)
    if streaming_fake:
        monkeypatch.setattr(pmod, "StreamingTranscriber", _FakeStreamingTranscriber)
    monkeypatch.setattr(pmod, "LESSONS_PATH", tmp_path / "lessons.json")
    monkeypatch.setattr(pmod, "HISTORY_PATH", tmp_path / "history.jsonl")
    monkeypatch.setattr(pmod, "api_key", lambda cfg=None: "")
    ui = UiState()
    pipeline = Pipeline(cfg, ui, silent_warmup=True)
    return pipeline, ui, cfg, _RecordingMic.instances[-1]


def test_pipeline_streaming_wiring_default_and_custom_interval(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, cfg, mic = _build_pipeline(tmp_path, monkeypatch)
    fake = _FakeStreamingTranscriber.instances[-1]
    assert pipeline.streaming is fake and pipeline.transcriber is fake
    assert fake.stt is pipeline.stt
    assert fake.on_partial == pipeline._on_streaming_partial
    assert callable(mic.on_partial) and callable(mic.on_speech_start)
    assert mic.on_partial == pipeline._on_mic_partial
    assert mic.on_speech_start == pipeline._on_mic_speech_start
    assert mic.partial_interval_blocks == 3  # max(2, 300 // 100)
    assert mic.silence_ms == 480  # min(vad 1000, fast 480)
    assert ui.partial_text == ""
    assert pipeline._partial_text == ""

    cfg2 = Config(
        system_audio_enabled=False, persist_dialog=False,
        stt_partial_interval_ms=500, stt_fast_silence_ms=650, vad_silence_ms=1000,
    )
    _, _, _, mic2 = _build_pipeline(tmp_path / "c2", monkeypatch, cfg2)
    assert mic2.partial_interval_blocks == 5
    assert mic2.silence_ms == 650

    cfg3 = Config(
        system_audio_enabled=False, persist_dialog=False,
        stt_partial_interval_ms=150, stt_fast_silence_ms=1500, vad_silence_ms=900,
    )
    _, _, _, mic3 = _build_pipeline(tmp_path / "c3", monkeypatch, cfg3)
    assert mic3.partial_interval_blocks == 2  # минимум 2 блока
    assert mic3.silence_ms == 900  # min(900, 1500): быстрый конец не медленнее vad


def test_pipeline_streaming_off_keeps_old_mic_kwargs_and_no_partial(tmp_path: Path, monkeypatch) -> None:
    cfg = Config(
        system_audio_enabled=False, persist_dialog=False,
        stt_streaming=False, vad_silence_ms=1200, stt_fast_silence_ms=480,
    )
    pipeline, ui, _, mic = _build_pipeline(tmp_path, monkeypatch, cfg)
    assert pipeline.streaming is None and pipeline.transcriber is None
    assert _FakeStreamingTranscriber.instances == []
    assert "on_partial" not in mic.extra
    assert "on_speech_start" not in mic.extra
    assert "partial_interval_blocks" not in mic.extra
    assert mic.silence_ms == 1200
    pipeline._on_mic_partial(np.ones(100, dtype=np.float32))
    pipeline._on_mic_speech_start()
    assert pipeline._partial_text == "" and ui.partial_text == ""
    pipeline.stop()


def test_pipeline_partial_callback_updates_ui_without_tts_chat_or_busy(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _, mic = _build_pipeline(tmp_path, monkeypatch)
    events: list[tuple[str, str]] = []
    pipeline.on_chat = lambda kind, text: events.append((kind, str(text)))
    pipeline._on_streaming_partial("привет мир")
    assert pipeline._partial_text == "привет мир"
    assert ui.partial_text == "привет мир"
    assert ui.bubble_text == "Слышу: привет мир"
    assert ui.bubble_visible is True and ui.bubble_typing is False
    assert events == []
    assert list(pipeline._speech.queue) == []
    assert pipeline._requests.empty()
    assert pipeline._busy.is_set() is False
    assert pipeline.agent.asked == []

    pipeline._on_streaming_partial("   ")
    assert pipeline._partial_text == "привет мир"

    pipeline._busy.set()
    try:
        pipeline._on_streaming_partial("пока занята")
        assert pipeline._partial_text == "привет мир"
        assert ui.partial_text == "привет мир"
        assert ui.bubble_text == "Слышу: привет мир"
    finally:
        pipeline._busy.clear()

    mic.enabled = False
    pipeline._on_streaming_partial("микрофон выключен")
    assert pipeline._partial_text == "привет мир"
    assert ui.partial_text == "привет мир"
    mic.enabled = True
    pipeline._on_streaming_partial("снова слышно")
    assert pipeline._partial_text == "снова слышно"
    assert ui.bubble_text == "Слышу: снова слышно"
    assert events == [] and pipeline._requests.empty()


def test_pipeline_speech_start_and_mic_partial_call_transcriber(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _, _ = _build_pipeline(tmp_path, monkeypatch)
    fake = _FakeStreamingTranscriber.instances[-1]
    pipeline._partial_text = "старое"
    ui.partial_text = "старое"
    ui.stream("Слышу: старое")
    fake.partial_text = "старое"
    pipeline._on_mic_speech_start()
    assert fake.calls == ["begin"]
    assert fake.partial_text == ""
    assert pipeline._partial_text == ""
    assert ui.partial_text == ""
    assert ui.bubble_text == "" and ui.bubble_visible is False

    snapshot = np.ones(1600, dtype=np.float32)
    pipeline._on_mic_partial(snapshot)
    assert fake.calls == ["begin", "submit"]
    assert len(fake.submitted) == 1 and fake.submitted[0] is snapshot


def test_pipeline_on_segment_invalidates_streaming_before_final_transcribe(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _, _ = _build_pipeline(tmp_path, monkeypatch)
    fake = _FakeStreamingTranscriber.instances[-1]
    order: list[str] = []
    original_finish = fake.finish

    def recording_finish() -> str:
        order.append("finish")
        return original_finish()

    fake.finish = recording_finish  # type: ignore[method-assign]
    monkeypatch.setattr(
        pipeline.stt,
        "transcribe",
        lambda audio: order.append("stt-final") or "привет",
    )
    pipeline._partial_text = "старое"
    ui.partial_text = "старое"
    ui.stream("Слышу: старое")

    pipeline._on_segment(np.ones(3200, dtype=np.float32))
    assert order == ["finish", "stt-final"], "streaming-фраза должна отменяться ДО финальной транскрибации"
    assert pipeline._partial_text == ""
    assert ui.partial_text == ""
    assert "Слышу:" not in ui.bubble_text
    assert pipeline.agent.asked == []

    # Даже если busy и сегмент игнорируется — stale partial снимается.
    order.clear()
    pipeline._partial_text = "ещё старое"
    ui.partial_text = "ещё старое"
    ui.stream("Слышу: ещё старое")
    pipeline._busy.set()
    try:
        pipeline._on_segment(np.ones(3200, dtype=np.float32))
    finally:
        pipeline._busy.clear()
    assert order == ["finish"], "при busy финальный STT не вызывается"
    assert pipeline._partial_text == "" and ui.partial_text == ""
    assert "Слышу:" not in ui.bubble_text


def test_pipeline_handle_transcript_clears_partial_and_repeat_voice_still_works(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _, _ = _build_pipeline(tmp_path, monkeypatch)
    events: list[tuple[str, str]] = []
    pipeline.on_chat = lambda kind, text: events.append((kind, str(text)))
    pipeline._last_answer_text = "Последний ответ."
    pipeline._partial_text = "старое"
    ui.partial_text = "старое"
    ui.stream("Слышу: старое")

    pipeline.handle_user_text("повтори")
    assert pipeline._partial_text == ""
    assert ui.partial_text == ""
    assert ui.bubble_text == "Последний ответ."
    assert events == [("user", "повтори"), ("final", "Последний ответ.")]
    assert list(pipeline._speech.queue) == ["Последний ответ."]
    assert pipeline.agent.asked == []


def test_pipeline_stop_closes_streaming_transcriber_and_mic(tmp_path: Path, monkeypatch) -> None:
    pipeline, ui, _, mic = _build_pipeline(tmp_path, monkeypatch)
    fake = _FakeStreamingTranscriber.instances[-1]
    pipeline._partial_text = "старое"
    ui.partial_text = "старое"
    ui.stream("Слышу: старое")
    pipeline.stop()
    pipeline.stop()
    assert fake.closed is True
    assert fake.calls.count("close") >= 1
    assert mic.stopped is True and mic.enabled is False
    assert pipeline._partial_text == ""
    assert ui.partial_text == ""
    assert ui.bubble_text == ""


def test_pipeline_real_streaming_transcriber_drops_late_partial_after_final(tmp_path: Path, monkeypatch) -> None:
    class GateSTT:
        instances: list["GateSTT"] = []

        def __init__(self, *args, **kwargs) -> None:
            self.partial_entered = threading.Event()
            self.partial_gate = threading.Event()
            self.partial_calls = 0
            self.final_calls = 0
            GateSTT.instances.append(self)

        def preload(self, progress=None) -> None:
            pass

        def transcribe(self, audio, *, partial: bool = False) -> str:
            if partial:
                self.partial_calls += 1
                self.partial_entered.set()
                self.partial_gate.wait(timeout=2.0)
                return "запоздавший частичный"
            self.final_calls += 1
            return "Мия, привет"

    pipeline, ui, _, mic = _build_pipeline(
        tmp_path, monkeypatch, streaming_fake=False, stt_cls=GateSTT
    )
    fake_stt = GateSTT.instances[-1]
    assert isinstance(pipeline.transcriber, StreamingTranscriber)
    assert pipeline.transcriber.stt is fake_stt
    assert pipeline.transcriber.on_partial == pipeline._on_streaming_partial
    try:
        pipeline._on_mic_speech_start()
        pipeline._on_mic_partial(np.ones(1600, dtype=np.float32))
        assert fake_stt.partial_entered.wait(timeout=1.5), "partial STT не стартовал"
        pipeline._on_segment(np.ones(3200, dtype=np.float32))
        assert fake_stt.final_calls == 1
        assert fake_stt.partial_calls == 1
        assert pipeline._partial_text == "" and ui.partial_text == ""
        assert "Слышу:" not in ui.bubble_text
        fake_stt.partial_gate.set()
        time.sleep(0.08)
        assert ui.partial_text == "" and pipeline._partial_text == ""
        assert "запоздавший" not in ui.bubble_text
        assert "привет" in " ".join(pipeline._requests.queue)
    finally:
        fake_stt.partial_gate.set()
        pipeline.stop()
    assert not pipeline.transcriber.worker.is_alive()
