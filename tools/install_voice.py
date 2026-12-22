"""Установка живого голоса Silero. Запускается через install_voice.bat."""
from __future__ import annotations

import importlib
import importlib.util
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
URL = "https://models.silero.ai/models/tts/ru/v5_6_ru.pt"
SAMPLE = "Ни хао! Теперь я говорю с лёгким акцентом. Правда, стало интереснее? Хорошего тебе вечера!"


def step(text: str) -> None:
    print(f"\n=== {text}", flush=True)


def main() -> int:
    from app.voice.silero import MODEL_PATH, SPEAKER_LABELS, SPEAKERS, SileroVoice

    step("1/4. Библиотека PyTorch (только процессор)")
    if importlib.util.find_spec("torch") is None:
        code = subprocess.call([sys.executable, "-m", "pip", "install", "torch",
                                "--index-url", "https://download.pytorch.org/whl/cpu"])
        if code:
            print("Не получилось скачать PyTorch. Проверь интернет или VPN и запусти ещё раз.")
            return 1
        importlib.invalidate_caches()
    else:
        print("Уже установлена.")

    step("2/4. Модель голоса Silero v5.6")
    if MODEL_PATH.exists():
        print("Уже скачана.")
    else:
        import requests

        MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        part = MODEL_PATH.with_suffix(".part")
        try:
            with requests.get(URL, stream=True, timeout=30) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                with part.open("wb") as handle:
                    for block in resp.iter_content(1 << 20):
                        handle.write(block)
                        done += len(block)
                        print(f"\r{done >> 20} из {total >> 20} МБ", end="", flush=True)
            if total and done != total:
                raise OSError("файл скачался не полностью")
            part.replace(MODEL_PATH)
        except Exception as exc:  # noqa: BLE001
            part.unlink(missing_ok=True)
            print(f"\nНе получилось скачать модель: {exc}")
            return 1

    step("3/4. Ударения (нужны для китайского акцента)")
    if importlib.util.find_spec("silero_stress") is None:
        code = subprocess.call([sys.executable, "-m", "pip", "install", "--no-deps", "silero-stress"])
        importlib.invalidate_caches()
        if code:
            print("Не скачалось: голос будет работать, но почти без акцента.")
    else:
        print("Уже установлены.")

    step("4/4. Проверка: послушай три голоса")
    import numpy as np
    import soundfile as sf

    from app.voice.tts import SAMPLE_RATE, TTSEngine

    engine = TTSEngine()
    engine.silero = SileroVoice()
    engine.accent_level = 1
    spoken = 0
    for speaker in SPEAKERS:
        engine.silero_speaker = speaker
        started = time.monotonic()
        pcm = engine._run("silero", f"{SPEAKER_LABELS[speaker]}. {SAMPLE}", None)
        if pcm.size == 0:
            print(f"{SPEAKER_LABELS[speaker]}: не зазвучал")
            continue
        spoken += 1
        path = ROOT / "logs" / f"voice_{speaker}.wav"
        path.parent.mkdir(exist_ok=True)
        sf.write(str(path), np.asarray(pcm), SAMPLE_RATE)
        print(f"{SPEAKER_LABELS[speaker]}: {pcm.size / SAMPLE_RATE:.1f} с звука за "
              f"{time.monotonic() - started:.1f} с")
        try:
            import sounddevice as sd

            sd.play(pcm, SAMPLE_RATE)
            sd.wait()
        except Exception:  # noqa: BLE001
            print(f"  (файл для прослушивания: {path})")
    engine.close()
    if not spoken:
        print("Голос не запустился. Мия продолжит говорить прежним голосом.")
        return 1
    print("\nГотово! Перезапусти Мию. Команды: «смени голос», «акцент сильнее», «акцент слабее».")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
