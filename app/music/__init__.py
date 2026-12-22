"""Мия 3.0: собственный композитор и синтезатор."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from .composer import (
    MUSIC_DIR,
    STYLES,
    MusicError,
    build_composition,
    compose_music,
    list_compositions,
    load_library,
    parse_key,
    resolve_style,
)

log = logging.getLogger("music")


def play_wav(path: str | Path) -> bool:
    """Play a finished WAV asynchronously on Windows (best effort)."""
    target = str(Path(path))
    if sys.platform != "win32":
        return False
    try:
        import winsound

        winsound.PlaySound(target, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("cannot play music: %s", type(exc).__name__)
        return False


def stop_playback() -> None:
    if sys.platform != "win32":
        return
    try:
        import winsound

        winsound.PlaySound(None, winsound.SND_PURGE)
    except Exception:
        pass


__all__ = [
    "MUSIC_DIR", "STYLES", "MusicError", "build_composition", "compose_music",
    "list_compositions", "load_library", "parse_key", "resolve_style",
    "play_wav", "stop_playback",
]
