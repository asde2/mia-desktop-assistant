"""Thread-safe snapshot of everything the QML scene displays.

Worker threads (audio, STT, LLM, TTS) only write here; the Qt main thread polls
`take_changes()` 30x a second and republishes the values to QML.  This keeps all
QML property access on the GUI thread, which is the only safe way to do it.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class UiState:
    state: str = "idle"
    energy: float = 0.0
    mic_level: float = 0.0
    mic_on: bool = True
    bubble_text: str = ""
    bubble_visible: bool = False
    bubble_typing: bool = False
    partial_text: str = ""
    walking: bool = False
    walk_dir: int = 0
    look: float = 0.0
    move: str = ""          # Мия 4.0: «вид:имя:мс:номер» для 3D-модели

    wear: str = ""          # Мия 4.1: наряд, ключи через запятую
    dye: str = ""           # Мия 4.2: «hair-pink,eyes-green»
    whale: str = ""         # Мия 4.2: «1:трюк:номер» — китёнок рядом
    effect: str = ""        # Мия 4.1: «имя:мс:номер», частицы вокруг неё

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _dirty: set[str] = field(default_factory=set, repr=False)
    _bubble_deadline: float = field(default=0.0, repr=False)
    _notify: list[str] = field(default_factory=list, repr=False)
    _notify_ts: float = field(default=0.0, repr=False)

    # ---- writes (any thread) ---------------------------------------------
    def __setattr__(self, key: str, value) -> None:  # type: ignore[override]
        if key.startswith("_"):
            super().__setattr__(key, value)
            return
        old = getattr(self, key, None)
        super().__setattr__(key, value)
        if old != value:
            with self._lock:
                self._dirty.add(key)

    def touch(self) -> None:
        with self._lock:
            self._dirty.add("state")

    # ---- reads (gui thread) ----------------------------------------------
    def take_changes(self) -> set[str]:
        with self._lock:
            changed = set(self._dirty)
            self._dirty.clear()
        return changed

    # ---- bubbles ----------------------------------------------------------
    def say(self, text: str, hold: float = 7.0) -> None:
        self.bubble_text = text
        self.bubble_typing = False
        self.bubble_visible = bool(text)
        self._bubble_deadline = time.time() + hold

    def stream(self, text: str) -> None:
        self.bubble_text = text
        self.bubble_typing = False
        self.bubble_visible = bool(text)
        self._bubble_deadline = time.time() + 9.0

    def typing(self, on: bool = True) -> None:
        self.bubble_typing = on
        if on:
            self.bubble_visible = True

    def hide_bubble(self) -> None:
        self.bubble_typing = False
        self.bubble_visible = False

    def bubble_timer_expired(self) -> bool:
        return time.time() > self._bubble_deadline

    def keep_bubble(self, seconds: float = 6.0) -> None:
        self._bubble_deadline = time.time() + seconds

    # ---- transient notifications ------------------------------------------
    def notify(self, text: str, hold: float = 4.0) -> None:
        """Short one-off message (never spoken)."""
        self.say(text, hold=hold)
