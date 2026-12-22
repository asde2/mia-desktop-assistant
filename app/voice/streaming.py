"""Потоковое распознавание речи Мии 3.4 (чистая логика, без железа).

* ``PartialTranscript`` / ``local_agreement`` — local agreement по
  последовательным гипотезам Whisper: устойчивый префикс слов фиксируется
  (committed), хвост остаётся tentative; сравнение идёт по нормализованным
  словам (регистр/ё/пунктуация/пробелы не важны), а показывается живой текст
  с исходным регистром и пунктуацией текущей гипотезы.
* ``StreamingTranscriber`` — фоновый latest-wins воркер: ``submit(audio)``
  кладёт только последний снимок (один слот, без очереди), устаревшие
  снимки/результаты отбрасываются; ``begin_utterance()`` / ``cancel()`` /
  ``finish()`` / ``close()`` инвалидируют старую фразу, чтобы запоздавший
  partial не перебил финальный ответ.
"""
from __future__ import annotations

import inspect
import logging
import re
import threading
from typing import Callable

import numpy as np

log = logging.getLogger("voice.streaming")

_NORM_WORD = re.compile(r"[a-zа-я0-9]+(?:[-'’][a-zа-я0-9]+)*")
_DISPLAY_WORD = re.compile(
    r"[A-Za-zА-Яа-яЁё0-9]+(?:[-'’][A-Za-zА-Яа-яЁё0-9]+)*[.,!?;:…]*"
)


def normalize_tokens(text: str) -> list[str]:
    """Нормализовать гипотезу в слова: lower/casefold, ё→е, без пунктуации."""
    value = str(text or "").casefold().replace("ё", "е")
    return _NORM_WORD.findall(value)


def normalize_hypothesis(text: str) -> str:
    """Строка нормализованных слов через один пробел (для сравнения)."""
    return " ".join(normalize_tokens(text))


# Псевдонимы на случай, если вызывающий код ищет более общее имя.
normalize_text = normalize_hypothesis


def _display_tokens(raw: str, norm_tokens: list[str]) -> list[str]:
    """Слова текущей гипотезы для показа, выровненные с нормализованными."""
    shown = _DISPLAY_WORD.findall(str(raw or ""))
    if len(shown) < len(norm_tokens):
        shown.extend(norm_tokens[len(shown) :])
    elif len(shown) > len(norm_tokens):
        shown = shown[: len(norm_tokens)]
    return shown


def _common_prefix(left: list[str], right: list[str]) -> int:
    size = min(len(left), len(right))
    index = 0
    while index < size and left[index] == right[index]:
        index += 1
    return index


def local_agreement(previous: str, current: str) -> str:
    """Устойчивый префикс двух последовательных гипотез (в виде current)."""
    prev_norm = normalize_tokens(previous)
    cur_norm = normalize_tokens(current)
    if not cur_norm:
        return ""
    common = _common_prefix(prev_norm, cur_norm)
    shown = _display_tokens(current, cur_norm)
    return " ".join(shown[:common])


class PartialTranscript:
    """Частичный транскрипт: committed (устойчивый префикс) + tentative (хвост)."""

    def __init__(self) -> None:
        self._committed_display: list[str] = []
        self._committed_norm: list[str] = []
        self._tentative_display: list[str] = []
        self._prev_norm: list[str] = []
        self._text = ""

    # ------------------------------------------------------------- state
    @property
    def committed(self) -> str:
        return " ".join(self._committed_display).strip()

    @property
    def tentative(self) -> str:
        return " ".join(self._tentative_display).strip()

    @property
    def text(self) -> str:
        return self._text

    @property
    def full_text(self) -> str:
        return self._text

    @property
    def stable(self) -> str:
        return self.committed

    @property
    def unstable(self) -> str:
        return self.tentative

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self._text

    def __bool__(self) -> bool:
        return bool(self._text)

    # ------------------------------------------------------------ updates
    def reset(self) -> None:
        """Начать новую фразу (старые committed/tentative забываются)."""
        self._committed_display.clear()
        self._committed_norm.clear()
        self._tentative_display.clear()
        self._prev_norm.clear()
        self._text = ""

    cancel = reset

    def update(self, hypothesis: str) -> str:
        """Добавить очередную гипотезу; вернуть текущий живой текст."""
        raw = str(hypothesis or "")
        norm = normalize_tokens(raw)
        if not norm:
            # Пустая/пунктуационная гипотеза не должна стирать уже видимый текст.
            return self._text
        shown = _display_tokens(raw, norm)

        # Если новая гипотеза пересмотрела уже зафиксированные слова
        # (перестановка/исправление), откатываем committed до общего префикса,
        # чтобы не склеить старый хвост с новым и не получить мусор.
        keep = _common_prefix(self._committed_norm, norm)
        if keep < len(self._committed_norm):
            self._committed_norm = self._committed_norm[:keep]
            self._committed_display = self._committed_display[:keep]

        # Local agreement: устойчиво то, что совпало с предыдущей гипотезой.
        common = _common_prefix(self._prev_norm, norm) if self._prev_norm else 0
        commit_to = min(max(common, len(self._committed_norm)), len(norm))
        if commit_to > len(self._committed_norm):
            start = len(self._committed_norm)
            self._committed_norm = norm[:commit_to]
            self._committed_display.extend(shown[start:commit_to])

        committed_len = len(self._committed_norm)
        self._tentative_display = shown[committed_len:]
        self._text = " ".join(self._committed_display + self._tentative_display).strip()
        self._prev_norm = list(norm)
        return self._text

    feed = update


def _accepts_keyword(fn, name: str) -> bool | None:
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return None
    params = signature.parameters
    if name in params:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


class StreamingTranscriber:
    """Фоновый latest-wins распознаватель частичных гипотез.

    ``submit(audio)`` не блокирует вызывающий поток: снимок кладётся в один
    слот (новый заменяет необработанный старый).  Воркер вызывает
    ``stt.transcribe_partial(audio)``, иначе ``stt.transcribe(audio,
    partial=True)``, иначе (legacy-заглушка) ``stt.transcribe(audio)``.
    Результат попадает в ``on_partial(text)`` только если фраза всё ещё
    актуальна (``begin_utterance``/``cancel``/``finish``/``close`` её сменили
    или закрыли) и нет более свежего ожидающего снимка.
    """

    def __init__(
        self,
        stt,
        on_partial: Callable[[str], None] | None = None,
        *,
        partial: PartialTranscript | None = None,
    ) -> None:
        self.stt = stt
        self.on_partial = on_partial
        self.partial = partial if partial is not None else PartialTranscript()
        self._cond = threading.Condition()
        # RLock: колбэк on_partial может сам вызвать cancel()/finish()/close().
        self._emit_lock = threading.RLock()
        self._pending: tuple[int, np.ndarray] | None = None
        self._generation = 0
        self._closing = False
        self._worker = threading.Thread(
            target=self._run, daemon=True, name="streaming-stt-worker"
        )
        self._worker.start()

    # ----------------------------------------------------------- lifecycle
    @property
    def closed(self) -> bool:
        with self._cond:
            return self._closing

    @property
    def worker(self) -> threading.Thread:
        return self._worker

    def begin_utterance(self) -> None:
        """Начать новую фразу: сбросить partial и отменить старые гипотезы."""
        with self._emit_lock:
            with self._cond:
                self._generation += 1
                self._pending = None
                self.partial.reset()

    def cancel(self) -> None:
        """Отменить текущую фразу (запоздавшие partial будут отброшены)."""
        self.begin_utterance()

    def finish(self) -> str:
        """Завершить фразу; вернуть последний живой текст и очистить состояние."""
        with self._emit_lock:
            with self._cond:
                text = self.partial.text
                self._generation += 1
                self._pending = None
                self.partial.reset()
            return text

    def close(self) -> None:
        """Остановить фоновый воркер (идемпотентно, не блокирует дольше join)."""
        with self._emit_lock:
            with self._cond:
                self._closing = True
                self._generation += 1
                self._pending = None
                self.partial.reset()
                self._cond.notify_all()
        worker = self._worker
        if worker is not threading.current_thread() and worker.is_alive():
            worker.join(timeout=0.8)

    stop = close

    def submit(self, audio) -> None:
        """Положить последний снимок аудио; старый необработанный заменяется."""
        if audio is None:
            return
        try:
            arr = np.array(audio, dtype=np.float32, copy=True).reshape(-1)
        except Exception:
            log.debug("streaming: invalid audio snapshot", exc_info=True)
            return
        if arr.size == 0:
            return
        with self._cond:
            if self._closing:
                return
            self._pending = (self._generation, arr)
            self._cond.notify_all()

    # -------------------------------------------------------------- worker
    def _call_stt(self, audio: np.ndarray) -> str:
        stt = self.stt
        if stt is None:
            return ""
        fn = getattr(stt, "transcribe_partial", None)
        if callable(fn):
            return str(fn(audio) or "")
        fn = getattr(stt, "transcribe", None) or (stt if callable(stt) else None)
        if not callable(fn):
            raise TypeError("stt has no transcribe method")
        accepts = _accepts_keyword(fn, "partial")
        if accepts is True:
            return str(fn(audio, partial=True) or "")
        if accepts is False:
            return str(fn(audio) or "")
        # Экзотическая сигнатура: пробуем быстрый режим, при TypeError — старый.
        try:
            return str(fn(audio, partial=True) or "")
        except TypeError as exc:
            if "partial" not in str(exc).lower():
                raise
            return str(fn(audio) or "")

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._closing:
                    self._cond.wait(timeout=0.25)
                if self._closing:
                    return
                pending = self._pending
                self._pending = None
            if pending is None:
                continue
            generation, audio = pending
            with self._cond:
                if self._closing or generation != self._generation:
                    continue
            try:
                raw = self._call_stt(audio)
            except Exception:
                log.exception("streaming partial transcription failed")
                continue
            if not raw or not raw.strip():
                continue
            try:
                with self._emit_lock:
                    with self._cond:
                        if (
                            self._closing
                            or generation != self._generation
                            or self._pending is not None
                        ):
                            # Пока считали, фраза сменилась/закрылась или уже
                            # ждёт более свежий снимок — этот результат устарел.
                            continue
                    live = self.partial.update(raw)
                    if not live:
                        continue
                    callback = self.on_partial
                    if callable(callback):
                        try:
                            callback(live)
                        except Exception:
                            log.exception("streaming on_partial callback failed")
            except Exception:
                log.exception("streaming partial processing failed")


__all__ = [
    "PartialTranscript",
    "StreamingTranscriber",
    "local_agreement",
    "normalize_hypothesis",
    "normalize_text",
    "normalize_tokens",
]
