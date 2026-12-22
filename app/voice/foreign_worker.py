"""Дочерний процесс иностранных голосов: Supertonic 3 (en, de, ja, ko) и Piper (zh).

Протокол тот же, что у silero_worker: строка JSON -> строка JSON и PCM float32 LE.
Модели грузятся при первой фразе на своём языке. Процесс живёт, пока открыт stdin.
"""
from __future__ import annotations

import json
import os
import sys
import unicodedata


class Voices:
    def __init__(self, supertonic_dir: str, chinese_model: str, threads: int = 4) -> None:
        self.supertonic_dir, self.chinese_model, self.threads = supertonic_dir, chinese_model, threads
        self._super = self._piper = None
        self._styles: dict = {}

    def load(self, lang: str) -> None:
        if lang == "zh":
            if self._piper is None:
                from piper import PiperVoice

                self._piper = PiperVoice.load(self.chinese_model)
        elif self._super is None:
            from supertonic import TTS

            self._super = TTS(model="supertonic-3", model_dir=self.supertonic_dir, auto_download=False,
                              intra_op_num_threads=self.threads)

    def _readable(self, text: str) -> str:
        """Выбросить знаки, которых модель не знает: иначе она откажется от всей фразы."""
        good, unknown = self._super.model.text_processor.validate_text(text)
        if good:
            return text
        bad = set(unknown)
        return "".join(" " if ch in bad or bad & set(unicodedata.normalize("NFKD", ch)) else ch for ch in text)

    def say(self, text: str, lang: str, voice: str, speed: float):
        """(float32 моно, частота)."""
        import numpy as np

        self.load(lang)
        if lang == "zh":
            from piper import SynthesisConfig

            chunks = [chunk.audio_int16_bytes for chunk in
                      self._piper.synthesize(text, SynthesisConfig(length_scale=1.0 / speed))]
            pcm = np.frombuffer(b"".join(chunks), dtype="<i2").astype("<f4") / 32768.0
            return pcm, int(self._piper.config.sample_rate)
        if voice not in self._styles:
            self._styles[voice] = self._super.get_voice_style(voice_name=voice)
        wav, _duration = self._super.synthesize(
            text=self._readable(text), voice_style=self._styles[voice], total_steps=8,
            speed=max(0.7, min(2.0, 1.05 * speed)), silence_duration=0.2, lang=lang)
        return np.asarray(wav, dtype="<f4").reshape(-1), int(self._super.sample_rate)


def main() -> int:
    if os.name == "nt":
        import msvcrt

        msvcrt.setmode(1, os.O_BINARY)
    pipe = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)

    def reply(header: dict, body: bytes = b"") -> None:
        header["bytes"] = len(body)
        pipe.write(json.dumps(header).encode("ascii") + b"\n" + body)
        pipe.flush()

    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != here]
    voices = Voices(sys.argv[1], sys.argv[2])
    reply({"ok": True})
    for line in sys.stdin.buffer:
        try:
            job = json.loads(line)
            if not job.get("text"):
                voices.load(job["lang"])
                reply({"ok": True, "rate": 0})
                continue
            pcm, rate = voices.say(job["text"], job["lang"], job["voice"], float(job.get("speed") or 1.0))
            reply({"ok": True, "rate": rate}, pcm.tobytes())
        except Exception as exc:  # noqa: BLE001
            reply({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
