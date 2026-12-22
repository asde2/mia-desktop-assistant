"""Установка иностранных голосов. Запускается через install_languages.bat.

Supertonic 3 (английский, немецкий, японский, корейский): около 415 МБ.
Piper huayan (китайский): около 63 МБ.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
PACKAGE = "supertonic==1.3.1"
SUPERTONIC_REPO = "Supertone/supertonic-3"
CHINESE_REPO = "rhasspy/piper-voices"
CHINESE_FILE = "zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx"
NO_NET = "Проверь интернет. Если huggingface.co не открывается в браузере, включи VPN и запусти этот файл ещё раз: докачается остаток."


def step(text: str) -> None:
    print(f"\n=== {text}", flush=True)


def install_package() -> bool:
    if importlib.util.find_spec("huggingface_hub") is None:
        subprocess.call([sys.executable, "-m", "pip", "install", "huggingface-hub"])
        importlib.invalidate_caches()
    if importlib.util.find_spec("supertonic") is None:
        # Всё, что ему нужно (onnxruntime, numpy, soundfile, huggingface_hub), у Мии уже есть.
        subprocess.call([sys.executable, "-m", "pip", "install", "--no-deps", PACKAGE])
        importlib.invalidate_caches()
    try:
        importlib.import_module("supertonic")
        print("Готова.")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Не получилось: {exc}")
        return False


def download_supertonic(target: Path, names: tuple[str, ...]) -> bool:
    if all((target / name).is_file() for name in names):
        print("Уже скачана.")
        return True
    try:
        from huggingface_hub import snapshot_download
        from supertonic.config import get_model_revision

        # Прерванная загрузка продолжается с того же места.
        snapshot_download(SUPERTONIC_REPO, revision=get_model_revision("supertonic-3"), local_dir=str(target),
                          allow_patterns=["onnx/*", "voice_styles/*", "config.json", "LICENSE"])
    except Exception as exc:  # noqa: BLE001
        print(f"\nНе получилось скачать: {type(exc).__name__}: {str(exc)[:200]}\n{NO_NET}")
        return False
    missing = [name for name in names if not (target / name).is_file()]
    if missing:
        print("Скачалось не всё:", ", ".join(missing))
    return not missing


def download_chinese(target: Path) -> bool:
    if target.is_file() and Path(f"{target}.json").is_file():
        print("Уже скачан.")
        return True
    folder = target.parent / "_download"
    try:
        from huggingface_hub import hf_hub_download

        target.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("", ".json"):
            path = hf_hub_download(CHINESE_REPO, CHINESE_FILE + suffix, local_dir=str(folder))
            shutil.move(path, f"{target}{suffix}")
    except Exception as exc:  # noqa: BLE001
        print(f"\nНе получилось скачать: {type(exc).__name__}: {str(exc)[:200]}\n{NO_NET}")
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return True


def main() -> int:
    from app.voice.foreign import CHINESE_MODEL, SUPERTONIC_DIR, SUPERTONIC_FILES
    from app.voice.languages import LANGS

    free = shutil.disk_usage(ROOT).free
    if free < 700 << 20 and not SUPERTONIC_DIR.exists():
        print(f"На диске свободно только {free >> 20} МБ, а нужно около 700.")
        return 1

    step("1/4. Библиотека Supertonic")
    package = install_package()
    step("2/4. Голоса для английского, немецкого, японского и корейского (около 415 МБ)")
    if package:
        download_supertonic(SUPERTONIC_DIR, SUPERTONIC_FILES)
    else:
        print("Пропускаю: библиотека не установилась.")
    step("3/4. Китайский голос (около 63 МБ)")
    download_chinese(CHINESE_MODEL)

    step("4/4. Проверка: послушай все языки")
    import soundfile as sf

    from app.voice.tts import SAMPLE_RATE, TTSEngine

    engine = TTSEngine()
    ready = engine.foreign.languages()
    worked = []
    for code, info in LANGS.items():
        if code not in ready:
            print(f"{info['menu']}: не установлен")
            continue
        started = time.monotonic()
        pcm = engine.say_foreign(info["sample"], code)
        if pcm.size == 0:
            print(f"{info['menu']}: не зазвучал")
            continue
        worked.append(code)
        path = ROOT / "logs" / f"voice_{code}.wav"
        path.parent.mkdir(exist_ok=True)
        sf.write(str(path), pcm, SAMPLE_RATE)
        print(f"{info['menu']}: {pcm.size / SAMPLE_RATE:.1f} с звука за {time.monotonic() - started:.1f} с")
        try:
            import sounddevice as sd

            sd.play(pcm, SAMPLE_RATE)
            sd.wait()
        except Exception:  # noqa: BLE001
            print(f"  (файл для прослушивания: {path})")
    engine.close()
    if not worked:
        print("\nИностранные голоса не запустились. По-русски Мия говорит как прежде. " + NO_NET)
        return 1
    silent = [info["menu"] for code, info in LANGS.items() if code not in worked]
    if silent:
        print(f"\nНе заработали: {', '.join(silent)}. Запусти этот файл ещё раз. Если не поможет, "
              f"удали папку {SUPERTONIC_DIR} и повтори.")
    print("\nПерезапусти Мию. Команды: «говори по-английски», «скажи по-японски …», "
          "«говори по-русски», «смени иностранный голос».")
    return 0 if len(worked) == len(LANGS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
