"""Speech recognition with faster-whisper (offline, CPU int8 by default)."""
from __future__ import annotations

import logging
import threading
import time

import numpy as np

from ..config import ROOT
from .languages import LANGS

log = logging.getLogger("stt")

MODELS_DIR = ROOT / "assets" / "models" / "whisper"
INITIAL_PROMPT = "Дипсик, открой блокнот. Сколько оперативной памяти?"
MIN_SAMPLES_FINAL = 1600       # 100 ms @ 16 kHz
MIN_SAMPLES_PARTIAL = 400      # 25 ms @ 16 kHz — частые короткие снимки
PEAK_FINAL = 0.02
PEAK_PARTIAL = 0.005           # мягче: тихие микрофоны всё равно дают partial


class STT:
    def __init__(
        self,
        model_size: str = "small",
        compute: str = "int8",
        threads: int = 6,
        language: str = "ru",
    ) -> None:
        self.model_size = model_size
        self.compute = compute
        self.threads = threads
        self.language = language
        # Мия 4.3: второй язык разговора; человек может говорить на любом из двух.
        self.second_language: str | None = None
        self._heard_language = language
        self._model = None
        self._lock = threading.Lock()
        self._loading = False
        # faster-whisper не любит одновременные вызовы transcribe() из разных
        # потоков (частичная и финальная гипотезы): сериализуем сам inference.
        self._infer_lock = threading.Lock()

    # ------------------------------------------------------------- loading
    def preload(self, progress: callable | None = None) -> None:
        """Load (and download on first run) the model. Blocking; safe to call twice."""
        with self._lock:
            if self._model is not None or self._loading:
                return
            self._loading = True
        try:
            from faster_whisper import WhisperModel

            started = time.monotonic()
            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            if progress:
                progress(f"загружаю модель {self.model_size}…")
            model = WhisperModel(
                self.model_size,
                device="cpu",
                compute_type=self.compute,
                cpu_threads=self.threads,
                download_root=str(MODELS_DIR),
            )
            # warm up so the first real phrase is not slow
            silence = np.zeros(16000, dtype=np.float32)
            list(model.transcribe(silence, language=self.language, beam_size=1)[0])
            self._model = model
            log.info("whisper %s ready in %.1fs", self.model_size, time.monotonic() - started)
        except Exception:
            log.exception("cannot load whisper model %s", self.model_size)
            self._model = None
        finally:
            with self._lock:
                self._loading = False

    @property
    def ready(self) -> bool:
        return self._model is not None

    # ---------------------------------------------------------- transcribe
    def transcribe(self, audio: np.ndarray, *, partial: bool = False) -> str:
        """audio: 16 kHz mono float32 in [-1, 1].

        ``partial=True`` — быстрый режим для потоковых гипотез: beam_size=1,
        без таймстемпов, мягче пороги короткого/тихого аудио и отдельный лог.
        Финальный вызов по умолчанию остаётся прежним (beam_size=2 и т.д.).
        """
        if self._model is None:
            self.preload()
        if self._model is None:
            return ""
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        if partial:
            min_samples = MIN_SAMPLES_PARTIAL
            peak_floor = PEAK_PARTIAL
        else:
            min_samples = MIN_SAMPLES_FINAL
            peak_floor = PEAK_FINAL
        if audio.size < min_samples:
            return ""
        peak = float(np.max(np.abs(audio))) or 1.0
        if peak < peak_floor:
            return ""
        started = time.monotonic()
        language = self._pick_language(audio, partial)
        params = dict(
            language=language,
            beam_size=1 if partial else 2,
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=False,
            without_timestamps=True,
            initial_prompt=LANGS[language]["prompt"] if language in LANGS else INITIAL_PROMPT,
        )
        with self._infer_lock:
            segments, info = self._model.transcribe(audio, **params)
            text = " ".join(seg.text.strip() for seg in segments).strip()
        elapsed = time.monotonic() - started
        if partial:
            log.info(
                "stt partial %.2fs (%.1fs audio): %s",
                elapsed,
                audio.size / 16000,
                text,
            )
        else:
            log.info("stt %.2fs (%.1fs audio): %s", elapsed, audio.size / 16000, text)
        return text

    def _pick_language(self, audio: np.ndarray, partial: bool) -> str:
        """Русский или язык разговора: других вариантов нет, поэтому путаницы меньше."""
        second = self.second_language
        if not second or second == self.language:
            return self.language
        if partial:  # черновик не ждёт определения языка
            return self._heard_language if self._heard_language in (second, self.language) else second
        try:
            with self._infer_lock:
                _best, _score, scores = self._model.detect_language(audio)
            chance = dict(scores)
            self._heard_language = max((second, self.language), key=lambda code: chance.get(code, 0.0))
        except Exception:
            log.debug("language detection failed", exc_info=True)
            self._heard_language = second
        return self._heard_language

    def transcribe_partial(self, audio: np.ndarray) -> str:
        """Быстрая частичная транскрибация для потокового STT."""
        return self.transcribe(audio, partial=True)
