"""Дочерний процесс Silero TTS.

Отдельный процесс нужен, чтобы torch не делил память и библиотеки OpenMP с Qt и
Whisper: если с ним что-то случится, Мия не упадёт, а перейдёт на запасной голос.

Протокол: строка JSON на stdin -> строка JSON на stdout, затем PCM float32 LE.
Процесс завершается сам, когда stdin закрыт (то есть вместе с Мией).
"""
from __future__ import annotations

import json
import os
import sys


def main() -> int:
    # Протокол живёт на копии stdout; случайный print библиотек уходит в stderr.
    if os.name == "nt":
        import msvcrt

        msvcrt.setmode(1, os.O_BINARY)  # иначе Windows испортит байты звука
    pipe = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)

    def reply(header: dict, body: bytes = b"") -> None:
        header["bytes"] = len(body)
        pipe.write(json.dumps(header).encode("ascii") + b"\n" + body)
        pipe.flush()

    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != here]
    try:
        import torch

        torch.set_num_threads(int(sys.argv[2]) if len(sys.argv) > 2 else 4)
        model = torch.package.PackageImporter(sys.argv[1]).load_pickle("tts_models", "model")
        model.to(torch.device("cpu"))
    except Exception as exc:  # noqa: BLE001
        reply({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})
        return 1
    accentor = respell = None
    try:
        import importlib.util

        from silero_stress import load_accentor

        spec = importlib.util.spec_from_file_location("mia_accent", os.path.join(here, "accent.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        accentor, respell = load_accentor(), module.respell
    except Exception:  # noqa: BLE001 — без пакета ударений говорим без замены звуков
        accentor = None
    reply({"ok": True, "accent": accentor is not None, "speakers": [str(s) for s in getattr(model, "speakers", [])]})

    for line in sys.stdin.buffer:
        try:
            job = json.loads(line)
            base = {"text": job["text"], "speaker": job["speaker"], "sample_rate": int(job["rate"])}
            level = int(job.get("accent") or 0)
            if level > 0 and accentor is not None:
                # Ударения и «ё» ставим по настоящему слову и только потом меняем звуки.
                base["text"] = respell(accentor(base["text"]), level)
            try:
                audio = model.apply_tts(**base, put_accent=True, put_yo=True,
                                        put_stress_homo=True, put_yo_homo=True)
            except TypeError:  # более старая модель без разбора омографов
                audio = model.apply_tts(**base, put_accent=True, put_yo=True)
            body = audio.detach().cpu().numpy().astype("<f4").tobytes()
            reply({"ok": True}, body)
        except Exception as exc:  # noqa: BLE001
            reply({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
