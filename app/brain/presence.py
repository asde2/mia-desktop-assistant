"""Мия 4.0: чувство момента: когда лучше помолчать.

«Не мешай» и фокус включает пользователь; полноэкранную игру, фильм или
презентацию замечает Windows. В тишине Мия не заговаривает сама, но отвечает на
вопросы и говорит о напоминаниях, которые он поставил.
"""
from __future__ import annotations

import logging
import re
import sys
import threading
import time

from ..voice.normalize import plural

log = logging.getLogger("presence")

_NUMBERS = {"пять": 5, "десять": 10, "пятнадцать": 15, "двадцать": 20, "двадцать пять": 25,
            "тридцать": 30, "сорок": 40, "сорок пять": 45, "пятьдесят": 50, "час": 60,
            "полчаса": 30, "полтора часа": 90, "два часа": 120, "три часа": 180}
_FOCUS = re.compile(r"\b(?:режим фокус\w*|фокус на|давай фокус|включи фокус|начни фокус|помоги сосредоточиться)\b")
_QUIET = re.compile(r"^(?:не мешай|не отвлекай|не беспокой|режим тишины|помолчи)\b(?! больше)")
_STOP = re.compile(r"^(?:закончи|выключи|останови|отмени|хватит) (?:фокус|режим фокуса|режим тишины|тишину)$"
                   r"|^можешь (?:говорить|мешать)$|^я освободился$|^я освободилась$")
_LEFT = re.compile(r"^(?:сколько (?:еще |осталось )?(?:до конца )?фокус\w*|сколько осталось)$")


def minutes_text(minutes: int) -> str:
    return f"{minutes} {plural(minutes, ('минуту', 'минуты', 'минут'))}"


def parse_minutes(norm: str, default: int) -> int:
    match = re.search(r"\b(\d{1,3})\s*(час|ч\b|мин|м\b)?", norm)
    if match:
        value = int(match.group(1)) * (60 if (match.group(2) or "").startswith("ч") else 1)
        return max(1, min(480, value))
    for words in sorted(_NUMBERS, key=len, reverse=True):
        if re.search(rf"\b{words}\b", norm):
            return _NUMBERS[words]
    return default


class Presence:
    """Состояние тишины. Все методы можно звать из любого потока."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._until = 0.0
        self._minutes = 0
        self._kind = ""

    def start(self, kind: str, minutes: int) -> None:
        with self._lock:
            self._kind, self._minutes = kind, minutes
            self._until = time.time() + minutes * 60

    def stop(self) -> str:
        with self._lock:
            kind, self._kind, self._until = self._kind, "", 0.0
            return kind

    def active(self) -> bool:
        with self._lock:
            return bool(self._kind) and time.time() < self._until

    def left(self) -> int:
        with self._lock:
            return max(0, int((self._until - time.time() + 59) // 60)) if self._kind else 0

    def finished(self) -> tuple[str, int] | None:
        """Один раз вернуть (вид, минуты), когда время вышло."""
        with self._lock:
            if self._kind and time.time() >= self._until:
                done = (self._kind, self._minutes)
                self._kind = ""
                return done
        return None

    def handle(self, text: str) -> str | None:
        norm = re.sub(r"[^\w\s]+", " ", str(text or "").casefold().replace("ё", "е"))
        norm = " ".join(re.sub(r"\b(?:мия|миа|пожалуйста)\b", " ", norm).split())
        if _STOP.match(norm):
            kind = self.stop()
            return "Ура, снова можно болтать!" if kind else "А я и не молчала."
        if _LEFT.match(norm) and self.active():
            return f"Осталось примерно {minutes_text(self.left())}. Держись, цзяю!"
        if _FOCUS.search(norm):
            minutes = parse_minutes(norm, 40)
            self.start("focus", minutes)
            return f"Хорошо, фокус на {minutes_text(minutes)}. Я притихну и сама скажу, когда закончим."
        if _QUIET.match(norm):
            minutes = parse_minutes(norm, 60)
            self.start("quiet", minutes)
            return f"Поняла, {minutes_text(minutes)} сама не заговорю. Но если позовёшь, отвечу."
        return None


def fullscreen_busy() -> bool:
    """Игра, видео или презентация на весь экран (только Windows)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        state = ctypes.c_int(0)
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return False
        return state.value in (2, 3, 4)  # BUSY, RUNNING_D3D_FULL_SCREEN, PRESENTATION_MODE
    except Exception:
        log.debug("notification state unavailable", exc_info=True)
        return False


__all__ = ["Presence", "fullscreen_busy", "parse_minutes", "minutes_text"]
