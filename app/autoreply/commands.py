"""Локальные команды включения/выключения автоответа."""
from __future__ import annotations

import re
from typing import Iterable

_OFF_PATTERNS = (
    re.compile(
        r"^(?:пожалуйста\s+)?(?:выключи|отключи|останови|деактивируй|убери)\s+"
        r"(?:режим\s+)?автоответ(?:чик|а|а в чате|а в этом чате)?(?:\s+в\s+чате)?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:пожалуйста\s+)?(?:перестань|прекрати|хватит|не\s+надо)\s+"
        r"отвечать(?:\s+(?:на\s+сообщения|в\s+чате|здесь|больше))?\b",
        re.IGNORECASE,
    ),
    re.compile(r"^(?:пожалуйста\s+)?не\s+отвечай(?:\s+в\s+чате|\s+здесь|\s+больше)?\b", re.IGNORECASE),
    re.compile(r"^больше\s+не\s+отвечай(?:\s+в\s+чате)?\b", re.IGNORECASE),
)

_ON_PATTERNS = (
    re.compile(
        r"^(?:пожалуйста\s+)?(?:включи|включай|запусти|активируй|разреши)\s+"
        r"(?:режим\s+)?автоответ(?:чик|а)?(?:\s+в\s+чате)?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:пожалуйста\s+)?(?:начни|начинай)\s+отвечать\s+в\s+"
        r"(?:этом\s+|открытом\s+|текущем\s+)?чате\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:пожалуйста\s+)?(?:отвечай|сам[аи]?\s+отвечай)\s+(?:на\s+сообщения\s+)?"
        r"(?:в\s+(?:этом\s+|открытом\s+|текущем\s+)?чате|на\s+сообщения\s+в\s+чате)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^включи\s+автоответчик\s+в\s+(?:этом\s+|открытом\s+)?чате\b",
        re.IGNORECASE,
    ),
)

_STATUS_PATTERNS = (
    re.compile(
        r"^(?:покажи\s+|проверь\s+|какой\s+)?статус\s+автоответ(?:а|чик)?\b",
        re.IGNORECASE,
    ),
    re.compile(r"^автоответ(?:чик)?\s+(?:включен|работает|активен|выключен|включён)\b", re.IGNORECASE),
)


def _normalize(text: str) -> str:
    value = str(text or "").casefold().replace("ё", "е").strip()
    value = value.strip(" \t\r\n.,!?;:—-–\"'«»")
    return " ".join(value.split())


def detect_command(text: str, wake_words: Iterable[str] | None = None) -> str | None:
    """Return ``"on" | "off" | "status"`` for an explicit auto-reply command."""
    if not isinstance(text, str) or not text.strip():
        return None
    value = text.strip()
    if wake_words:
        try:
            from ..voice.wake import strip_wake

            found, rest = strip_wake(value, list(wake_words))
            if found:
                value = rest
        except Exception:
            pass
    norm = _normalize(value)
    if not norm:
        return None
    # Выключение проверяем первым: «не отвечай в чате» не должно включить режим.
    if any(pattern.search(norm) for pattern in _OFF_PATTERNS):
        return "off"
    if any(pattern.search(norm) for pattern in _ON_PATTERNS):
        return "on"
    if any(pattern.search(norm) for pattern in _STATUS_PATTERNS):
        return "status"
    return None


__all__ = ["detect_command"]
