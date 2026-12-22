r"""CLI: сочинить музыку Мии без запуска всего приложения.

Пример:
    .\.venv\Scripts\python.exe -m app.music "тёплая весенняя мелодия" --style happy --play
"""
from __future__ import annotations

import argparse
import json
import sys

from . import STYLES, compose_music, list_compositions, play_wav


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Мия 3.0 — композитор")
    parser.add_argument("prompt", nargs="?", default="", help="описание настроения/идеи")
    parser.add_argument("--style", default="auto", choices=["auto", *STYLES.keys()])
    parser.add_argument("--tempo", type=float, default=None)
    parser.add_argument("--bars", type=int, default=8)
    parser.add_argument("--key", default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--play", action="store_true", help="включить готовый WAV")
    parser.add_argument("--list", action="store_true", help="показать последние произведения")
    args = parser.parse_args(argv)
    if args.list:
        pieces = list_compositions()
        if not pieces:
            print("Пока нет сочинённых пьес.")
            return 0
        for item in pieces:
            print(f"- {item.get('title')} ({item.get('style')}, {item.get('bpm')} bpm) — {item.get('wav')}")
        return 0
    piece = compose_music(
        args.prompt, style=args.style, tempo=args.tempo, bars=args.bars,
        key=args.key, seed=args.seed,
    )
    print(json.dumps({
        "title": piece["title"], "style": piece["style"], "bpm": piece["bpm"],
        "key": piece["key"], "bars": piece["bars"], "seed": piece["seed"],
        "midi": piece["midi_path"], "wav": piece["wav_path"],
    }, ensure_ascii=False, indent=2))
    if args.play:
        play_wav(piece["wav_path"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
